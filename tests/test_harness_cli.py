from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from click.testing import CliRunner
from rich.console import Console

from gwa.cli.main import (
    SlashCommandHandler,
    cli,
    render_event_line,
)


def _write_sample_skill(skill_dir: Path, name: str = "demo-skill") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Demo skill for CLI testing\n---\n# Body\nDo stuff.\n",
        encoding="utf-8",
    )
    (skill_dir / "references").mkdir(exist_ok=True)
    (skill_dir / "references" / "notes.md").write_text("reference note\n", encoding="utf-8")
    return skill_dir


def _write_sample_pet(pet_dir: Path, pet_id: str = "tiny-cat") -> Path:
    (pet_dir / "animations").mkdir(parents=True, exist_ok=True)
    (pet_dir / "animations" / "idle.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"></svg>',
        encoding="utf-8",
    )
    (pet_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": pet_id,
                "name": "Tiny Cat",
                "version": "1.0.0",
                "states": {"idle": ["animations/idle.svg"]},
            }
        ),
        encoding="utf-8",
    )
    return pet_dir


def _write_sample_theme(theme_dir: Path, theme_id: str = "warm-paper") -> Path:
    theme_dir.mkdir(parents=True, exist_ok=True)
    (theme_dir / "theme.css").write_text(":root { --gwa-accent: #ea580c; }\n", encoding="utf-8")
    (theme_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": theme_id,
                "name": "Warm Paper",
                "version": "1.0.0",
                "mode": "light",
                "tokens": {"accent": "#ea580c"},
                "stylesheet": "theme.css",
            }
        ),
        encoding="utf-8",
    )
    return theme_dir


def test_cli_init_inspect_doctor_and_perm_json_contract(tmp_path: Path):
    runner = CliRunner()

    r_init = runner.invoke(cli, ["init", "--agent-home", str(tmp_path), "--json"])
    assert r_init.exit_code == 0, r_init.output
    d_init = json.loads(r_init.output)
    assert d_init["ok"] is True and d_init["command"] == "init"
    assert "\x1b[" not in r_init.output

    # Secret redaction in inspect
    (tmp_path / "config.toml").write_text(
        'api_key = "sk-live-secret"\n'
        'tavily_api_key = "tvly-secret"\n'
        'voice_stt_api_key = "stt-secret"\n'
        'voice_tts_api_key = "tts-secret"\n',
        encoding="utf-8",
    )

    r_inspect = runner.invoke(cli, ["inspect", "--agent-home", str(tmp_path), "--json"])
    assert r_inspect.exit_code == 0, r_inspect.output
    assert "sk-live-secret" not in r_inspect.output
    assert "tvly-secret" not in r_inspect.output
    assert "stt-secret" not in r_inspect.output
    assert "tts-secret" not in r_inspect.output
    d_inspect = json.loads(r_inspect.output)
    assert d_inspect["ok"] is True and d_inspect["command"] == "inspect"
    assert d_inspect["data"]["ui"]["active_pet"] == "default-orb"
    assert d_inspect["data"]["ui"]["active_theme"] == "default-light"
    assert d_inspect["data"]["daemon"]["reachable"] is False

    r_doc = runner.invoke(cli, ["doctor", "--agent-home", str(tmp_path), "--json"])
    assert r_doc.exit_code == 0, r_doc.output
    d_doc = json.loads(r_doc.output)
    assert d_doc["ok"] is True and d_doc["data"]["healthy"] is True
    assert isinstance(d_doc["data"]["checks"], list) and len(d_doc["data"]["checks"]) >= 6

    # Add, list, defaults, test & remove permission rule via CLI
    r_add = runner.invoke(
        cli,
        [
            "perm",
            "add-rule",
            "--agent-home",
            str(tmp_path),
            "--id",
            "allow-pytest",
            "--channel",
            "autonomous",
            "--tool",
            "run_shell",
            "--effect",
            "allow",
            "--command-prefix",
            "pytest",
            "--json",
        ],
    )
    assert r_add.exit_code == 0, r_add.output
    d_add = json.loads(r_add.output)
    assert d_add["ok"] is True and d_add["command"] == "perm.add-rule"
    assert d_add["data"]["daemon_synced"] is False

    r_test = runner.invoke(
        cli,
        [
            "perm",
            "test",
            "--agent-home",
            str(tmp_path),
            "--channel",
            "autonomous",
            "--tool",
            "run_shell",
            "--args",
            '{"command": "pytest -q"}',
            "--json",
        ],
    )
    assert r_test.exit_code == 0, r_test.output
    assert json.loads(r_test.output)["data"]["effect"] == "allow"

    r_list = runner.invoke(cli, ["perm", "list", "--agent-home", str(tmp_path), "--json"])
    assert r_list.exit_code == 0
    assert any(r["id"] == "allow-pytest" for r in json.loads(r_list.output)["data"]["rules"])

    r_def = runner.invoke(
        cli,
        ["perm", "defaults", "--agent-home", str(tmp_path), "--autonomous", "ask", "--json"],
    )
    assert r_def.exit_code == 0
    assert json.loads(r_def.output)["data"]["defaults"]["autonomous"] == "ask"

    r_rm = runner.invoke(
        cli, ["perm", "remove-rule", "--agent-home", str(tmp_path), "allow-pytest", "--json"]
    )
    assert r_rm.exit_code == 0
    assert json.loads(r_rm.output)["data"]["removed"] is True


