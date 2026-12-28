import asyncio
import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from gwa.cognition.engine import CognitiveEngine
from gwa.config import GWAConfig
from gwa.llm.client import LLMResponse, ToolCallRequest
from gwa.media.store import MAX_IMAGE_BYTES
from gwa.media.voice import AudioResult, TranscriptResult
from gwa.runtime.scheduler import AdaptiveScheduler
from gwa.runtime.server import create_app


class _FakeLLM:
    def __init__(self, *, tool_calls_once: list[ToolCallRequest] | None = None) -> None:
        self._tool_calls_once = tool_calls_once
        self._used = False

    async def chat(self, messages, *, on_content=None, **kwargs):
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(
                content='{"urge_score": 0.9, "proposal": "share", "target_thread_id": null, "grounding_ref": "obs"}',
                reasoning="",
                tool_calls=[],
                prompt_tokens=5,
                completion_tokens=5,
                model="fast",
            )
        if self._tool_calls_once and not self._used and tag == "system1_chat":
            self._used = True
            return LLMResponse(
                content="",
                reasoning="",
                tool_calls=self._tool_calls_once,
                prompt_tokens=5,
                completion_tokens=5,
                model="main",
            )
        text = "hello back"
        if on_content:
            await on_content(text)
        return LLMResponse(
            content=text,
            reasoning="",
            tool_calls=[],
            prompt_tokens=5,
            completion_tokens=5,
            model="main",
        )

    async def embed(self, texts):
        return None


class _FakeTTS:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[str] = []

    async def synthesize(self, text: str, voice=None, output_format="mp3"):
        self.calls.append(text)
        if self.fail:
            raise RuntimeError("tts boom")
        return AudioResult(data=b"ID3fake", mime_type="audio/mpeg")


class _FakeSTT:
    async def transcribe(self, audio_path: Path, mime_type: str, language=None):
        return TranscriptResult(text="voice hi", language="en", duration_ms=400)


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    ev_name: str | None = None
    for raw_line in body.splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("event:"):
            ev_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:") and ev_name:
            events.append((ev_name, json.loads(line.split(":", 1)[1].strip())))
            ev_name = None
    return events


@pytest.mark.asyncio
async def test_chat_speak_emits_audio_ready_before_done_and_persists_attachment(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path, voice_tts_provider="openai_compat")
    engine = CognitiveEngine(cfg, llm=_FakeLLM())
    engine.tts_provider = _FakeTTS(fail=False)
    app = create_app(cfg, engine=engine)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        events = []
        async with client.stream("POST", "/api/chat", json={"message": "hi", "speak": True}) as resp:
            assert resp.status_code == 200
            ev_name = None
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    ev_name = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and ev_name:
                    events.append((ev_name, json.loads(line.split(":", 1)[1].strip())))
                    ev_name = None
        names = [e[0] for e in events]
        assert "audio_ready" in names and names[-1] == "done"
        assert names.index("audio_ready") < names.index("done")
        audio_payload = dict(events)["audio_ready"]
        assert audio_payload["audio_url"].startswith("/api/media/")
        done_payload = events[-1][1]
        assert any(a["kind"] == "audio" for a in done_payload["attachments"])

        # Persisted media is fetchable via GET /api/media/{id}
        media_resp = await client.get(audio_payload["audio_url"])
        assert media_resp.status_code == 200
        assert media_resp.content == b"ID3fake"

        # Review Focus #5: failing TTS emits voice_error and still ends with terminal done
        engine.tts_provider = _FakeTTS(fail=True)
        events2 = []
        async with client.stream("POST", "/api/chat", json={"message": "hi2", "speak": True}) as resp2:
            assert resp2.status_code == 200
            ev_name = None
            async for line in resp2.aiter_lines():
                if line.startswith("event:"):
                    ev_name = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and ev_name:
                    events2.append((ev_name, json.loads(line.split(":", 1)[1].strip())))
                    ev_name = None
        names2 = [e[0] for e in events2]
        assert "voice_error" in names2 and names2[-1] == "done"
        assert "tts boom" in dict(events2)["voice_error"]["error"]
        assert events2[-1][1]["content"] == "hello back"


