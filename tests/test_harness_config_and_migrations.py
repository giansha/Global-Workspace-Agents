"""Tests for GWA v2.1 harness config tables, SQLite migrations, approvals CRUD, and bootstrap."""

from __future__ import annotations

import json
import sqlite3
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import gwa
from gwa.bootstrap import bootstrap_agent_home
from gwa.config import GWAConfig, load_config
from gwa.storage.db import StateStore
from gwa.storage.models import PermissionApproval


def test_version_is_2_1_0():
    assert gwa.__version__ == "2.1.0"


def test_config_defaults_match_spec(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path)
    assert cfg.approval_timeout_sec == 120
    assert cfg.mcp_max_output_bytes == 16384
    assert cfg.vision_enabled is True
    assert cfg.max_vision_images_in_context == 3
    assert cfg.voice_stt_provider == "disabled"
    assert cfg.voice_stt_base_url == ""
    assert cfg.voice_stt_api_key == ""
    assert cfg.voice_stt_model == "whisper-1"
    assert cfg.voice_tts_provider == "disabled"
    assert cfg.voice_tts_base_url == ""
    assert cfg.voice_tts_api_key == ""
    assert cfg.voice_tts_model == "tts-1"
    assert cfg.voice_tts_voice == "alloy"
    assert cfg.voice_auto_speak_proactive is False
    assert cfg.ui_default_pet == "default-orb"
    assert cfg.ui_default_theme == "default-light"
    assert cfg.ui_default_muted is False


def test_load_config_flattens_nested_toml_and_env_precedence(tmp_path: Path, monkeypatch):
    (tmp_path / "config.toml").write_text(
        "ui_default_theme = \"flat-theme\"\n"
        "[permissions]\napproval_timeout_sec = 45\n"
        "[mcp]\nmax_output_bytes = 4096\n"
        "[vision]\nenabled = false\nmax_images_in_context = 2\n"
        "[voice]\nstt_provider = \"openai_compat\"\n"
        "stt_base_url = \"https://stt.example/v1\"\n"
        "stt_api_key = \"sk-stt\"\n"
        "stt_model = \"whisper-large-v3\"\n"
        "tts_provider = \"edge_tts\"\n"
        "tts_base_url = \"https://tts.example/v1\"\n"
        "tts_api_key = \"sk-tts\"\n"
        "tts_model = \"tts-1-hd\"\n"
        "tts_voice = \"zh-CN-XiaoxiaoNeural\"\n"
        "auto_speak_proactive = true\n"
        "[ui]\ndefault_pet = \"cat\"\n"
        "default_theme = \"default-dark\"\n"
        "default_muted = true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GWA_VISION_ENABLED", "true")
    monkeypatch.setenv("GWA_VOICE_AUTO_SPEAK_PROACTIVE", "off")
    monkeypatch.setenv("GWA_UI_DEFAULT_MUTED", "0")
    cfg = load_config(agent_home=tmp_path)
    assert cfg.approval_timeout_sec == 45
    assert cfg.mcp_max_output_bytes == 4096
    assert cfg.vision_enabled is True  # env overrides toml
    assert cfg.max_vision_images_in_context == 2
    assert cfg.voice_stt_provider == "openai_compat"
    assert cfg.voice_stt_base_url == "https://stt.example/v1"
    assert cfg.voice_stt_api_key == "sk-stt"
    assert cfg.voice_stt_model == "whisper-large-v3"
    assert cfg.voice_tts_provider == "edge_tts"
    assert cfg.voice_tts_base_url == "https://tts.example/v1"
    assert cfg.voice_tts_api_key == "sk-tts"
    assert cfg.voice_tts_model == "tts-1-hd"
    assert cfg.voice_tts_voice == "zh-CN-XiaoxiaoNeural"
    assert cfg.voice_auto_speak_proactive is False  # env overrides nested toml
    assert cfg.ui_default_pet == "cat"
    assert cfg.ui_default_theme == "flat-theme"  # flat top-level overrides nested table
    assert cfg.ui_default_muted is False  # env overrides nested toml


