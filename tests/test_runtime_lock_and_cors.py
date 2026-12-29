from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from gwa.cli.harness_cmds import _daemon_base_url
from gwa.cli.main import cli
from gwa.config import GWAConfig
from gwa.runtime.lock import (
    RuntimeLockError,
    acquire_runtime_lock,
    is_pid_alive,
    read_daemon_port,
    release_runtime_lock,
    remove_daemon_port,
    write_daemon_port,
)
from gwa.runtime.server import create_app


def test_is_pid_alive():
    assert is_pid_alive(os.getpid()) is True
    assert is_pid_alive(0) is False
    assert is_pid_alive(-123) is False
    assert is_pid_alive(99999999) is False


def test_runtime_lock_blocks_live_pid_and_reclaims_stale_pid(tmp_path: Path):
    lock_path = acquire_runtime_lock(tmp_path, "daemon", host="127.0.0.1", port=8765)
    assert lock_path == tmp_path / "runtime.lock"
    with pytest.raises(RuntimeLockError) as exc:
        acquire_runtime_lock(tmp_path, "run")
    assert exc.value.holder["mode"] == "daemon"
    assert exc.value.holder["port"] == 8765
    assert "gwa chat --agent-home" in str(exc.value)
    assert "gwa desktop --agent-home" in str(exc.value)

    # Mismatched PID must not remove another process's lock
    release_runtime_lock(tmp_path, pid=os.getpid() + 12345)
    assert lock_path.exists()

    release_runtime_lock(tmp_path)
    assert not lock_path.exists()

    # Review Focus #1: stale dead PID is reclaimed automatically
    lock_path.write_text(
        json.dumps({"mode": "run", "pid": 99999999, "port": None}),
        encoding="utf-8",
    )
    acquire_runtime_lock(tmp_path, "run")
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    release_runtime_lock(tmp_path)


def test_daemon_port_discovery_ignores_dead_pid_and_overrides_config(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path, daemon_host="127.0.0.1", daemon_port=8765)
    write_daemon_port(tmp_path, "0.0.0.0", 8799)
    assert read_daemon_port(tmp_path)["port"] == 8799
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8799"

    # Mismatched PID must not remove daemon.port
    remove_daemon_port(tmp_path, pid=os.getpid() + 12345)
    assert (tmp_path / "daemon.port").exists()

    remove_daemon_port(tmp_path)
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8765"

    # IPv6 wildcard normalizes to 127.0.0.1
    write_daemon_port(tmp_path, "::", 8801)
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8801"
    remove_daemon_port(tmp_path)

    # Empty host normalizes to 127.0.0.1
    write_daemon_port(tmp_path, "", 8802)
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8802"
    remove_daemon_port(tmp_path)

    # Invalid JSON is ignored cleanly
    (tmp_path / "daemon.port").write_text("{not-json", encoding="utf-8")
    assert read_daemon_port(tmp_path) is None
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8765"

    # Review Focus #1: stale daemon.port with dead PID falls back to config.toml
    (tmp_path / "daemon.port").write_text(
        json.dumps({"host": "127.0.0.1", "port": 8799, "pid": 99999999}),
        encoding="utf-8",
    )
    assert read_daemon_port(tmp_path) is None
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8765"


@pytest.mark.asyncio
async def test_server_cors_lifespan_port_and_dialogue_ack_resets_pet_state(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path, daemon_host="127.0.0.1", daemon_port=8777)
    app = create_app(cfg, bind_host="127.0.0.1", bind_port=8777)
    async with app.router.lifespan_context(app):
        assert read_daemon_port(tmp_path)["port"] == 8777
        assert (tmp_path / "runtime.lock").is_file()

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Allowed origins
            r_app = await client.get("/api/health", headers={"Origin": "gwa-desktop://app"})
            assert r_app.headers.get("access-control-allow-origin") == "gwa-desktop://app"
            assert r_app.headers.get("access-control-allow-credentials") is None

            r_local = await client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"})
            assert r_local.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"

            r_localhost = await client.get("/api/health", headers={"Origin": "http://localhost:5173"})
            assert r_localhost.headers.get("access-control-allow-origin") == "http://localhost:5173"

            # Preflight headers check
            r_opt = await client.options(
                "/api/dialogue/ack",
                headers={
                    "Origin": "gwa-desktop://app",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Content-Type,Last-Event-ID",
                },
            )
            assert r_opt.status_code == 200
            assert r_opt.headers.get("access-control-allow-origin") == "gwa-desktop://app"

            # Review Focus #3: rejected origins
            r_evil = await client.get("/api/health", headers={"Origin": "https://evil.example"})
            assert "access-control-allow-origin" not in r_evil.headers
            r_null = await client.get("/api/health", headers={"Origin": "null"})
            assert "access-control-allow-origin" not in r_null.headers

            # Builder Call #3: /api/dialogue/ack syncs pet_state from proactive -> idle
            engine = app.state.engine
            entry = engine.store.append_dialogue("assistant", "proactive_outreach", "hey!", delivered=False)
            engine._emit_pet_state("proactive", f"dialogue:{entry.id}")
            assert engine.pet_state == "proactive"
            ack_r = await client.post("/api/dialogue/ack", json={"ids": [entry.id]})
            assert ack_r.status_code == 200
            assert engine.pet_state == "idle"

            # Audit Important #2: resolving approval emits permission_resolved event
            q = engine.subscribe()
            try:
                apr = engine.store.create_approval("autonomous", "run_shell", {"command": "ls"}, "confirm")
                res_r = await client.post(
                    f"/api/approvals/{apr.id}/resolve",
                    json={"decision": "approve", "remember": "once", "resolved_by": "cli"},
                )
                assert res_r.status_code == 200
                events = []
                while not q.empty():
                    events.append(q.get_nowait())
                assert any(
                    e.type == "permission_resolved" and e.payload.get("approval_id") == apr.id
                    for e in events
                )
            finally:
                engine.unsubscribe(q)

    assert not (tmp_path / "daemon.port").exists()
    assert not (tmp_path / "runtime.lock").exists()


def test_gwa_chat_accepts_agent_home_option(tmp_path: Path, monkeypatch):
    write_daemon_port(tmp_path, "127.0.0.1", 8812)
    captured: list[str] = []

    async def fake_run_daemon_chat(url: str, *, show_watch: bool, show_thinking: bool):
        captured.append(url)

    monkeypatch.setattr("gwa.cli.main._run_daemon_chat", fake_run_daemon_chat)
    res = CliRunner().invoke(cli, ["chat", "--agent-home", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert captured == ["http://127.0.0.1:8812"]
    remove_daemon_port(tmp_path)


def test_gwa_run_fails_fast_when_locked(tmp_path: Path):
    acquire_runtime_lock(tmp_path, "daemon", host="127.0.0.1", port=8765)
    try:
        res = CliRunner().invoke(cli, ["run", "--agent-home", str(tmp_path)])
        assert res.exit_code == 1
        assert "gwa chat --agent-home" in res.output
    finally:
        release_runtime_lock(tmp_path)