@pytest.mark.asyncio
async def test_sleep_blocks_proactive_gate_scheduler_and_user_message_auto_wakes_preserving_pause(tmp_path: Path):
    cfg = GWAConfig(
        agent_home=tmp_path,
        proactive_threshold=0.0,
        social_cooldown_sec=0,
        min_idle_interval_sec=1,
        max_idle_interval_sec=2,
        api_key="sk-top-secret",
        tavily_api_key="tvly-secret",
        voice_stt_api_key="stt-secret",
        voice_tts_api_key="tts-secret",
    )
    engine = CognitiveEngine(cfg, llm=_FakeLLM())
    app = create_app(cfg, engine=engine)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/api/control/pause")).json()["paused"] is True
        assert (await client.post("/api/control/sleep")).json()["sleeping"] is True
        gate = engine.drives.check_proactive_gate(
            engine.store.get_drives(), True, sleeping=engine.is_sleeping
        )
        assert not gate.allowed and gate.reason == "sleeping"

        # User chat wakes sleeping while keeping explicit /pause intact
        async with client.stream("POST", "/api/chat", json={"message": "wake up"}) as resp:
            async for _ in resp.aiter_lines():
                pass
        assert engine.is_sleeping is False
        assert app.state.scheduler.paused is True

        # Wake/mute toggles work cleanly
        assert (await client.post("/api/control/mute")).json()["muted"] is True
        assert (await client.post("/api/control/unmute")).json()["muted"] is False
        assert (await client.post("/api/control/sleep")).json()["sleeping"] is True
        assert (await client.post("/api/control/wake")).json()["sleeping"] is False

        # Inspect endpoint redacts ALL secret keys
        inspect_data = (await client.get("/api/inspect")).json()
        dumped = json.dumps(inspect_data)
        for secret in ("sk-top-secret", "tvly-secret", "stt-secret", "tts-secret"):
            assert secret not in dumped
        assert inspect_data["ui"]["active_pet"] == "default-orb"
        assert inspect_data["ui"]["active_theme"] == "default-light"

    # AdaptiveScheduler suspends when is_sleeping returns True (orthogonal to paused)
    sleeping_flag = True
    sched = AdaptiveScheduler(engine, is_sleeping=lambda: sleeping_flag)
    sched.start()
    try:
        await asyncio.sleep(0.05)
        assert sched.paused is False
        assert sched.next_wakeup_at is None
        sleeping_flag = False
        sched.notify()
        await asyncio.sleep(0.05)
        assert sched.next_wakeup_at is not None
    finally:
        await sched.stop()


@pytest.mark.asyncio
async def test_proactive_auto_speak_respects_muted_and_sleeping(tmp_path: Path):
    cfg = GWAConfig(
        agent_home=tmp_path,
        voice_auto_speak_proactive=True,
        voice_tts_provider="openai_compat",
        proactive_threshold=0.0,
        social_cooldown_sec=0,
    )
    engine = CognitiveEngine(cfg, llm=_FakeLLM())
    fake_tts = _FakeTTS()
    engine.tts_provider = fake_tts
    sub = engine.subscribe()

    # Awake + unmuted: synthesizes TTS and attaches audio_url
    entry = engine.store.append_dialogue("assistant", "proactive_outreach", "hey look!", delivered=False)
    await engine._on_proactive_message(entry)
    events = []
    while not sub.empty():
        events.append(sub.get_nowait())
    proactive_ev = next(e for e in events if e.type == "proactive_message")
    assert proactive_ev.payload["audio_url"].startswith("/api/media/")
    assert any(a["kind"] == "audio" for a in proactive_ev.payload["attachments"])
    assert len(fake_tts.calls) == 1

    # Muted: skips TTS synthesis
    engine.set_muted(True)
    entry2 = engine.store.append_dialogue("assistant", "proactive_outreach", "quiet msg", delivered=False)
    await engine._on_proactive_message(entry2)
    assert len(fake_tts.calls) == 1

    # Sleeping (even unmuted): skips TTS synthesis
    engine.set_muted(False)
    engine.set_sleeping(True)
    entry3 = engine.store.append_dialogue("assistant", "proactive_outreach", "sleep msg", delivered=False)
    await engine._on_proactive_message(entry3)
    assert len(fake_tts.calls) == 1


