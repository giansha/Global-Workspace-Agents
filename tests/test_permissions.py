"""Tests for unified Tool PermissionEngine, precedence rules, and approval queue."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from gwa.bootstrap import bootstrap_agent_home
from gwa.config import GWAConfig, load_config
from gwa.permissions.policy import PermissionEngine, PermissionRule
from gwa.storage.db import StateStore
from gwa.tools.cognitive import build_cognitive_tools
from gwa.tools.registry import ToolContext, ToolRegistry, ToolResult, ToolSpec
from gwa.tools.sandbox import build_sandbox_tools
from gwa.tools.web import build_web_tools


def test_deny_wins_and_last_match_allow_overrides_ask(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = PermissionEngine(tmp_path / "permissions.toml", store, tmp_path / "workspace")

    shell_spec = ToolSpec(
        name="run_shell",
        description="shell",
        parameters={},
        handler=lambda **_: ToolResult(True, "ok", "ok"),
        source="builtin:sandbox",
        risk_level="exec",
    )
    # Default baseline asks on autonomous run_shell
    dec = engine.evaluate(shell_spec, {"command": "pytest -q"}, ToolContext(channel="autonomous"))
    assert dec.effect == "ask"
    assert dec.rule_id == "shell-autonomous-ask"

    # Appending narrower allow rule overrides earlier broad ask (Review Focus #1)
    engine.add_rule(
        PermissionRule(
            id="allow-pytest",
            channel="autonomous",
            tool="run_shell",
            effect="allow",
            command_prefix=["pytest"],
        )
    )
    assert engine.evaluate(shell_spec, {"command": "pytest -q"}, ToolContext(channel="autonomous")).effect == "allow"
    assert engine.evaluate(shell_spec, {"command": "pytest_evil"}, ToolContext(channel="autonomous")).effect == "ask"
    assert engine.evaluate(shell_spec, {"command": "rm -rf foo"}, ToolContext(channel="autonomous")).effect == "ask"

    # Explicit deny STILL wins even when an allow rule appears later (Review Focus #1)
    engine.add_rule(
        PermissionRule(
            id="deny-curl",
            channel="*",
            tool="run_shell",
            effect="deny",
            command_prefix=["curl"],
        )
    )
    engine.add_rule(
        PermissionRule(
            id="allow-all-shell",
            channel="*",
            tool="run_shell",
            effect="allow",
        )
    )
    assert engine.evaluate(shell_spec, {"command": "curl https://x.test"}, ToolContext(channel="chat")).effect == "deny"
    assert engine.evaluate(shell_spec, {"command": "echo ok"}, ToolContext(channel="chat")).effect == "allow"


@pytest.mark.asyncio
async def test_autonomous_ask_is_nonblocking_and_once_token_consumed(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    requested: list[str] = []
    engine = PermissionEngine(
        tmp_path / "permissions.toml",
        store,
        tmp_path / "workspace",
        on_approval_requested=lambda a: requested.append(a.id),
    )
    reg = ToolRegistry()
    reg.set_permission_engine(engine)
    reg.register(
        ToolSpec(
            name="run_shell",
            description="s",
            parameters={},
            handler=lambda command: ToolResult(True, f"ran:{command}", "ran"),
            source="builtin:sandbox",
            risk_level="exec",
        )
    )

    # First autonomous call queues approval immediately without blocking
    res1 = await reg.execute("run_shell", {"command": "echo hi"}, ctx=ToolContext(channel="autonomous"))
    assert not res1.success and len(requested) == 1
    assert "approval queued" in res1.summary
    assert requested[0] in res1.output
    assert requested[0] in res1.summary

    # Approving once creates a single-use token for identical canonical args
    engine.resolve_approval(requested[0], "approve", remember="once")
    # Different args do NOT consume or match the token
    res_diff = await reg.execute("run_shell", {"command": "echo bye"}, ctx=ToolContext(channel="autonomous"))
    assert not res_diff.success and len(requested) == 2

    # Identical args succeed once
    res2 = await reg.execute("run_shell", {"command": "echo hi"}, ctx=ToolContext(channel="autonomous"))
    assert res2.success and res2.output == "ran:echo hi"

    # Second call re-queues because once-token was consumed
    res3 = await reg.execute("run_shell", {"command": "echo hi"}, ctx=ToolContext(channel="autonomous"))
    assert not res3.success and len(requested) == 3


@pytest.mark.asyncio
async def test_chat_ask_awaits_resolution_and_remember_rule_persists(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = PermissionEngine(
        tmp_path / "permissions.toml",
        store,
        tmp_path / "workspace",
        approval_timeout_sec=5,
    )
    reg = ToolRegistry()
    reg.set_permission_engine(engine)
    reg.register(
        ToolSpec(
            name="mcp__gh__create_issue",
            description="gh",
            parameters={},
            handler=lambda title: ToolResult(True, title, "ok"),
            source="mcp:gh",
            risk_level="external",
        )
    )

    async def _approve_soon():
        for _ in range(50):
            pending = store.list_approvals(status="pending")
            if pending:
                engine.resolve_approval(pending[0].id, "approve", remember="rule")
                return
            await asyncio.sleep(0.02)

    task = asyncio.create_task(_approve_soon())
    res = await reg.execute("mcp__gh__create_issue", {"title": "bug"}, ctx=ToolContext(channel="chat"))
    await task
    assert res.success and res.output == "bug"

    # Reload from disk: appended allow rule persists across restarts
    engine2 = PermissionEngine(tmp_path / "permissions.toml", store, tmp_path / "workspace")
    spec = reg.get("mcp__gh__create_issue")
    assert spec is not None
    assert engine2.evaluate(spec, {"title": "bug2"}, ToolContext(channel="chat")).effect == "allow"


@pytest.mark.asyncio
async def test_chat_deny_timeout_and_session_remember(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = PermissionEngine(
        tmp_path / "permissions.toml",
        store,
        tmp_path / "workspace",
        approval_timeout_sec=0.1,
    )
    reg = ToolRegistry()
    reg.set_permission_engine(engine)
    reg.register(
        ToolSpec(
            name="mcp__slack__post",
            description="slack",
            parameters={},
            handler=lambda text: ToolResult(True, f"sent:{text}", "sent"),
            source="mcp:slack",
            risk_level="external",
        )
    )

    # Timeout marks expired and returns permission denied
    timed_out = await reg.execute("mcp__slack__post", {"text": "hi"}, ctx=ToolContext(channel="chat"))
    assert not timed_out.success
    assert "permission denied" in timed_out.summary
    assert store.list_approvals(status="expired")

    # Explicit deny
    engine.approval_timeout_sec = 5

    async def _resolve(decision: str, remember: str = "once"):
        for _ in range(50):
            pending = store.list_approvals(status="pending")
            if pending:
                engine.resolve_approval(pending[0].id, decision, remember=remember)
                return
            await asyncio.sleep(0.02)

    t_deny = asyncio.create_task(_resolve("deny"))
    denied = await reg.execute("mcp__slack__post", {"text": "no"}, ctx=ToolContext(channel="chat"))
    await t_deny
    assert not denied.success and "permission denied" in denied.summary

    # Session remember allows subsequent chat calls in memory without writing to TOML
    t_sess = asyncio.create_task(_resolve("approve", remember="session"))
    ok1 = await reg.execute("mcp__slack__post", {"text": "one"}, ctx=ToolContext(channel="chat"))
    await t_sess
    assert ok1.success and ok1.output == "sent:one"
    ok2 = await reg.execute("mcp__slack__post", {"text": "two"}, ctx=ToolContext(channel="chat"))
    assert ok2.success and ok2.output == "sent:two"
    # Fresh engine reload does NOT have the session approval
    engine_fresh = PermissionEngine(tmp_path / "permissions.toml", store, tmp_path / "workspace")
    spec = reg.get("mcp__slack__post")
    assert spec is not None
    assert engine_fresh.evaluate(spec, {"text": "three"}, ToolContext(channel="chat")).effect == "ask"


def test_argument_matchers_globs_defaults_and_rule_crud(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    ws = tmp_path / "workspace"
    ws.mkdir(exist_ok=True)
    engine = PermissionEngine(tmp_path / "permissions.toml", store, ws)

    # path_prefix matcher
    engine.add_rule(
        PermissionRule(
            id="deny-secrets",
            channel="*",
            tool=["read_file", "write_file"],
            effect="deny",
            path_prefix="secrets",
            reason="No secret access",
        )
    )
    rf = ToolSpec("read_file", "rf", {}, lambda **_: ToolResult(True, "", ""), source="builtin:sandbox", risk_level="read")
    assert engine.evaluate(rf, {"path": "secrets/key.txt"}, ToolContext(channel="chat")).effect == "deny"
    assert engine.evaluate(rf, {"path": "./secrets/sub/a"}, ToolContext(channel="chat")).effect == "deny"
    assert engine.evaluate(rf, {"path": "notes/ok.md"}, ToolContext(channel="chat")).effect == "allow"

    # domain allowlist / denylist
    engine.add_rule(
        PermissionRule(
            id="deny-evil-domain",
            channel="*",
            tool="web_fetch",
            effect="deny",
            domain_denylist=["evil.example"],
        )
    )
    engine.add_rule(
        PermissionRule(
            id="ask-external-domain",
            channel="*",
            tool="web_fetch",
            effect="ask",
            domain_allowlist=["docs.python.org"],
        )
    )
    wf = ToolSpec("web_fetch", "wf", {}, lambda **_: ToolResult(True, "", ""), source="builtin:web", risk_level="network")
    assert engine.evaluate(wf, {"url": "https://sub.evil.example/page"}, ToolContext(channel="chat")).effect == "deny"
    assert engine.evaluate(wf, {"url": "https://docs.python.org/3/"}, ToolContext(channel="chat")).effect == "ask"
    assert engine.evaluate(wf, {"url": "https://example.org/"}, ToolContext(channel="chat")).effect == "allow"

    # command_regex + fnmatch glob
    engine.add_rule(
        PermissionRule(
            id="deny-piped-sh",
            channel="*",
            tool="run_*",
            effect="deny",
            command_regex=r"\|\s*(sh|bash)\b",
        )
    )
    rs = ToolSpec("run_shell", "rs", {}, lambda **_: ToolResult(True, "", ""), source="builtin:sandbox", risk_level="exec")
    assert engine.evaluate(rs, {"command": "echo hi | sh"}, ToolContext(channel="chat")).effect == "deny"

    # set_defaults, remove_rule, to_dict, uniqueness
    with pytest.raises(ValueError):
        engine.add_rule(PermissionRule(id="deny-secrets", channel="*", tool="read_file", effect="deny"))
    defaults = engine.set_defaults(chat="deny", autonomous="ask")
    assert defaults == {"chat": "deny", "autonomous": "ask"}
    assert engine.remove_rule("deny-secrets") is True
    assert engine.remove_rule("nonexistent") is False
    data = engine.to_dict()
    assert data["version"] == 1
    assert data["defaults"] == {"chat": "deny", "autonomous": "ask"}
    assert all(r["id"] != "deny-secrets" for r in data["rules"])


def test_builtin_tool_sources_risk_levels_and_unregister_by_source(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path)
    store = StateStore(tmp_path / "state.db")
    reg = ToolRegistry()

    for t in build_sandbox_tools(tmp_path / "workspace", cfg):
        reg.register(t)
    for t in build_web_tools(cfg):
        reg.register(t)
    for t in build_cognitive_tools(store):
        reg.register(t)

    assert reg.get("read_file").source == "builtin:sandbox"
    assert reg.get("read_file").risk_level == "read"
    assert reg.get("write_file").source == "builtin:sandbox"
    assert reg.get("write_file").risk_level == "write"
    assert reg.get("list_files").source == "builtin:sandbox"
    assert reg.get("list_files").risk_level == "read"
    assert reg.get("run_shell").source == "builtin:sandbox"
    assert reg.get("run_shell").risk_level == "exec"

    assert reg.get("web_search").source == "builtin:web"
    assert reg.get("web_search").risk_level == "network"
    assert reg.get("web_fetch").source == "builtin:web"
    assert reg.get("web_fetch").risk_level == "network"

    assert reg.get("manage_thread").source == "builtin:cognitive"
    assert reg.get("update_belief").source == "builtin:cognitive"
    assert reg.get("update_user_model").source == "builtin:cognitive"
    assert reg.get("message_user").source == "builtin:cognitive"

    removed = reg.unregister_by_source("builtin:web")
    assert removed == 2
    assert reg.get("web_search") is None
    assert reg.get("web_fetch") is None
    assert reg.get("read_file") is not None


def test_command_prefix_blocks_shell_chaining_on_allow_and_catches_chained_deny(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = PermissionEngine(tmp_path / "permissions.toml", store, tmp_path / "workspace")
    shell_spec = ToolSpec(
        name="run_shell",
        description="shell",
        parameters={},
        handler=lambda **_: ToolResult(True, "ok", "ok"),
        source="builtin:sandbox",
        risk_level="exec",
    )

    engine.add_rule(
        PermissionRule(
            id="allow-pytest",
            channel="autonomous",
            tool="run_shell",
            effect="allow",
            command_prefix=["pytest"],
        )
    )
    engine.add_rule(
        PermissionRule(
            id="deny-curl",
            channel="*",
            tool="run_shell",
            effect="deny",
            command_prefix=["curl"],
        )
    )

    assert engine.evaluate(shell_spec, {"command": "pytest -q"}, ToolContext(channel="autonomous")).effect == "allow"
    # Chaining / substitution must NOT match prefix allow rule
    assert engine.evaluate(shell_spec, {"command": "pytest -q && ls"}, ToolContext(channel="autonomous")).effect == "ask"
    assert engine.evaluate(shell_spec, {"command": "pytest $(whoami)"}, ToolContext(channel="autonomous")).effect == "ask"
    # Chained deny must still trigger deny even when not first segment
    assert engine.evaluate(shell_spec, {"command": "echo ok; curl https://evil.test"}, ToolContext(channel="chat")).effect == "deny"


@pytest.mark.asyncio
async def test_approval_uses_agent_purpose_and_ctx_intent(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = PermissionEngine(tmp_path / "permissions.toml", store, tmp_path / "workspace")
    reg = ToolRegistry()
    reg.set_permission_engine(engine)
    reg.register(
        ToolSpec(
            name="run_shell",
            description="shell",
            parameters={},
            handler=lambda command, purpose="": ToolResult(True, f"ran:{command}", "ok"),
            source="builtin:sandbox",
            risk_level="exec",
        )
    )

    # 1. Explicit purpose argument overrides generic policy boilerplate on approval card
    res1 = await reg.execute(
        "run_shell",
        {"command": "python -m pytest -q", "purpose": "运行测试验证修复是否生效"},
        ctx=ToolContext(channel="autonomous"),
    )
    assert not res1.success
    pending = store.list_approvals(status="pending")
    assert len(pending) == 1
    assert pending[0].reason == "运行测试验证修复是否生效"

    # Approving once allows retry of the same command even if purpose wording changes slightly
    engine.resolve_approval(pending[0].id, "approve", remember="once")
    res_retry = await reg.execute(
        "run_shell",
        {"command": "python -m pytest -q", "purpose": "重新跑一次测试"},
        ctx=ToolContext(channel="autonomous"),
    )
    assert res_retry.success and res_retry.output == "ran:python -m pytest -q"

    # 2. Without explicit purpose arg, ToolContext.intent (e.g. active autonomous direction) is used
    res2 = await reg.execute(
        "run_shell",
        {"command": "ls -la"},
        ctx=ToolContext(channel="autonomous", intent="检查沙箱工作区里的笔记目录"),
    )
    assert not res2.success
    pending2 = store.list_approvals(status="pending")
    assert len(pending2) == 1
    assert pending2[0].reason == "检查沙箱工作区里的笔记目录"

