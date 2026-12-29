"""Deterministic local FastAPI GWA daemon harness for Electron Playwright E2E tests."""

from __future__ import annotations

import argparse
import asyncio
import os
import struct
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import uvicorn

from gwa.cognition.engine import CognitiveEngine
from gwa.config import GWAConfig
from gwa.llm.client import LLMResponse, ToolCallRequest
from gwa.media.voice import AudioResult, TranscriptResult
from gwa.runtime.server import create_app


def _make_tiny_wav() -> bytes:
    """Return a valid ~0.1s silent 16kHz mono 16-bit PCM WAV payload."""
    num_samples = 1600
    data_size = num_samples * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        16000,
        32000,
        2,
        16,
        b"data",
        data_size,
    )
    return header + (b"\x00\x00" * num_samples)


class _MockSTT:
    async def transcribe(
        self, audio_path: Path, mime_type: str, language: str | None = None
    ) -> TranscriptResult:
        raw = Path(audio_path).read_bytes()
        assert raw[:4] == b"RIFF", f"Expected WAV RIFF header, got {raw[:4]!r}"
        return TranscriptResult(
            text="帮我看看今天天气怎么样？",
            language=language or "zh-CN",
            duration_ms=400,
        )


class _MockTTS:
    async def synthesize(
        self, text: str, voice: str | None = None, output_format: str = "mp3"
    ) -> AudioResult:
        return AudioResult(data=_make_tiny_wav(), mime_type="audio/wav")


class _MockLLM:
    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tier: str = "main",
        tools: list[dict[str, Any]] | None = None,
        on_content: Any = None,
        **kwargs: Any,
    ) -> LLMResponse:
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(
                '{"urge_score":0.8,"proposal":"查看示例笔记","target_thread_id":"seed-env"}',
                "", [], 4, 2, tier,
            )
        if tag == "system2_executive":
            if any(message.get("role") == "tool" for message in messages):
                return LLMResponse("结束本轮。", "", [], 4, 2, tier)
            return LLMResponse(
                '<activity>{"direction":"查看示例笔记","reason":"先确认已有资料，避免重复整理。"}</activity>',
                "mock-private-reasoning",
                [ToolCallRequest("activity-list", "list_files", {"path": "notes"}, '{"path":"notes"}')],
                4, 2, tier,
            )
        last_user = ""
        has_image = False
        for msg in reversed(messages):
            if msg.get("role") == "user":
                content = msg.get("content")
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "image_url":
                            has_image = True
                        elif isinstance(part, dict) and part.get("type") == "text":
                            last_user += str(part.get("text") or "")
                else:
                    last_user = str(content or "")
                break

        if "天气" in last_user:
            reply = "今天晴空万里，很适合出去散步！"
        elif has_image:
            reply = "收到你的图片和截图啦，画面非常清晰。"
        else:
            reply = f"我听到你说：{last_user[:40]}"

        if on_content is not None:
            for chunk in (reply[:6], reply[6:]):
                if chunk:
                    res = on_content(chunk)
                    if hasattr(res, "__await__"):
                        await res

        return LLMResponse(
            content=reply,
            reasoning="",
            tool_calls=[],
            model="mock-model",
            prompt_tokens=10,
            completion_tokens=12,
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return []


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-home", required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()

    agent_home = Path(args.agent_home)
    agent_home.mkdir(parents=True, exist_ok=True)
    cfg = GWAConfig(
        agent_home=agent_home,
        api_key="sk-e2e-mock",
        daemon_host="127.0.0.1",
        daemon_port=args.port,
        max_autonomous_cycles_per_hour=0,
        voice_stt_provider="dashscope",
        voice_tts_provider="dashscope",
    )
    engine = CognitiveEngine(cfg, llm=_MockLLM())  # type: ignore[arg-type]
    engine.stt_provider = _MockSTT()
    engine.tts_provider = _MockTTS()

    app = create_app(cfg, engine=engine, bind_host="127.0.0.1", bind_port=args.port)
    release_activity_tool = asyncio.Event()
    list_files = engine.registry.get("list_files")
    assert list_files is not None

    async def observed_list_files(path: str = ".", max_entries: int = 100):
        await asyncio.wait_for(release_activity_tool.wait(), timeout=15)
        return await list_files.handler(path=path, max_entries=max_entries)

    engine.registry.register(replace(list_files, handler=observed_list_files))

    @app.post("/test/release-activity-tool")
    async def release_tool() -> dict[str, bool]:
        release_activity_tool.set()
        return {"ok": True}

    @app.post("/test/trigger-proactive")
    async def trigger_proactive() -> dict[str, Any]:
        entry = engine.store.append_dialogue(
            "assistant",
            "proactive_outreach",
            "刚在沙箱里发现一个很有趣的新开源项目，要不要一起看看？",
            delivered=False,
        )
        await engine._on_proactive_message(entry)
        return {"id": entry.id}

    @app.post("/test/trigger-approval")
    async def trigger_approval() -> dict[str, Any]:
        intent = "运行单元测试，确认最近改动的沙箱功能没有回归。"
        approval = engine.store.create_approval(
            channel="autonomous",
            tool_name="run_shell",
            args={"command": "pytest tests/ -q", "purpose": intent},
            reason=intent,
        )
        engine._emit(
            "permission_requested",
            {
                "approval_id": approval.id,
                "tool_name": approval.tool_name,
                "args_json": approval.args_json,
                "channel": approval.channel,
                "reason": approval.reason,
            },
        )
        engine._emit_pet_state("approval", approval.id)
        return {"id": approval.id}

    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