@pytest.mark.asyncio
async def test_media_upload_validation_and_voice_endpoints(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path)
    engine = CognitiveEngine(cfg, llm=_FakeLLM())
    app = create_app(cfg, engine=engine)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Disabled voice returns 501
        r_dis = await client.post("/api/voice/speak", json={"text": "hi"})
        assert r_dis.status_code == 501
        r_dis_stt = await client.post(
            "/api/voice/transcribe",
            files={"file": ("a.wav", b"RIFFfake", "audio/wav")},
        )
        assert r_dis_stt.status_code == 501

        # Disallowed MIME -> 415, oversized -> 413
        r_bad_mime = await client.post(
            "/api/media/upload",
            files={"file": ("bad.exe", b"MZ", "application/x-msdownload")},
        )
        assert r_bad_mime.status_code == 415
        r_big = await client.post(
            "/api/media/upload",
            files={"file": ("big.png", b"0" * (MAX_IMAGE_BYTES + 1), "image/png")},
        )
        assert r_big.status_code == 413

        # Valid image upload -> fetch -> attach to chat
        r_img = await client.post(
            "/api/media/upload",
            files={"file": ("shot.png", b"\x89PNG\r\n\x1a\nfake", "image/png")},
        )
        assert r_img.status_code == 200
        img_meta = r_img.json()
        assert img_meta["id"].startswith("med_")
        assert (await client.get(f"/api/media/{img_meta['id']}")).status_code == 200

        async with client.stream(
            "POST",
            "/api/chat",
            json={"message": "look at this", "attachment_ids": [img_meta["id"]]},
        ) as resp:
            assert resp.status_code == 200
            async for _ in resp.aiter_lines():
                pass
        dlg = engine.store.get_recent_dialogue(limit=10)
        user_row = next(d for d in dlg if d.role == "user")
        assert any(a["id"] == img_meta["id"] for a in user_row.attachments)

        # Enable fake voice providers and test transcribe, speak, voice/chat
        engine.stt_provider = _FakeSTT()
        engine.tts_provider = _FakeTTS()

        r_tr = await client.post(
            "/api/voice/transcribe",
            files={"file": ("voice.wav", b"RIFFfake", "audio/wav")},
        )
        assert r_tr.status_code == 200
        tr_json = r_tr.json()
        assert tr_json["text"] == "voice hi" and tr_json["attachment_id"].startswith("med_")

        r_sp = await client.post("/api/voice/speak", json={"text": "hello"})
        assert r_sp.status_code == 200
        assert r_sp.content == b"ID3fake"
        assert r_sp.headers["content-type"].startswith("audio/mpeg")

        r_vc = await client.post(
            "/api/voice/chat",
            files={"file": ("voice.wav", b"RIFFfake", "audio/wav")},
            data={"speak": "true"},
        )
        assert r_vc.status_code == 200
        vc_events = _parse_sse(r_vc.text)
        vc_names = [e[0] for e in vc_events]
        assert vc_names[0] == "transcript"
        assert "audio_ready" in vc_names
        assert vc_names[-1] == "done"
        assert vc_names.index("transcript") < vc_names.index("audio_ready") < vc_names.index("done")