def test_cli_skill_pet_theme_mcp_and_validation_exit_code_2(tmp_path: Path):
    runner = CliRunner()
    home = tmp_path / "home"
    runner.invoke(cli, ["init", "--agent-home", str(home), "--json"])

    # Invalid server name returns exit code 2 + structured JSON error
    r_bad = runner.invoke(
        cli,
        ["mcp", "add", "--agent-home", str(home), "bad name!", "--command", "echo", "--json"],
    )
    assert r_bad.exit_code == 2
    err = json.loads(r_bad.output)
    assert err["ok"] is False and err["code"] == "INVALID_ARGUMENT"

    # EXTERNAL_AGENTS.md exact syntax: `--args -y @pkg --env GITHUB_TOKEN='${GITHUB_TOKEN}'`
    r_mcp_add = runner.invoke(
        cli,
        [
            "mcp",
            "add",
            "github",
            "--agent-home",
            str(home),
            "--transport",
            "stdio",
            "--command",
            "npx",
            "--args",
            "-y",
            "@modelcontextprotocol/server-github",
            "--env",
            "GITHUB_TOKEN=${GITHUB_TOKEN}",
            "--json",
        ],
    )
    assert r_mcp_add.exit_code == 0, r_mcp_add.output
    d_mcp = json.loads(r_mcp_add.output)
    assert d_mcp["ok"] is True and d_mcp["command"] == "mcp.add"
    assert d_mcp["data"]["config"]["args"] == ["-y", "@modelcontextprotocol/server-github"]
    assert d_mcp["data"]["config"]["env"] == {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}

    r_mcp_dis = runner.invoke(cli, ["mcp", "disable", "--agent-home", str(home), "github", "--json"])
    assert r_mcp_dis.exit_code == 0 and json.loads(r_mcp_dis.output)["data"]["enabled"] is False
    r_mcp_en = runner.invoke(cli, ["mcp", "enable", "--agent-home", str(home), "github", "--json"])
    assert r_mcp_en.exit_code == 0 and json.loads(r_mcp_en.output)["data"]["enabled"] is True
    r_mcp_list = runner.invoke(cli, ["mcp", "list", "--agent-home", str(home), "--json"])
    assert r_mcp_list.exit_code == 0
    assert any(s["name"] == "github" for s in json.loads(r_mcp_list.output)["data"]["servers"])
    r_mcp_rm = runner.invoke(cli, ["mcp", "remove", "--agent-home", str(home), "github", "--json"])
    assert r_mcp_rm.exit_code == 0 and json.loads(r_mcp_rm.output)["data"]["removed"] is True

    # Invalid perm --args JSON -> exit code 2
    r_bad_args = runner.invoke(
        cli,
        [
            "perm",
            "test",
            "--agent-home",
            str(home),
            "--channel",
            "chat",
            "--tool",
            "run_shell",
            "--args",
            "{not-json",
            "--json",
        ],
    )
    assert r_bad_args.exit_code == 2
    assert json.loads(r_bad_args.output)["code"] == "INVALID_ARGUMENT"

    # Skill install / list / show / disable / enable / remove
    src_skill = _write_sample_skill(tmp_path / "demo-skill")
    r_sk_inst = runner.invoke(
        cli, ["skill", "install", "--agent-home", str(home), str(src_skill), "--json"]
    )
    assert r_sk_inst.exit_code == 0, r_sk_inst.output
    r_sk_show = runner.invoke(
        cli, ["skill", "show", "--agent-home", str(home), "demo-skill", "--json"]
    )
    assert r_sk_show.exit_code == 0
    assert "Do stuff." in json.loads(r_sk_show.output)["data"]["content"]
    r_sk_dis = runner.invoke(
        cli, ["skill", "disable", "--agent-home", str(home), "demo-skill", "--json"]
    )
    assert r_sk_dis.exit_code == 0 and json.loads(r_sk_dis.output)["data"]["enabled"] is False
    r_sk_en = runner.invoke(
        cli, ["skill", "enable", "--agent-home", str(home), "demo-skill", "--json"]
    )
    assert r_sk_en.exit_code == 0 and json.loads(r_sk_en.output)["data"]["enabled"] is True
    r_sk_rm = runner.invoke(
        cli, ["skill", "remove", "--agent-home", str(home), "demo-skill", "--json"]
    )
    assert r_sk_rm.exit_code == 0 and json.loads(r_sk_rm.output)["data"]["removed"] is True

    # Pet validate / install / set / list / remove
    src_pet = _write_sample_pet(tmp_path / "tiny-cat")
    r_pet_val = runner.invoke(
        cli, ["pet", "validate", "--agent-home", str(home), str(src_pet), "--json"]
    )
    assert r_pet_val.exit_code == 0, r_pet_val.output
    r_pet_inst = runner.invoke(
        cli, ["pet", "install", "--agent-home", str(home), str(src_pet), "--json"]
    )
    assert r_pet_inst.exit_code == 0, r_pet_inst.output
    r_pet_set = runner.invoke(
        cli, ["pet", "set", "--agent-home", str(home), "tiny-cat", "--json"]
    )
    assert r_pet_set.exit_code == 0
    assert json.loads(r_pet_set.output)["data"]["active_pet"] == "tiny-cat"
    r_pet_rm = runner.invoke(
        cli, ["pet", "remove", "--agent-home", str(home), "tiny-cat", "--json"]
    )
    assert r_pet_rm.exit_code == 0

    # Theme validate / install / set roundtrip / remove
    src_theme = _write_sample_theme(tmp_path / "warm-paper")
    assert (
        runner.invoke(
            cli, ["theme", "validate", "--agent-home", str(home), str(src_theme), "--json"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli, ["theme", "install", "--agent-home", str(home), str(src_theme), "--json"]
        ).exit_code
        == 0
    )
    r_theme = runner.invoke(
        cli, ["theme", "set", "--agent-home", str(home), "default-dark", "--json"]
    )
    assert r_theme.exit_code == 0
    assert json.loads(r_theme.output)["data"]["active_theme"] == "default-dark"
    assert (
        runner.invoke(
            cli, ["theme", "remove", "--agent-home", str(home), "warm-paper", "--json"]
        ).exit_code
        == 0
    )


def test_cli_voice_workspace_and_approvals(tmp_path: Path):
    runner = CliRunner()
    home = tmp_path / "home"
    runner.invoke(cli, ["init", "--agent-home", str(home), "--json"])

    # Voice status
    r_vs = runner.invoke(cli, ["voice", "status", "--agent-home", str(home), "--json"])
    assert r_vs.exit_code == 0, r_vs.output
    vs = json.loads(r_vs.output)
    assert vs["ok"] is True and vs["data"]["stt"]["provider"] == "disabled"

    # Voice speak fails gracefully when disabled (exit code 1)
    r_speak = runner.invoke(
        cli, ["voice", "speak", "--agent-home", str(home), "hello", "--json"]
    )
    assert r_speak.exit_code == 1
    assert json.loads(r_speak.output)["ok"] is False

    # Workspace info / files / export
    (home / "workspace" / "hello.txt").write_text("hi", encoding="utf-8")
    r_wi = runner.invoke(cli, ["workspace", "info", "--agent-home", str(home), "--json"])
    assert r_wi.exit_code == 0
    assert json.loads(r_wi.output)["data"]["file_count"] >= 1

    r_wf = runner.invoke(cli, ["workspace", "files", "--agent-home", str(home), "--json"])
    assert r_wf.exit_code == 0
    assert "hello.txt" in json.loads(r_wf.output)["data"]["files"]

    archive_path = tmp_path / "snap.tar.gz"
    r_we = runner.invoke(
        cli, ["workspace", "export", "--agent-home", str(home), str(archive_path), "--json"]
    )
    assert r_we.exit_code == 0 and archive_path.is_file()
    with tarfile.open(archive_path, "r:gz") as tf:
        assert any(n.endswith("SELF.md") for n in tf.getnames())

    # Approvals list / approve / deny locally via SQLite
    from gwa.storage.db import StateStore

    store = StateStore(home / "state.db")
    store.initialize()
    apr1 = store.create_approval("autonomous", "run_shell", {"command": "ls"}, "need ok")
    apr2 = store.create_approval("autonomous", "run_shell", {"command": "rm x"}, "danger")

    r_aprs = runner.invoke(
        cli, ["perm", "approvals", "--agent-home", str(home), "--status", "pending", "--json"]
    )
    assert r_aprs.exit_code == 0
    assert len(json.loads(r_aprs.output)["data"]["approvals"]) == 2

    r_ok = runner.invoke(
        cli,
        ["perm", "approve", "--agent-home", str(home), apr1.id, "--remember", "once", "--json"],
    )
    assert r_ok.exit_code == 0
    assert json.loads(r_ok.output)["data"]["status"] == "approved"

    r_deny = runner.invoke(cli, ["perm", "deny", "--agent-home", str(home), apr2.id, "--json"])
    assert r_deny.exit_code == 0
    assert json.loads(r_deny.output)["data"]["status"] == "denied"


@pytest.mark.asyncio
async def test_slash_commands_sleep_wake_mute_unmute_approvals():
    sleep_fn = AsyncMock(return_value={"sleeping": True})
    wake_fn = AsyncMock(return_value={"sleeping": False})
    mute_fn = AsyncMock(return_value={"muted": True})
    unmute_fn = AsyncMock(return_value={"muted": False})
    approvals_fn = AsyncMock(
        return_value=[
            {
                "id": "apr-1234abcd",
                "channel": "autonomous",
                "tool_name": "run_shell",
                "args_json": '{"command": "pytest"}',
                "reason": "needs approval",
            }
        ]
    )

    handler = SlashCommandHandler(
        sleep_agent=sleep_fn,
        wake_agent=wake_fn,
        mute_agent=mute_fn,
        unmute_agent=unmute_fn,
        list_approvals=approvals_fn,
    )

    assert "sleep" in (await handler.handle("sleep")).message.lower()
    sleep_fn.assert_awaited_once()
    assert "awake" in (await handler.handle("wake")).message.lower() or "woke" in (
        await handler.handle("wake")
    ).message.lower() or "wake" in (await handler.handle("wake")).message.lower()
    wake_fn.assert_awaited_once()
    assert "muted" in (await handler.handle("mute")).message.lower()
    mute_fn.assert_awaited_once()
    assert "unmuted" in (await handler.handle("unmute")).message.lower()
    unmute_fn.assert_awaited_once()
    r_apr = await handler.handle("approvals")
    approvals_fn.assert_awaited_once()
    assert "apr-1234abcd" in r_apr.message and "run_shell" in r_apr.message

    r_help = await handler.handle("help")
    for cmd in ("/sleep", "/wake", "/mute", "/unmute", "/approvals"):
        assert cmd in r_help.message


@pytest.mark.asyncio
async def test_inline_approval_prompt_posts_choice_to_daemon():
    from gwa.cli.main import prompt_approval_inline

    posted: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posted.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"status": "approved"})

    buf = io.StringIO()
    console = Console(file=buf, width=100, force_terminal=False, no_color=True)
    payload = {
        "id": "apr-deadbeef",
        "channel": "chat",
        "tool_name": "run_shell",
        "args": {"command": "echo hi"},
        "reason": "needs ok",
    }

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://daemon"
    ) as client:
        res1 = await prompt_approval_inline(client, console, payload, ask_fn=AsyncMock(return_value="1"))
        res2 = await prompt_approval_inline(client, console, payload, ask_fn=AsyncMock(return_value="2"))
        res3 = await prompt_approval_inline(client, console, payload, ask_fn=AsyncMock(return_value="3"))

    assert res1 == ("approve", "once")
    assert res2 == ("approve", "rule")
    assert res3 == ("deny", "once")
    assert posted == [
        ("/api/approvals/apr-deadbeef/resolve", {"decision": "approve", "remember": "once", "resolved_by": "cli"}),
        ("/api/approvals/apr-deadbeef/resolve", {"decision": "approve", "remember": "rule", "resolved_by": "cli"}),
        ("/api/approvals/apr-deadbeef/resolve", {"decision": "deny", "remember": "once", "resolved_by": "cli"}),
    ]


