import asyncio
import json
import os
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from gwa import __version__
from gwa.cognition.engine import CognitiveEngine
from gwa.config import GWAConfig
from gwa.llm.client import LLMResponse, ToolCallRequest
from gwa.runtime.scheduler import AdaptiveScheduler
from gwa.runtime.server import create_app


class DummyLLM:
    def __init__(self, *, use_tool_once: bool = False, fail_chat: bool = False) -> None:
        self.use_tool_once = use_tool_once
        self.fail_chat = fail_chat
        self._tool_used = False

    async def chat(self, messages, **kwargs):
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(
                content='{"urge_score": 0.5, "proposal": "check files", "target_thread_id": null, "grounding_ref": ""}',
                reasoning="",
                tool_calls=[],
                prompt_tokens=5,
                completion_tokens=5,
                model="fast",
            )
        if tag == "system2_executive":
            return LLMResponse(
                content="Checked workspace status.",
                reasoning="",
                tool_calls=[],
                prompt_tokens=10,
                completion_tokens=5,
                model="main",
            )
        if self.fail_chat:
            raise RuntimeError("boom llm failure")
        if self.use_tool_once and not self._tool_used:
            self._tool_used = True
            return LLMResponse(
                content="",
                reasoning="",
                tool_calls=[
                    ToolCallRequest(
                        id="tc-1",
                        name="write_file",
                        arguments={"path": "notes/chat_note.md", "content": "saved from chat"},
                        raw_arguments='{"path": "notes/chat_note.md", "content": "saved from chat"}',
                    )
                ],
                prompt_tokens=10,
                completion_tokens=5,
                model="main",
            )
        if kwargs.get("on_content"):
            await kwargs["on_content"]("收")
            await kwargs["on_content"]("到！")
        return LLMResponse(
            content="收到！",
            reasoning="",
            tool_calls=[],
            prompt_tokens=10,
            completion_tokens=5,
            model="main",
        )

    async def embed(self, texts):
        return None


@pytest.mark.asyncio
async def test_activity_records_live_tool_progress_and_survives_engine_restart(tmp_path):
    class ActivityLLM(DummyLLM):
        async def chat(self, messages, **kwargs):
            if kwargs.get("trace_tag") != "system2_executive":
                return await super().chat(messages, **kwargs)
            if any(message["role"] == "tool" for message in messages):
                return LLMResponse("Finished.", "", [], 1, 1, "main")
            return LLMResponse(
                '<activity>{"direction":"Check the notes","reason":"The available notes are unknown."}</activity>'
                "\nDo not publish this ordinary text.",
                "Private reasoning should never reach the activity feed.",
                [ToolCallRequest("tool-1", "list_files", {}, "{}")],
                1, 1, "main",
            )

    cfg = GWAConfig(agent_home=tmp_path / "home")
    engine = CognitiveEngine(cfg, llm=ActivityLLM())
    old = datetime.now(timezone.utc) - timedelta(days=1)
    engine.store.record_autonomous_cycle(now=old)
    events = engine.subscribe()
    app = create_app(cfg, engine=engine)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/api/control/tick")).json()["status"] == "completed"
        feed = (await client.get("/api/activity")).json()
        assert (await client.get("/api/dialogue")).json() == {"messages": []}

    completed, legacy = feed["rounds"]
    assert completed["status"] == "completed"
    assert completed["direction"] == "Check the notes"
    assert completed["reason"] == "The available notes are unknown."
    assert completed["tools"][0]["name"] == "list_files"
    assert completed["tools"][0]["status"] == "completed"
    assert "listed" in completed["tools"][0]["summary"]
    assert legacy["status"] == "legacy" and legacy["direction"] == ""
    assert "Private reasoning" not in json.dumps(feed)
    assert "ordinary text" not in json.dumps(feed)

    updates = []
    while not events.empty():
        event = events.get_nowait()
        if event.type == "activity_updated":
            updates.append(event.payload)
    assert updates[0]["phase"] == "choosing"
    assert any(update["tools"] and update["tools"][-1]["status"] == "running" for update in updates)
    assert updates[-1] == completed
    assert [item["revision"] for item in updates] == list(range(1, len(updates) + 1))

    engine.activity.start(datetime.now(timezone.utc))
    engine.activity.tool_started("list_files")
    restarted = create_app(cfg, engine=CognitiveEngine(cfg, llm=DummyLLM()))
    async with AsyncClient(transport=ASGITransport(app=restarted), base_url="http://test") as client:
        interrupted, preserved = (await client.get("/api/activity?limit=2")).json()["rounds"]
    assert interrupted["status"] == "interrupted" and interrupted["outcome"] == "daemon_stopped"
    assert interrupted["tools"][0]["status"] == "interrupted"
    assert preserved == completed