@pytest.mark.asyncio
async def test_permissions_approvals_mcp_skills_pets_themes_endpoints(tmp_path: Path):
    skill_dir = tmp_path / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo skill\n---\n# Demo\nDo demo.\n",
        encoding="utf-8",
    )

    tc = ToolCallRequest(
        id="tc-1",
        name="run_shell",
        arguments={"command": "echo approved"},
        raw_arguments='{"command":"echo approved"}',
    )
    cfg = GWAConfig(agent_home=tmp_path, approval_timeout_sec=5)
    engine = CognitiveEngine(cfg, llm=_FakeLLM(tool_calls_once=[tc]))
    app = create_app(cfg, engine=engine)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Permissions CRUD
        perms = (await client.get("/api/permissions")).json()
        assert perms["defaults"]["chat"] == "ask"
        r_def = await client.put("/api/permissions/defaults", json={"chat": "ask", "autonomous": "deny"})
        assert r_def.status_code == 200
        r_rule = await client.post(
            "/api/permissions/rules",
            json={"id": "ask-chat-shell", "channel": "chat", "tool": "run_shell", "effect": "ask"},
        )
        assert r_rule.status_code == 200
        assert (await client.post("/api/permissions/reload")).status_code == 200

        # Chat triggers permission_requested, resolve via /api/approvals/{id}/resolve
        async def _approve_pending():
            for _ in range(50):
                aprs = (await client.get("/api/approvals?status=pending")).json()["approvals"]
                if aprs:
                    r_res = await client.post(
                        f"/api/approvals/{aprs[0]['id']}/resolve",
                        json={"decision": "approve", "remember": "once"},
                    )
                    assert r_res.status_code == 200
                    return
                await asyncio.sleep(0.02)

        approver = asyncio.create_task(_approve_pending())
        chat_resp = await client.post("/api/chat", json={"message": "run shell"})
        await approver
        assert chat_resp.status_code == 200
        chat_events = _parse_sse(chat_resp.text)
        chat_names = [e[0] for e in chat_events]
        assert "permission_requested" in chat_names
        assert chat_names[-1] == "done"

        r_del_rule = await client.delete("/api/permissions/rules/ask-chat-shell")
        assert r_del_rule.status_code == 200

        # Skills endpoints
        skills = (await client.get("/api/skills")).json()["skills"]
        assert any(s["name"] == "demo-skill" and s["enabled"] is True for s in skills)
        assert (await client.post("/api/skills/demo-skill/disable")).json()["enabled"] is False
        assert (await client.post("/api/skills/demo-skill/enable")).json()["enabled"] is True

        # MCP endpoints (disabled server avoids spawning anything)
        r_mcp = await client.post(
            "/api/mcp/servers",
            json={"name": "stub", "transport": "stdio", "command": "echo", "enabled": False},
        )
        assert r_mcp.status_code == 200
        servers = (await client.get("/api/mcp/servers")).json()["servers"]
        assert any(s["name"] == "stub" for s in servers)
        assert (await client.post("/api/mcp/reload")).status_code == 200
        assert (await client.delete("/api/mcp/servers/stub")).status_code == 200

        # Pets, themes, UI config & traversal protection
        pets = (await client.get("/api/pets")).json()["pets"]
        assert any(p["id"] == "default-orb" for p in pets)
        r_asset = await client.get("/api/pets/default-orb/assets/animations/idle.svg")
        assert r_asset.status_code == 200
        r_miss = await client.get("/api/pets/default-orb/assets/animations/nope.svg")
        assert r_miss.status_code == 404
        r_trav = await client.get("/api/pets/default-orb/assets/..%2F..%2Fconfig.toml")
        assert r_trav.status_code in {400, 403}

        themes = (await client.get("/api/themes")).json()["themes"]
        assert {t["id"] for t in themes} >= {"default-light", "default-dark"}
        r_css = await client.get("/api/themes/default-dark/css")
        assert r_css.status_code == 200 and "text/css" in r_css.headers["content-type"]

        r_ui = await client.put("/api/ui/config", json={"active_theme": "default-dark", "muted": True})
        assert r_ui.status_code == 200
        ui_cfg = (await client.get("/api/ui/config")).json()
        assert ui_cfg["active_theme"] == "default-dark" and ui_cfg["muted"] is True


@pytest.mark.asyncio
async def test_voice_chat_returns_http_501_when_stt_disabled(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path, voice_stt_provider="disabled")
    engine = CognitiveEngine(cfg, llm=_FakeLLM())
    app = create_app(cfg, engine=engine)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/voice/chat",
            files={"file": ("clip.wav", b"RIFFfake", "audio/wav")},
        )
        assert resp.status_code == 501