def test_load_config_invalid_bool_env_raises(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GWA_VISION_ENABLED", "maybe")
    with pytest.raises(ValueError, match="Invalid boolean"):
        load_config(agent_home=tmp_path)


def test_v200_sqlite_migration_and_approvals_crud(tmp_path: Path):
    db_path = tmp_path / "state.db"
    # Simulate legacy v2.0.0 dialogue table without attachments_json
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE dialogue (id INTEGER PRIMARY KEY AUTOINCREMENT, seq_id INTEGER NOT NULL UNIQUE,"
        " role TEXT NOT NULL, origin TEXT NOT NULL, content TEXT NOT NULL,"
        " delivered INTEGER NOT NULL DEFAULT 1, thread_id TEXT, created_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO dialogue (seq_id, role, origin, content, delivered, thread_id, created_at)"
        " VALUES (1, 'user', 'user_input', 'hi', 1, NULL, '2026-12-27T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()

    store = StateStore(db_path)
    recent = store.get_recent_dialogue(limit=10)
    assert len(recent) == 1 and recent[0].attachments == []

    # Re-opening migrated DB must be idempotent
    store2 = StateStore(db_path)
    store2.initialize()
    assert len(store2.get_recent_dialogue(limit=10)) == 1

    entry = store.append_dialogue(
        "assistant",
        "reactive_reply",
        "hello",
        attachments=[{"id": "m1", "kind": "image"}],
    )
    assert entry.seq_id > 1  # must not collide with legacy seq_id=1
    updated = store.append_dialogue_attachment(entry.id, {"id": "m2", "kind": "audio"})
    assert [a["id"] for a in updated.attachments] == ["m1", "m2"]

    with pytest.raises(ValueError):
        store.append_dialogue_attachment(999999, {"id": "m3", "kind": "audio"})

    apr = store.create_approval("autonomous", "run_shell", {"command": "ls"}, "needs approval")
    assert isinstance(apr, PermissionApproval)
    assert apr.id.startswith("apr-") and apr.status == "pending"
    assert apr.remember_scope is None
    assert apr.resolved_at is None
    assert apr.resolved_by is None
    assert store.get_approval(apr.id) == apr
    assert store.get_approval("apr-missing") is None
    assert len(store.list_approvals(status="pending")) == 1
    assert store.list_approvals(status="approved") == []

    resolved = store.resolve_approval(apr.id, "approved", remember_scope="rule", resolved_by="cli")
    assert resolved is not None and resolved.status == "approved" and resolved.remember_scope == "rule"
    assert resolved.resolved_by == "cli" and resolved.resolved_at is not None
    assert store.resolve_approval("apr-missing", "denied") is None

    # Expire stale pending approvals
    stale = store.create_approval("autonomous", "run_shell", {"command": "pwd"}, "old")
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=90000)).isoformat()
    with store._connect() as sconn:
        sconn.execute("UPDATE permission_approvals SET created_at = ? WHERE id = ?", (old_ts, stale.id))
        sconn.commit()
    fresh = store.create_approval("autonomous", "run_shell", {"command": "date"}, "new")
    expired_count = store.expire_stale_approvals(max_age_sec=86400)
    assert expired_count == 1
    assert store.get_approval(stale.id).status == "expired"
    assert store.get_approval(fresh.id).status == "pending"


def test_bootstrap_creates_harness_dirs_and_agents_md(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    for sub in ("skills", "pets", "themes", "media", "workspace/notes", "logs"):
        assert (tmp_path / sub).is_dir()

    perm_path = tmp_path / "permissions.toml"
    assert perm_path.is_file()
    perm_data = tomllib.loads(perm_path.read_text(encoding="utf-8"))
    assert perm_data["version"] == 1
    assert perm_data["defaults"] == {"chat": "ask", "autonomous": "deny"}
    rule_ids = [r["id"] for r in perm_data["rules"]]
    assert rule_ids == [
        "allow-cognitive-and-skills",
        "allow-workspace-read-write",
        "allow-web-read",
        "shell-chat-allow",
        "shell-autonomous-ask",
    ]
    assert perm_data["rules"][3]["tool"] == "run_shell"
    assert perm_data["rules"][4]["tool"] == "run_shell"

    mcp_path = tmp_path / "mcp.json"
    assert mcp_path.is_file()
    assert json.loads(mcp_path.read_text(encoding="utf-8")) == {"mcpServers": {}}

    agents_text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "gwa inspect --json" in agents_text

    # Existing user edits are preserved unless refresh_agents_md=True
    (tmp_path / "AGENTS.md").write_text("custom", encoding="utf-8")
    perm_path.write_text("# custom perm\n", encoding="utf-8")
    mcp_path.write_text('{"mcpServers": {"keep": {}}}\n', encoding="utf-8")
    bootstrap_agent_home(cfg, refresh_agents_md=False)
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "custom"
    assert perm_path.read_text(encoding="utf-8") == "# custom perm\n"
    assert json.loads(mcp_path.read_text(encoding="utf-8")) == {"mcpServers": {"keep": {}}}

    bootstrap_agent_home(cfg, refresh_agents_md=True)
    assert "gwa inspect --json" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert perm_path.read_text(encoding="utf-8") == "# custom perm\n"

    repo_agents_doc = Path(__file__).resolve().parent.parent / "docs" / "EXTERNAL_AGENTS.md"
    assert repo_agents_doc.is_file()
    assert repo_agents_doc.read_text(encoding="utf-8") == (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