def test_render_event_line_permission_requested_always_visible():
    rendered = render_event_line(
        "permission_requested",
        {"id": "apr-1111aaaa", "channel": "autonomous", "tool_name": "run_shell", "reason": "check"},
        show_watch=False,
        show_thinking=False,
    )
    assert rendered is not None
    assert "apr-1111aaaa" in rendered and "run_shell" in rendered


def test_daemon_sync_notification_when_daemon_mocked(tmp_path: Path, monkeypatch):
    calls: list[tuple[str, str]] = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"status": "ok"}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, url, json=None):
            calls.append((method, url))
            return _FakeResp()

    monkeypatch.setattr("gwa.cli.harness_cmds.httpx.Client", _FakeClient)

    runner = CliRunner()
    runner.invoke(cli, ["init", "--agent-home", str(tmp_path), "--json"])
    r = runner.invoke(
        cli,
        [
            "perm",
            "add-rule",
            "--agent-home",
            str(tmp_path),
            "--id",
            "sync-test",
            "--channel",
            "chat",
            "--tool",
            "foo",
            "--effect",
            "allow",
            "--json",
        ],
    )
    assert r.exit_code == 0
    data = json.loads(r.output)["data"]
    assert data["daemon_synced"] is True
    assert any(method == "POST" and url.endswith("/api/permissions/reload") for method, url in calls)