def _parse_sse_events(body: str) -> list[dict[str, str]]:
    events: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for raw_line in body.splitlines():
        line = raw_line.rstrip("\r")
        if not line:
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith(":"):
            continue
        if ":" in line:
            field, value = line.split(":", 1)
            value = value.lstrip(" ")
            if field in current:
                current[field] += "\n" + value
            else:
                current[field] = value
    if current:
        events.append(current)
    return events


async def _collect_sse_from_asgi(
    app,
    path: str,
    *,
    trigger_coro,
    expected_count: int = 1,
    timeout: float = 3.0,
) -> tuple[list[dict[str, str]], list[str]]:
    """Invoke an ASGI SSE endpoint directly so we can assert live push and clean disconnect."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [(b"accept", b"text/event-stream")],
        "client": ("127.0.0.1", 12345),
        "server": ("test", 80),
    }
    disconnect_event = asyncio.Event()
    received_chunks: list[str] = []
    parsed_events: list[dict[str, str]] = []
    got_expected = asyncio.Event()
    response_started = asyncio.Event()

    async def receive():
        if disconnect_event.is_set():
            return {"type": "http.disconnect"}
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            response_started.set()
            return
        if message["type"] == "http.response.body":
            chunk = message.get("body", b"").decode("utf-8", errors="replace")
            if chunk:
                received_chunks.append(chunk)
                parsed_events[:] = _parse_sse_events("".join(received_chunks))
                if len(parsed_events) >= expected_count:
                    got_expected.set()
                    disconnect_event.set()

    task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(response_started.wait(), timeout=timeout)
        # Allow endpoint handler to register subscriber queue before triggering
        await asyncio.sleep(0.05)
        await trigger_coro()
        await asyncio.wait_for(got_expected.wait(), timeout=timeout)
    finally:
        disconnect_event.set()
        await asyncio.wait_for(task, timeout=timeout)
    return parsed_events, received_chunks


@pytest.mark.asyncio
async def test_daemon_api_lifecycle_chat_dialogue_ack_and_controls(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")
    engine = CognitiveEngine(cfg, llm=DummyLLM())
    app = create_app(cfg, engine=engine)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h = await client.get("/api/health")
        assert h.status_code == 200
        assert h.json() == {"status": "ok", "version": __version__}

        # Seed an undelivered proactive message and verify retrieval + ack
        p = engine.store.append_dialogue(
            "assistant", "proactive_outreach", "刚发现个有趣的东西", delivered=False
        )
        dlg = await client.get("/api/dialogue?limit=20")
        assert dlg.status_code == 200
        msgs = dlg.json()["messages"]
        assert any(m["id"] == p.id and m["delivered"] is False for m in msgs)

        ack = await client.post("/api/dialogue/ack", json={"ids": [p.id]})
        assert ack.status_code == 200
        assert ack.json() == {"acked": 1}

        dlg_after = await client.get("/api/dialogue?limit=20")
        assert any(m["id"] == p.id and m["delivered"] is True for m in dlg_after.json()["messages"])

        # Chat SSE endpoint streams tokens and done
        chat_resp = await client.post("/api/chat", json={"message": "你好"})
        assert chat_resp.status_code == 200
        events = _parse_sse_events(chat_resp.text)
        event_names = [e.get("event") for e in events]
        assert "token" in event_names
        assert event_names[-1] == "done"
        tokens = "".join(json.loads(e["data"])["token"] for e in events if e.get("event") == "token")
        assert tokens == "收到！"
        done_payload = json.loads(events[-1]["data"])
        assert done_payload["content"] == "收到！"
        assert done_payload["role"] == "assistant"

        # Pause / resume / manual tick / state
        pause_resp = await client.post("/api/control/pause")
        assert pause_resp.status_code == 200
        assert pause_resp.json() == {"paused": True}

        state_paused = await client.get("/api/state")
        assert state_paused.status_code == 200
        sp = state_paused.json()
        assert "drives" in sp
        assert sp["paused"] is True
        assert sp["next_wakeup_at"] is None

        resume_resp = await client.post("/api/control/resume")
        assert resume_resp.status_code == 200
        assert resume_resp.json() == {"paused": False}

        tick = await client.post("/api/control/tick")
        assert tick.status_code == 200
        assert tick.json()["status"] in {"completed", "consolidated", "interrupted", "skipped"}

        state = await client.get("/api/state")
        assert state.status_code == 200
        sj = state.json()
        assert "drives" in sj
        assert "paused" in sj
        assert "next_wakeup_at" in sj


@pytest.mark.asyncio
async def test_chat_sse_forwards_tool_events_and_error(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")
    engine = CognitiveEngine(cfg, llm=DummyLLM(use_tool_once=True))
    app = create_app(cfg, engine=engine)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/chat", json={"message": "帮我记一下"})
        assert resp.status_code == 200
        events = _parse_sse_events(resp.text)
        names = [e.get("event") for e in events]
        assert "tool_call" in names
        assert "tool_result" in names
        assert "token" in names
        assert names[-1] == "done"
        tc_data = json.loads(next(e["data"] for e in events if e.get("event") == "tool_call"))
        assert tc_data["tool_name"] == "write_file"
        tr_data = json.loads(next(e["data"] for e in events if e.get("event") == "tool_result"))
        assert tr_data["tool_name"] == "write_file" and tr_data["success"] is True

    # Error path emits SSE error event and closes cleanly
    err_engine = CognitiveEngine(GWAConfig(agent_home=tmp_path / "home_err"), llm=DummyLLM(fail_chat=True))
    err_app = create_app(err_engine.config, engine=err_engine)
    async with AsyncClient(transport=ASGITransport(app=err_app), base_url="http://test") as client:
        err_resp = await client.post("/api/chat", json={"message": "trigger error"})
        assert err_resp.status_code == 200
        err_events = _parse_sse_events(err_resp.text)
        assert any(e.get("event") == "error" for e in err_events)
        err_payload = json.loads(next(e["data"] for e in err_events if e.get("event") == "error"))
        assert "boom llm failure" in err_payload["error"]


@pytest.mark.asyncio
async def test_events_sse_streams_live_engine_events_and_unsubscribes(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")
    engine = CognitiveEngine(cfg, llm=DummyLLM())
    app = create_app(cfg, engine=engine)

    assert len(engine._subscribers) == 0

    async def trigger():
        engine._emit("impulse", {"module": "explorer", "proposal": "check arxiv"})
        engine._emit("proactive_message", {"content": "刚看到一篇有趣的论文"})

    events, _ = await _collect_sse_from_asgi(
        app,
        "/api/events",
        trigger_coro=trigger,
        expected_count=2,
    )
    assert [e.get("event") for e in events[:2]] == ["impulse", "proactive_message"]
    assert json.loads(events[0]["data"])["module"] == "explorer"
    assert json.loads(events[1]["data"])["content"] == "刚看到一篇有趣的论文"
    # Subscriber queue must be cleaned up on disconnect
    assert len(engine._subscribers) == 0


@pytest.mark.asyncio
async def test_workspace_files_lists_safely_and_blocks_symlinks(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")
    engine = CognitiveEngine(cfg, llm=DummyLLM())
    ws = engine.workspace_dir
    note = ws / "notes" / "alpha.md"
    note.write_text("alpha", encoding="utf-8")

    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    os.symlink(outside, ws / "escape.txt")

    app = create_app(cfg, engine=engine)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/workspace/files")
        assert resp.status_code == 200
        data = resp.json()
        assert list(data.keys()) == ["files"]
        files = data["files"]
        assert "README.md" in files
        assert os.path.join("notes", "alpha.md") in files
        assert "escape.txt" not in files


@pytest.mark.asyncio
async def test_adaptive_scheduler_start_pause_resume_trigger_and_stop(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home", min_idle_interval_sec=1, max_idle_interval_sec=2)
    engine = CognitiveEngine(cfg, llm=DummyLLM())
    scheduler = AdaptiveScheduler(engine)

    assert scheduler.paused is False
    assert scheduler.next_wakeup_at is None

    scheduler.start()
    await asyncio.sleep(0.05)
    assert scheduler.next_wakeup_at is not None

    scheduler.pause()
    assert scheduler.paused is True
    await asyncio.sleep(0.05)
    assert scheduler.next_wakeup_at is None

    cycles_before = engine.store.get_cycles_last_hour()
    # Manual trigger works even while paused
    tick_res = await scheduler.trigger_now()
    assert tick_res["status"] == "completed"
    assert engine.store.get_cycles_last_hour() == cycles_before + 1

    scheduler.resume()
    assert scheduler.paused is False
    await asyncio.sleep(0.05)
    assert scheduler.next_wakeup_at is not None

    await scheduler.stop()
    assert scheduler.next_wakeup_at is None


def test_docker_packaging_config():
    root = Path(__file__).resolve().parent.parent
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")

    assert "FROM python:3.12-slim" in dockerfile
    assert "useradd" in dockerfile and "1000" in dockerfile and "agent" in dockerfile
    assert "USER agent" in dockerfile
    assert "GWA_AGENT_HOME=/data/agent" in dockerfile
    assert "GWA_DAEMON_HOST=0.0.0.0" in dockerfile
    assert 'CMD ["gwa", "daemon"]' in dockerfile

    assert "./agent_home:/data/agent" in compose
    assert "127.0.0.1:8765:8765" in compose
    assert "restart: unless-stopped" in compose