def test_cli_web_status_test_and_doctor_search_check(tmp_path: Path, monkeypatch):
    import gwa.tools.web as web_module

    runner = CliRunner()
    home = tmp_path / "home"
    runner.invoke(cli, ["init", "--agent-home", str(home), "--json"])

    # Default auto status
    r_st = runner.invoke(cli, ["web", "status", "--agent-home", str(home), "--json"])
    assert r_st.exit_code == 0, r_st.output
    st = json.loads(r_st.output)
    assert st["ok"] is True
    assert st["data"]["provider"] == "auto"
    assert st["data"]["ready"] is True

    # Mocked live smoke test via `gwa web test`
    monkeypatch.setattr(
        web_module,
        "_search_ddgs_sync",
        lambda query, max_results, proxy=None: [
            {"title": "Smoke", "url": "https://example.com", "snippet": f"hit:{query}"}
        ],
    )
    r_test = runner.invoke(cli, ["web", "test", "gwt", "--agent-home", str(home), "--json"])
    assert r_test.exit_code == 0, r_test.output
    td = json.loads(r_test.output)
    assert td["ok"] is True
    assert td["data"]["provider"] == "ddgs"
    assert td["data"]["count"] == 1

    # Secret redaction in inspect + doctor reports error when explicit provider misses key
    (home / "config.toml").write_text(
        '[search]\nprovider = "brave"\nbrave_api_key = "bsa-top-secret"\n',
        encoding="utf-8",
    )
    r_insp = runner.invoke(cli, ["inspect", "--agent-home", str(home), "--json"])
    assert r_insp.exit_code == 0
    insp = json.loads(r_insp.output)["data"]
    assert insp["config"]["brave_api_key"] == "***"
    assert "bsa-top-secret" not in r_insp.output
    assert insp["search"]["provider"] == "brave"

    (home / "config.toml").write_text('[search]\nprovider = "brave"\n', encoding="utf-8")
    r_doc = runner.invoke(cli, ["doctor", "--agent-home", str(home), "--json"])
    assert r_doc.exit_code == 1
    doc = json.loads(r_doc.output)["data"]
    search_checks = [c for c in doc["checks"] if c["name"] == "search"]
    assert len(search_checks) == 1 and search_checks[0]["ok"] is False

