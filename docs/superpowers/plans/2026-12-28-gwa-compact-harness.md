# GWA v2.1 Compact Agent Harness & Multimodal/Voice Protocol Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade GWA v2 into a compact, self-contained pure-Python Agent Harness with unified tool permission governance, first-class MCP and `SKILL.md` management, declarative Pet/Theme asset management, multimodal image + STT/TTS voice pipeline, and a machine-readable `--json` CLI + HTTP/SSE control plane for external coding agents.

**Architecture:** Evolve the existing Python 3.11+ `gwa/` package in-place without weakening GWA v2's dual-process cognitive loop, SQLite WAL three-stream source monitoring, or subconscious CoT routing. Add five focused packages (`gwa/permissions/`, `gwa/skills/`, `gwa/mcp/`, `gwa/assets/`, `gwa/media/`) plus `gwa/cli/harness_cmds.py`, wire them into `ToolRegistry`, `CognitiveEngine`, `AdaptiveScheduler`, and FastAPI `server.py`, and expose every capability via uniform `--json` CLI commands and additive `/api/*` endpoints.

**Tech Stack:** Python 3.11+, Pydantic v2, SQLite WAL, FastAPI + `sse-starlette`, `httpx`, `openai`, `mcp>=1.9.0`, `pyyaml>=6.0`, `python-multipart>=0.0.9`, `tomli-w>=1.0`, optional `edge-tts>=7.0`, Click, Pytest + `pytest-asyncio`.

**Spec:** [`docs/superpowers/specs/2026-12-28-gwa-compact-harness-design.md`](../specs/2026-12-28-gwa-compact-harness-design.md)

## Global Constraints

- Python `>=3.11`; cross-platform path containment via `Path.resolve().is_relative_to()` on macOS, Windows, and Linux.
- All 72 existing v2.0.0 tests must stay green; existing v2.0.0 `agent_home` directories and `state.db` files must migrate idempotently with zero data loss.
- Preserve Four-Layer Source Monitoring (`dialogue`, `inner_stream`, `action_log` physical split + `Source Provenance Guard`) and Subconscious CoT Routing (`traces.jsonl` isolation).
- Keep exact built-in tool names (`run_shell`, `read_file`, `write_file`, `list_files`, `web_search`, `web_fetch`, `manage_thread`, `update_belief`, `update_user_model`, `message_user`) plus additive `read_skill` and `mcp__<server>__<tool>`.
- Never store raw image/audio binaries in SQLite WAL; binaries live under `$AGENT_HOME/media/` and SQLite stores lightweight metadata in `dialogue.attachments_json`.
- Never block System 2 autonomous cycles waiting for interactive user approvals; System 2 queues `pending` approvals and immediately returns a structured `ToolResult(success=False, ...)`.
- `done` remains the strict terminal SSE event on `POST /api/chat` and `POST /api/voice/chat` (`audio_ready` / `voice_error` always precede `done`).
- Every new CLI harness subcommand supports `--json` returning `{"ok": true, "command": "...", "data": ...}` or `{"ok": false, "command": "...", "code": "...", "error": "..."}` with zero ANSI codes and exit codes `0` (OK), `1` (runtime error), `2` (validation error).
- Never persist expanded `${ENV_VAR}` secrets back to `mcp.json`, `config.toml`, `permissions.toml`, or workspace exports.

## Review Focus

1. **Permission precedence conflicts (`deny` vs. `remember="rule"`):** Appending an `allow` rule via `remember="rule"` must override an earlier broad `ask` rule (like `shell-autonomous-ask`), while an explicit `deny` rule must still block execution even when a later `allow` rule matches. *(Pinned in Task 2)*
2. **Zip-slip and symlink escape in Skill install & `read_skill`:** A `.zip` archive containing `../../escape.txt` or a skill file symlinked outside `$AGENT_HOME/skills/<name>/` must be rejected cleanly with zero files written outside the target skill directory. *(Pinned in Task 3)*
3. **Broken MCP server & missing `${ENV_VAR}` isolation:** A failing/timed-out MCP server or unresolved `${MISSING_VAR}` must transition only that server to `status="error"` without crashing daemon startup or preventing healthy MCP servers from registering tools. *(Pinned in Task 4)*
4. **Pet/Theme path traversal & secret leakage on workspace export:** Requests like `/api/pets/default-orb/assets/../../config.toml` or manifests referencing `../SELF.md` must fail validation/403, and `gwa workspace export` must exclude `config.toml`, `.env`, `state.db`, `logs/`, and `.cache/`. *(Pinned in Task 5)*
5. **Oversized/disallowed media upload, non-vision HTTP 400 fallback, and TTS failure resilience:** Disallowed MIME or >10 MB image uploads fail with `415`/`413`; a model rejecting `image_url` with HTTP 400 caches `_vision_unsupported` and retries with a text placeholder; a failing TTS provider emits non-fatal `voice_error` and still finishes SSE with terminal `done` carrying the text reply. *(Pinned in Tasks 6 & 7)*

---

## File Structure Map

- **Modify:** `pyproject.toml`, `gwa/__init__.py`, `gwa/config.py`, `gwa/bootstrap.py`, `gwa/storage/models.py`, `gwa/storage/db.py`, `gwa/tools/registry.py`, `gwa/tools/sandbox.py`, `gwa/tools/web.py`, `gwa/tools/cognitive.py`, `gwa/cognition/drives.py`, `gwa/cognition/context.py`, `gwa/cognition/engine.py`, `gwa/llm/client.py`, `gwa/runtime/scheduler.py`, `gwa/runtime/server.py`, `gwa/cli/main.py`
- **Create:**
  - `gwa/permissions/__init__.py`, `gwa/permissions/policy.py`
  - `gwa/skills/__init__.py`, `gwa/skills/manager.py`
  - `gwa/mcp/__init__.py`, `gwa/mcp/manager.py`
  - `gwa/assets/__init__.py`, `gwa/assets/manager.py`
  - `gwa/assets/defaults/pets/default-orb/{manifest.json,animations/idle.svg}`
  - `gwa/assets/defaults/themes/default-light/{manifest.json,theme.css}`
  - `gwa/assets/defaults/themes/default-dark/{manifest.json,theme.css}`
  - `gwa/media/__init__.py`, `gwa/media/store.py`, `gwa/media/voice.py`
  - `gwa/cli/harness_cmds.py`
  - `docs/EXTERNAL_AGENTS.md`
- **New Tests:**
  - `tests/test_harness_config_and_migrations.py`
  - `tests/test_permissions.py`
  - `tests/test_skills.py`
  - `tests/test_mcp_manager.py`
  - `tests/test_assets_and_workspace.py`
  - `tests/test_media_and_voice.py`
  - `tests/test_harness_integration_api.py`
  - `tests/test_harness_cli.py`

---

### Task 1: Dependencies, Config Tables, SQLite Migrations & Bootstrap

**Files:**
- Modify: `pyproject.toml`, `gwa/__init__.py`
- Modify: `gwa/config.py`
- Modify: `gwa/storage/models.py`, `gwa/storage/db.py`
- Modify: `gwa/bootstrap.py`
- Create: `docs/EXTERNAL_AGENTS.md`
- Test: `tests/test_harness_config_and_migrations.py`

**Interfaces:**
- Consumes: Existing `GWAConfig`, `load_config()`, `StateStore`, `bootstrap_agent_home()`.
- Produces:
  - `GWAConfig` additive fields from Spec §6 (`approval_timeout_sec`, `mcp_max_output_bytes`, `vision_enabled`, `max_vision_images_in_context`, `voice_stt_provider`, `voice_stt_base_url`, `voice_stt_api_key`, `voice_stt_model`, `voice_tts_provider`, `voice_tts_base_url`, `voice_tts_api_key`, `voice_tts_model`, `voice_tts_voice`, `voice_auto_speak_proactive`, `ui_default_pet`, `ui_default_theme`, `ui_default_muted`) and nested TOML table flattening in `load_config()`.
  - `DialogueEntry.attachments: list[dict[str, Any]]` + `PermissionApproval` dataclass in `gwa/storage/models.py`.
  - `StateStore`: idempotent `dialogue.attachments_json` migration, `append_dialogue(..., attachments=...)`, `append_dialogue_attachment(dialogue_id: int, attachment: dict[str, Any]) -> DialogueEntry`, and approval methods `create_approval(...)`, `get_approval(approval_id: str)`, `list_approvals(status: str | None = None, limit: int = 50)`, `resolve_approval(approval_id: str, status: str, remember_scope: str | None = None, resolved_by: str = "user")`, `expire_stale_approvals(max_age_sec: int = 86400) -> int`.
  - `bootstrap_agent_home(config: GWAConfig, *, refresh_agents_md: bool = False)` creating `skills/`, `pets/`, `themes/`, `media/`, default `permissions.toml`, `mcp.json`, and `AGENTS.md`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_harness_config_and_migrations.py`:

```python
import sqlite3
from pathlib import Path
from gwa.bootstrap import bootstrap_agent_home
from gwa.config import load_config
from gwa.storage.db import StateStore

def test_load_config_flattens_nested_toml_and_env_precedence(tmp_path: Path, monkeypatch):
    (tmp_path / "config.toml").write_text(
        '[permissions]\napproval_timeout_sec = 45\n'
        '[mcp]\nmax_output_bytes = 4096\n'
        '[vision]\nenabled = false\nmax_images_in_context = 2\n'
        '[voice]\nstt_provider = "openai_compat"\ntts_provider = "edge_tts"\nauto_speak_proactive = true\n'
        '[ui]\ndefault_pet = "cat"\ndefault_theme = "default-dark"\ndefault_muted = true\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("GWA_VISION_ENABLED", "true")
    cfg = load_config(agent_home=tmp_path)
    assert cfg.approval_timeout_sec == 45
    assert cfg.mcp_max_output_bytes == 4096
    assert cfg.vision_enabled is True  # env overrides toml
    assert cfg.max_vision_images_in_context == 2
    assert cfg.voice_stt_provider == "openai_compat"
    assert cfg.voice_tts_provider == "edge_tts"
    assert cfg.voice_auto_speak_proactive is True
    assert cfg.ui_default_pet == "cat"
    assert cfg.ui_default_theme == "default-dark"
    assert cfg.ui_default_muted is True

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

    entry = store.append_dialogue("assistant", "reactive_reply", "hello", attachments=[{"id": "m1", "kind": "image"}])
    updated = store.append_dialogue_attachment(entry.id, {"id": "m2", "kind": "audio"})
    assert [a["id"] for a in updated.attachments] == ["m1", "m2"]

    apr = store.create_approval("autonomous", "run_shell", {"command": "ls"}, "needs approval")
    assert apr.id.startswith("apr-") and apr.status == "pending"
    assert len(store.list_approvals(status="pending")) == 1
    resolved = store.resolve_approval(apr.id, "approved", remember_scope="rule", resolved_by="cli")
    assert resolved is not None and resolved.status == "approved" and resolved.remember_scope == "rule"

def test_bootstrap_creates_harness_dirs_and_agents_md(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    for sub in ("skills", "pets", "themes", "media", "workspace/notes", "logs"):
        assert (tmp_path / sub).is_dir()
    assert (tmp_path / "permissions.toml").is_file()
    assert (tmp_path / "mcp.json").is_file()
    assert "gwa inspect --json" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("custom", encoding="utf-8")
    bootstrap_agent_home(cfg, refresh_agents_md=False)
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "custom"
    bootstrap_agent_home(cfg, refresh_agents_md=True)
    assert "gwa inspect --json" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_harness_config_and_migrations.py -v`
Expected: FAIL (`AttributeError` / missing fields and methods).

- [ ] **Step 3: Update `pyproject.toml`, `gwa/__init__.py`, `gwa/config.py`, `gwa/storage/models.py`, `gwa/storage/db.py`, `gwa/bootstrap.py`, and create `docs/EXTERNAL_AGENTS.md`**

- Update `pyproject.toml` to bump `version = "2.1.0"`, add core dependencies `"mcp>=1.9.0"`, `"pyyaml>=6.0"`, `"python-multipart>=0.0.9"`, `"tomli-w>=1.0"`, and `[project.optional-dependencies] voice = ["edge-tts>=7.0"]`, and package data `include = ["gwa*"]` + `[tool.setuptools.package-data] "gwa.assets" = ["defaults/**/*"]`. Install any missing packages into the dev environment via `pip install -e ".[dev]"`.
- Update `gwa/__init__.py` `__version__ = "2.1.0"`.
- In `gwa/config.py`: add all 17 fields from Spec §6 with exact defaults and `_parse_bool_env` handling for `shell_allow_unsafe`, `vision_enabled`, `voice_auto_speak_proactive`, `ui_default_muted`. In `load_config()`, flatten nested tables `permissions`, `mcp`, `vision`, `voice`, `ui` (mapping `[vision] max_images_in_context -> max_vision_images_in_context`, `[permissions] approval_timeout_sec -> approval_timeout_sec`, `[mcp] max_output_bytes -> mcp_max_output_bytes`, and `<section>_<key>` for the rest) with precedence `defaults < nested tables < flat keys < GWA_* env vars`.
- In `gwa/storage/models.py`: add `attachments: list[dict[str, Any]] = field(default_factory=list)` to `DialogueEntry`, and add `@dataclass class PermissionApproval` with fields `id`, `channel`, `tool_name`, `args_json`, `reason`, `status`, `remember_scope`, `created_at`, `resolved_at`, `resolved_by`.
- In `gwa/storage/db.py`: add `attachments_json TEXT NOT NULL DEFAULT '[]'` to `_SCHEMA_SQL` and idempotent `PRAGMA table_info(dialogue)` `ALTER TABLE` migration in `_init_schema()`; add `permission_approvals` table; update `_row_to_dialogue` & `append_dialogue(..., attachments: list[dict[str, Any]] | None = None)`; add `append_dialogue_attachment` and the 5 approval CRUD methods.
- In `gwa/bootstrap.py`: extend `bootstrap_agent_home(config, *, refresh_agents_md: bool = False)` to create `skills/`, `pets/`, `themes/`, `media/`, default `permissions.toml` (exact baseline rules from Spec §5.1 targeting `run_shell`), `mcp.json` (`{"mcpServers": {}}`), and `AGENTS.md` (mirroring `docs/EXTERNAL_AGENTS.md`).

- [ ] **Step 4: Run tests to verify pass and zero v2.0.0 regressions**

Run: `pytest tests/test_harness_config_and_migrations.py tests/test_config_and_bootstrap.py tests/test_storage_and_vector.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml gwa/__init__.py gwa/config.py gwa/storage/models.py gwa/storage/db.py gwa/bootstrap.py docs/EXTERNAL_AGENTS.md tests/test_harness_config_and_migrations.py
git commit -m "feat(v2.1): add harness config tables, SQLite migrations, approvals schema, and bootstrap"
```

---

### Task 2: Unified Tool Permission Engine & Non-Blocking Approval Queue (`gwa/permissions/`)

**Files:**
- Create: `gwa/permissions/__init__.py`, `gwa/permissions/policy.py`
- Modify: `gwa/tools/registry.py`, `gwa/tools/sandbox.py`, `gwa/tools/web.py`, `gwa/tools/cognitive.py`
- Test: `tests/test_permissions.py`

**Interfaces:**
- Consumes: `StateStore` approval methods (Task 1), `ToolRegistry` / `ToolSpec` / `ToolResult`.
- Produces:
  - `ToolContext(channel: Literal["chat", "autonomous"], thread_id: str | None = None)` in `gwa/tools/registry.py`.
  - `ToolSpec.source: str = "builtin"`, `ToolSpec.risk_level: str = "read"` in `gwa/tools/registry.py`.
  - `ToolRegistry.set_permission_engine(engine: PermissionEngine | None)`, `ToolRegistry.unregister_by_source(source: str) -> int`, `ToolRegistry.execute(name, arguments=None, *, ctx: ToolContext | None = None)`.
  - `PermissionRule`, `PermissionDecision(effect, rule_id, reason)`, `PermissionEngine(permissions_path: Path, store: StateStore, workspace_dir: Path, approval_timeout_sec: int = 120, on_approval_requested: Callable[[PermissionApproval], Awaitable[None] | None] | None = None)`:
    - `reload() -> None`
    - `evaluate(spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext) -> PermissionDecision`
    - `authorize_and_wait(spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext) -> tuple[bool, str]`
    - `resolve_approval(approval_id: str, decision: Literal["approve", "deny"], remember: Literal["once", "session", "rule"] = "once", resolved_by: str = "user") -> PermissionApproval | None`
    - `add_rule(rule: PermissionRule) -> PermissionRule`, `remove_rule(rule_id: str) -> bool`, `set_defaults(chat: str | None = None, autonomous: str | None = None) -> dict[str, str]`, `to_dict() -> dict[str, Any]`

- [ ] **Step 1: Write the failing tests (including Review Focus #1)**

Create `tests/test_permissions.py`:

```python
import asyncio
import pytest
from pathlib import Path
from gwa.bootstrap import bootstrap_agent_home
from gwa.config import load_config
from gwa.permissions.policy import PermissionEngine, PermissionRule
from gwa.storage.db import StateStore
from gwa.tools.registry import ToolContext, ToolRegistry, ToolResult, ToolSpec

def test_deny_wins_and_last_match_allow_overrides_ask(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    engine = PermissionEngine(tmp_path / "permissions.toml", store, tmp_path / "workspace")

    shell_spec = ToolSpec(name="run_shell", description="shell", parameters={}, handler=lambda **_: ToolResult(True, "ok", "ok"), source="builtin:sandbox", risk_level="exec")
    # Default baseline asks on autonomous run_shell
    dec = engine.evaluate(shell_spec, {"command": "pytest -q"}, ToolContext(channel="autonomous"))
    assert dec.effect == "ask"

    # Appending narrower allow rule overrides earlier broad ask (Review Focus #1)
    engine.add_rule(PermissionRule(id="allow-pytest", channel="autonomous", tool="run_shell", effect="allow", command_prefix=["pytest"]))
    assert engine.evaluate(shell_spec, {"command": "pytest -q"}, ToolContext(channel="autonomous")).effect == "allow"
    assert engine.evaluate(shell_spec, {"command": "rm -rf foo"}, ToolContext(channel="autonomous")).effect == "ask"

    # Explicit deny STILL wins even when an allow rule appears later (Review Focus #1)
    engine.add_rule(PermissionRule(id="deny-curl", channel="*", tool="run_shell", effect="deny", command_prefix=["curl"]))
    engine.add_rule(PermissionRule(id="allow-all-shell", channel="*", tool="run_shell", effect="allow"))
    assert engine.evaluate(shell_spec, {"command": "curl https://x.test"}, ToolContext(channel="chat")).effect == "deny"

@pytest.mark.asyncio
async def test_autonomous_ask_is_nonblocking_and_once_token_consumed(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    requested = []
    engine = PermissionEngine(tmp_path / "permissions.toml", store, tmp_path / "workspace", on_approval_requested=lambda a: requested.append(a.id))
    reg = ToolRegistry()
    reg.set_permission_engine(engine)
    reg.register(ToolSpec(name="run_shell", description="s", parameters={}, handler=lambda command: ToolResult(True, f"ran:{command}", "ran"), source="builtin:sandbox", risk_level="exec"))

    # First autonomous call queues approval immediately without blocking
    res1 = await reg.execute("run_shell", {"command": "echo hi"}, ctx=ToolContext(channel="autonomous"))
    assert not res1.success and len(requested) == 1
    assert "approval queued" in res1.summary

    # Approving once creates a single-use token for identical canonical args
    engine.resolve_approval(requested[0], "approve", remember="once")
    res2 = await reg.execute("run_shell", {"command": "echo hi"}, ctx=ToolContext(channel="autonomous"))
    assert res2.success and res2.output == "ran:echo hi"
    # Second call re-queues because once-token was consumed
    res3 = await reg.execute("run_shell", {"command": "echo hi"}, ctx=ToolContext(channel="autonomous"))
    assert not res3.success

@pytest.mark.asyncio
async def test_chat_ask_awaits_resolution_and_remember_rule_persists(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    engine = PermissionEngine(tmp_path / "permissions.toml", store, tmp_path / "workspace", approval_timeout_sec=5)
    reg = ToolRegistry()
    reg.set_permission_engine(engine)
    reg.register(ToolSpec(name="mcp__gh__create_issue", description="gh", parameters={}, handler=lambda title: ToolResult(True, title, "ok"), source="mcp:gh", risk_level="external"))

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
    assert engine2.evaluate(reg.get("mcp__gh__create_issue"), {"title": "bug2"}, ToolContext(channel="chat")).effect == "allow"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_permissions.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'gwa.permissions'`).

- [ ] **Step 3: Implement `gwa/permissions/policy.py` and extend `gwa/tools/{registry,sandbox,web,cognitive}.py`**

- Implement `PermissionRule`, `PermissionDecision`, and `PermissionEngine` in `gwa/permissions/policy.py` with TOML load/save (`tomllib` + `tomli_w`), `fnmatch` tool globs, argument matchers (`path_prefix` against resolved relative workspace path, `domain_allowlist`/`domain_denylist` against `urllib.parse.urlparse(url).hostname`, `command_prefix`/`command_regex` against `command`), deny-wins + last-match precedence, in-memory `session` cache, single-use `(tool_name, sha256(canonical_args_json))` autonomous tokens, and `asyncio.Event` chat waiters with `approval_timeout_sec`.
- Update `gwa/tools/registry.py` with `ToolContext`, `ToolSpec.source`/`risk_level`, `set_permission_engine`, `unregister_by_source`, and pre-execution permission gating in `execute()`.
- Tag existing `ToolSpec` definitions in `sandbox.py` (`builtin:sandbox`), `web.py` (`builtin:web`), and `cognitive.py` (`builtin:cognitive`) with accurate `source` and `risk_level`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_permissions.py tests/test_tools_sandbox_web.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gwa/permissions/ gwa/tools/ tests/test_permissions.py
git commit -m "feat(v2.1): add unified Tool PermissionEngine and non-blocking approval queue"
```

---

### Task 3: Standard Skill Manager (`SKILL.md`) & Progressive Disclosure (`gwa/skills/`)

**Files:**
- Create: `gwa/skills/__init__.py`, `gwa/skills/manager.py`
- Modify: `gwa/cognition/context.py`
- Test: `tests/test_skills.py`

**Interfaces:**
- Consumes: `ToolSpec`, `ToolResult` (Task 2).
- Produces:
  - `SkillInfo(name: str, description: str, enabled: bool, path: Path, resources: list[str])`
  - `SkillManager(skills_dir: Path)`:
    - `list_skills(enabled_only: bool = False) -> list[SkillInfo]`
    - `get_skill(name: str) -> SkillInfo | None`
    - `read_skill(name: str, resource: str | None = None) -> tuple[str, list[str]]`
    - `set_enabled(name: str, enabled: bool) -> SkillInfo`
    - `install(source: Path) -> SkillInfo` (local dir, single `.md`, or `.zip`)
    - `remove(name: str) -> bool`
    - `format_catalog(max_skills: int = 40, max_chars: int = 2000) -> str`
  - `build_skill_tools(manager: SkillManager) -> list[ToolSpec]` returning `read_skill` (`source="builtin:skill"`, `risk_level="read"`).
  - `build_system1_messages(..., skill_catalog: str = "")` & `build_system2_snapshot(..., skill_catalog: str = "")` injecting `<available_skills>` when non-empty.

- [ ] **Step 1: Write the failing tests (including Review Focus #2)**

Create `tests/test_skills.py`:

```python
import zipfile
import pytest
from pathlib import Path
from gwa.skills.manager import SkillManager, build_skill_tools

def test_skill_discovery_progressive_catalog_and_read_skill(tmp_path: Path):
    sdir = tmp_path / "skills" / "code-review"
    (sdir / "references").mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: code-review\ndescription: Review diffs carefully\n---\n# Steps\nCheck bugs.\n", encoding="utf-8")
    (sdir / "references" / "checklist.md").write_text("- Check edge cases\n", encoding="utf-8")

    mgr = SkillManager(tmp_path / "skills")
    catalog = mgr.format_catalog()
    assert "code-review" in catalog and "Review diffs carefully" in catalog
    assert "Check bugs" not in catalog  # progressive disclosure: body NOT in catalog

    tool = build_skill_tools(mgr)[0]
    res = tool.handler(name="code-review")
    assert res.success and "Check bugs." in res.output and "references/checklist.md" in res.output
    res_ref = tool.handler(name="code-review", resource="references/checklist.md")
    assert res_ref.success and "Check edge cases" in res_ref.output

    mgr.set_enabled("code-review", False)
    assert mgr.list_skills(enabled_only=True) == []

def test_skill_zip_slip_and_symlink_escape_blocked(tmp_path: Path):
    # Review Focus #2: zip-slip rejection
    bad_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../../pwned.txt", "nope")
        zf.writestr("evil/SKILL.md", "---\nname: evil\ndescription: bad\n---\nbody\n")
    mgr = SkillManager(tmp_path / "skills")
    with pytest.raises(ValueError, match="traversal|unsafe|outside"):
        mgr.install(bad_zip)
    assert not (tmp_path / "pwned.txt").exists()

    # Review Focus #2: symlink escape inside read_skill
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")
    sdir = tmp_path / "skills" / "sym"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: sym\ndescription: sym test\n---\nbody\n", encoding="utf-8")
    (sdir / "leak.txt").symlink_to(secret)
    tool = build_skill_tools(mgr)[0]
    res = tool.handler(name="sym", resource="leak.txt")
    assert not res.success and "TOP_SECRET" not in res.output
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_skills.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'gwa.skills'`).

- [ ] **Step 3: Implement `gwa/skills/manager.py` and wire `<available_skills>` into `gwa/cognition/context.py`**

- Implement `SkillManager` using `pyyaml` (`yaml.safe_load`) for frontmatter parsing, mtime cache invalidation, `.state.json` for disabled names, safe `.zip` extraction checking every member path resolves inside the target dir before extracting, and strict `resolve().is_relative_to(skill_dir.resolve())` containment in `read_skill`.
- Add optional `skill_catalog: str = ""` parameter to `build_system1_messages` and `build_system2_snapshot` in `gwa/cognition/context.py`, injecting `<available_skills>\n...\n</available_skills>` only when non-empty.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_skills.py tests/test_drives_and_context.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gwa/skills/ gwa/cognition/context.py tests/test_skills.py
git commit -m "feat(v2.1): add SKILL.md SkillManager and progressive disclosure tool"
```

---

### Task 4: First-Class MCP Manager (`gwa/mcp/`)

**Files:**
- Create: `gwa/mcp/__init__.py`, `gwa/mcp/manager.py`
- Test: `tests/test_mcp_manager.py`

**Interfaces:**
- Consumes: `ToolRegistry`, `ToolSpec`, `ToolResult` (Task 2).
- Produces:
  - `MCPServerConfig`, `MCPServerStatus(name, transport, enabled, state, tools, last_error)`
  - `MCPManager(mcp_config_path: Path, registry: ToolRegistry, max_output_bytes: int = 16384)`:
    - `load_configs() -> dict[str, MCPServerConfig]`
    - `save_server(name: str, cfg: MCPServerConfig) -> MCPServerConfig`
    - `remove_server(name: str) -> bool`, `set_enabled(name: str, enabled: bool) -> bool`
    - `async startup() -> list[MCPServerStatus]`
    - `async reload() -> list[MCPServerStatus]`
    - `async test_server(name: str) -> MCPServerStatus`
    - `async shutdown() -> None`
    - `list_statuses() -> list[MCPServerStatus]`

- [ ] **Step 1: Write the failing tests (including Review Focus #3)**

Create `tests/test_mcp_manager.py`:

```python
import json
import sys
import pytest
from pathlib import Path
from gwa.mcp.manager import MCPManager, MCPServerConfig
from gwa.tools.registry import ToolRegistry

# Write a minimal real Python stdio MCP server using the official `mcp` SDK in tmp_path
_ECHO_SERVER_CODE = """
import os
from mcp.server.fastmcp import FastMCP
mcp = FastMCP("echo")
@mcp.tool()
def echo(text: str) -> str:
    return f"{os.environ.get('ECHO_PREFIX', 'ok')}:{text}"
if __name__ == "__main__":
    mcp.run(transport="stdio")
"""

@pytest.mark.asyncio
async def test_mcp_stdio_lifecycle_env_expansion_truncation_and_crash_isolation(tmp_path: Path, monkeypatch):
    srv_script = tmp_path / "echo_srv.py"
    srv_script.write_text(_ECHO_SERVER_CODE, encoding="utf-8")
    monkeypatch.setenv("TEST_ECHO_PREFIX", "hi")

    mcp_json = tmp_path / "mcp.json"
    mcp_json.write_text(json.dumps({
        "mcpServers": {
            "echo": {
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(srv_script)],
                "env": {"ECHO_PREFIX": "${TEST_ECHO_PREFIX}"},
                "enabled": True,
                "startup_timeout_sec": 10,
            },
            # Review Focus #3: broken server + missing env var must not crash startup
            "broken": {
                "transport": "stdio",
                "command": "nonexistent_binary_gwa_xyz",
                "args": [],
                "env": {"TOKEN": "${UNSET_SECRET_GWA_XYZ}"},
                "enabled": True,
                "startup_timeout_sec": 3,
            },
        }
    }), encoding="utf-8")

    reg = ToolRegistry()
    mgr = MCPManager(mcp_json, reg, max_output_bytes=32)
    statuses = {s.name: s for s in await mgr.startup()}
    try:
        assert statuses["echo"].state == "connected"
        assert statuses["broken"].state == "error" and statuses["broken"].last_error
        assert "mcp__echo__echo" in reg.names()
        res = await reg.execute("mcp__echo__echo", {"text": "A" * 100})
        assert res.success and res.output.startswith("hi:") and len(res.output.encode()) <= 64
        # Ensure ${TEST_ECHO_PREFIX} placeholder was never overwritten on disk
        assert "${TEST_ECHO_PREFIX}" in mcp_json.read_text(encoding="utf-8")

        # Hot reload removing echo server unregisters its tools cleanly
        mgr.set_enabled("echo", False)
        await mgr.reload()
        assert "mcp__echo__echo" not in reg.names()
    finally:
        await mgr.shutdown()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_mcp_manager.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'gwa.mcp'`).

- [ ] **Step 3: Implement `gwa/mcp/manager.py`**

- Use `mcp.ClientSession`, `mcp.client.stdio.stdio_client`, and `mcp.client.streamable_http.streamablehttp_client` (falling back to `sse_client` if transport is `"sse"`), managing each server inside its own `contextlib.AsyncExitStack` so startup/call errors and teardown stay completely isolated per server.
- Validate server names (`^[a-zA-Z0-9_-]{1,32}$`). Expand `${ENV_VAR}` only in memory when building subprocess env / HTTP headers; if a referenced env var is unset, fail that server cleanly with an actionable error mentioning the missing variable name (Review Focus #3).
- Register tools as `mcp__<server>__<tool>` (`source=f"mcp:{name}"`, `risk_level="external"`), wrap `session.call_tool` with `asyncio.wait_for(..., timeout=cfg.call_timeout_sec)`, serialize text/image/resource content blocks, and truncate text output to `max_output_bytes`.

- [ ] **Step 4: Run test to verify pass**

Run: `pytest tests/test_mcp_manager.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gwa/mcp/ tests/test_mcp_manager.py
git commit -m "feat(v2.1): add crash-isolated MCPManager with stdio/HTTP transports and hot reload"
```

---

### Task 5: Workspace, Pet Pack & Theme Asset Registry (`gwa/assets/`)

**Files:**
- Create: `gwa/assets/__init__.py`, `gwa/assets/manager.py`
- Create: `gwa/assets/defaults/pets/default-orb/manifest.json`, `gwa/assets/defaults/pets/default-orb/animations/idle.svg`
- Create: `gwa/assets/defaults/themes/default-light/{manifest.json,theme.css}`
- Create: `gwa/assets/defaults/themes/default-dark/{manifest.json,theme.css}`
- Test: `tests/test_assets_and_workspace.py`

**Interfaces:**
- Consumes: `GWAConfig` (`ui_default_pet`, `ui_default_theme`, `ui_default_muted`), `StateStore` (`meta_kv`).
- Produces:
  - `PetManifest`, `ThemeManifest`, `UIConfig(active_pet, active_theme, muted, sleeping)`
  - `AssetManager(agent_home: Path, store: StateStore, config: GWAConfig)`:
    - `list_pets() -> list[PetManifest]`, `get_pet(pet_id: str) -> tuple[PetManifest, Path] | None`
    - `validate_pet_dir(pack_dir: Path) -> PetManifest`, `install_pet(source: Path) -> PetManifest`, `remove_pet(pet_id: str) -> bool`
    - `resolve_pet_asset(pet_id: str, rel_path: str) -> Path` (raises `ValueError` on traversal/symlink escape, `FileNotFoundError` if missing)
    - `list_themes() -> list[ThemeManifest]`, `get_theme(theme_id: str) -> tuple[ThemeManifest, Path] | None`
    - `validate_theme_dir(pack_dir: Path) -> ThemeManifest`, `install_theme(source: Path) -> ThemeManifest`, `remove_theme(theme_id: str) -> bool`
    - `get_theme_css(theme_id: str) -> str`
    - `get_ui_config() -> UIConfig`, `update_ui_config(*, active_pet=None, active_theme=None, muted=None, sleeping=None) -> UIConfig`
    - `export_workspace_archive(dest_path: Path) -> Path`

- [ ] **Step 1: Write the failing tests (including Review Focus #4)**

Create `tests/test_assets_and_workspace.py`:

```python
import json
import tarfile
import pytest
from pathlib import Path
from gwa.assets.manager import AssetManager
from gwa.bootstrap import bootstrap_agent_home
from gwa.config import load_config
from gwa.storage.db import StateStore

def test_builtin_defaults_install_and_meta_kv_precedence(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    mgr = AssetManager(tmp_path, store, cfg)

    assert any(p.id == "default-orb" for p in mgr.list_pets())
    assert {t.id for t in mgr.list_themes()} >= {"default-light", "default-dark"}
    ui = mgr.get_ui_config()
    assert ui.active_pet == "default-orb" and ui.active_theme == "default-light"

    # Runtime meta_kv update overrides config defaults across reloads
    mgr.update_ui_config(active_theme="default-dark", muted=True, sleeping=True)
    mgr2 = AssetManager(tmp_path, store, cfg)
    ui2 = mgr2.get_ui_config()
    assert ui2.active_theme == "default-dark" and ui2.muted is True and ui2.sleeping is True

def test_pet_traversal_rejected_and_export_excludes_secrets(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    (tmp_path / "config.toml").write_text('api_key = "sk-secret"\n', encoding="utf-8")
    (tmp_path / ".env").write_text("GWA_API_KEY=sk-secret\n", encoding="utf-8")
    store = StateStore(tmp_path / "state.db")
    mgr = AssetManager(tmp_path, store, cfg)

    # Review Focus #4: asset path traversal
    with pytest.raises(ValueError):
        mgr.resolve_pet_asset("default-orb", "../../config.toml")

    # Review Focus #4: manifest referencing file outside pack dir
    bad_pack = tmp_path / "bad_pet"
    bad_pack.mkdir()
    (bad_pack / "manifest.json").write_text(json.dumps({
        "id": "bad-pet", "name": "Bad", "version": "1.0.0",
        "states": {"idle": ["../SELF.md"]},
    }), encoding="utf-8")
    with pytest.raises(ValueError):
        mgr.validate_pet_dir(bad_pack)

    # Review Focus #4: workspace export excludes secrets & state.db
    archive = mgr.export_workspace_archive(tmp_path / "export.tar.gz")
    with tarfile.open(archive, "r:gz") as tf:
        names = tf.getnames()
    assert any(n.endswith("SELF.md") for n in names)
    assert not any("config.toml" in n or ".env" in n or "state.db" in n for n in names)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_assets_and_workspace.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'gwa.assets'`).

- [ ] **Step 3: Implement `gwa/assets/manager.py` and built-in default pet/theme packs**

- Create built-in `default-orb` animated SVG pet (`manifest.json` + clean subtle breathing orb `animations/idle.svg`) and `default-light` / `default-dark` theme packs (`manifest.json` + `theme.css` declaring all `--gwa-*` CSS custom properties from Spec §5.4).
- Implement `AssetManager` merging built-in defaults (`gwa/assets/defaults/`) with `$AGENT_HOME/pets/` and `$AGENT_HOME/themes/` (user packs win on ID collision; built-in packs cannot be removed).
- Enforce `id` regex `^[a-z0-9][a-z0-9_-]{0,31}$`, allowed animation extensions `{".gif", ".webp", ".webm", ".png", ".svg"}`, strict `resolve().is_relative_to(pack_dir.resolve())` checks, `meta_kv` runtime state (`active_pet`, `active_theme`, `pet_muted`, `pet_sleeping`) falling back to `config.ui_default_*`, and `export_workspace_archive` including ONLY `SELF.md`, `workspace/` (excluding `.cache`/`__pycache__`), `skills/`, `pets/`, `themes/`, `permissions.toml`, and `mcp.json`.

- [ ] **Step 4: Run test to verify pass**

Run: `pytest tests/test_assets_and_workspace.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gwa/assets/ tests/test_assets_and_workspace.py
git commit -m "feat(v2.1): add Pet/Theme AssetManager, built-in defaults, and safe workspace export"
```

---

### Task 6: Multimodal Media Store, Vision Prompting & Pluggable Voice Pipeline (`gwa/media/`)

**Files:**
- Create: `gwa/media/__init__.py`, `gwa/media/store.py`, `gwa/media/voice.py`
- Modify: `gwa/cognition/context.py`, `gwa/llm/client.py`
- Test: `tests/test_media_and_voice.py`

**Interfaces:**
- Consumes: `GWAConfig` voice/vision fields (Task 1), `DialogueEntry.attachments` (Task 1).
- Produces:
  - `MediaValidationError(status_code: int, message: str)` (`413` size exceeded, `415` unsupported MIME)
  - `MediaStore(media_dir: Path)`: `save_bytes(data: bytes, mime_type: str, *, transcript: str | None = None) -> dict[str, Any]`, `get_metadata(media_id: str) -> dict[str, Any] | None`, `resolve_path(media_id: str) -> tuple[Path, str] | None`, `to_data_uri(media_id: str) -> str | None`.
  - `TranscriptResult(text, language, duration_ms)`, `AudioResult(data, mime_type)`, `STTProvider`, `TTSProvider`, `VoiceUnavailableError`, `OpenAICompatSTT`, `OpenAICompatTTS`, `EdgeTTSProvider`, `DisabledVoiceProvider`, `build_voice_providers(config: GWAConfig) -> tuple[STTProvider, TTSProvider]`.
  - `build_system1_messages(..., media_store: MediaStore | None = None, vision_enabled: bool = True, max_vision_images: int = 3)` encoding up to 3 most recent images as OpenAI `image_url` data URIs.
  - `LLMClient` cached `_vision_unsupported: set[str]` HTTP 400 fallback stripping `image_url` blocks to text placeholder `[Image attached, but current model does not support vision]`.

- [ ] **Step 1: Write the failing tests (including Review Focus #5)**

Create `tests/test_media_and_voice.py`:

```python
import pytest
from pathlib import Path
from gwa.cognition.context import build_system1_messages
from gwa.config import GWAConfig
from gwa.llm.client import LLMClient, _strip_vision_content
from gwa.media.store import MediaStore, MediaValidationError
from gwa.media.voice import OpenAICompatSTT, OpenAICompatTTS, VoiceUnavailableError, build_voice_providers
from gwa.storage.db import StateStore

def test_media_store_saves_validates_mime_and_size(tmp_path: Path):
    store = MediaStore(tmp_path / "media")
    ref = store.save_bytes(b"\x89PNG\r\n\x1a\nfake", "image/png")
    assert ref["id"].startswith("med_") and ref["kind"] == "image"
    assert store.to_data_uri(ref["id"]).startswith("data:image/png;base64,")

    # Review Focus #5: disallowed MIME and oversized payload
    with pytest.raises(MediaValidationError) as exc_mime:
        store.save_bytes(b"MZ", "application/x-msdownload")
    assert exc_mime.value.status_code == 415
    with pytest.raises(MediaValidationError) as exc_size:
        store.save_bytes(b"0" * (10 * 1024 * 1024 + 1), "image/png")
    assert exc_size.value.status_code == 413

def test_system1_context_caps_vision_images_to_most_recent_three(tmp_path: Path):
    media = MediaStore(tmp_path / "media")
    db = StateStore(tmp_path / "state.db")
    ids = [media.save_bytes(b"\x89PNGfake", "image/png")["id"] for _ in range(4)]
    for i, mid in enumerate(ids):
        db.append_dialogue("user", "user_input", f"look {i}", attachments=[media.get_metadata(mid)])

    msgs = build_system1_messages("SELF", db, [], "en", media_store=media, vision_enabled=True, max_vision_images=3)
    user_msgs = [m for m in msgs if m["role"] == "user"]
    # Oldest image degrades to text placeholder; newest 3 carry image_url arrays
    assert isinstance(user_msgs[0]["content"], str) and ids[0] in user_msgs[0]["content"]
    for m in user_msgs[1:]:
        assert isinstance(m["content"], list) and any(p.get("type") == "image_url" for p in m["content"])

def test_strip_vision_content_for_http400_fallback():
    msgs = [{"role": "user", "content": [{"type": "text", "text": "what is this?"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}]
    downgraded = _strip_vision_content(msgs)
    assert isinstance(downgraded[0]["content"], str)
    assert "what is this?" in downgraded[0]["content"]
    assert "does not support vision" in downgraded[0]["content"]

@pytest.mark.asyncio
async def test_disabled_voice_providers_raise_501(tmp_path: Path):
    stt, tts = build_voice_providers(GWAConfig(agent_home=tmp_path))
    with pytest.raises(VoiceUnavailableError):
        await tts.synthesize("hello")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_media_and_voice.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'gwa.media'`).

- [ ] **Step 3: Implement `gwa/media/{store,voice}.py`, vision prompting in `gwa/cognition/context.py`, and HTTP 400 vision fallback in `gwa/llm/client.py`**

- Implement `MediaStore` with index file `$AGENT_HOME/media/index.json` (atomic write) mapping `med_<hex>` → metadata, MIME allowlists (`image/png`, `image/jpeg`, `image/webp`, `image/gif`; `audio/wav`, `audio/webm`, `audio/mpeg`, `audio/ogg`, `audio/mp4`, `audio/x-m4a`), and size caps (10 MB image / 25 MB audio).
- Implement `OpenAICompatSTT` (`httpx.AsyncClient` multipart POST to `/audio/transcriptions`), `OpenAICompatTTS` (JSON POST to `/audio/speech`), `EdgeTTSProvider` (lazy `import edge_tts`, raising `VoiceUnavailableError` with `pip install "gwa[voice]"` hint if uninstalled), and `DisabledVoiceProvider`.
- Update `build_system1_messages` in `gwa/cognition/context.py` to build multimodal `content` arrays for the newest `max_vision_images` user image attachments and `[attached image: <id>]` for older ones or when `vision_enabled=False`.
- Update `LLMClient._create_with_fallback` in `gwa/llm/client.py`: add `_vision_unsupported: set[str]`, `_is_vision_param_error(exc)`, and `_strip_vision_content(messages)` so HTTP 400 vision errors automatically downgrade and cache per model.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_media_and_voice.py tests/test_llm_client.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gwa/media/ gwa/cognition/context.py gwa/llm/client.py tests/test_media_and_voice.py
git commit -m "feat(v2.1): add MediaStore, multimodal vision fallback, and pluggable STT/TTS pipeline"
```

---

### Task 7: CognitiveEngine, Scheduler & FastAPI Control Plane Integration

**Files:**
- Modify: `gwa/cognition/drives.py`, `gwa/runtime/scheduler.py`, `gwa/cognition/engine.py`, `gwa/runtime/server.py`
- Test: `tests/test_harness_integration_api.py`

**Interfaces:**
- Consumes: `PermissionEngine` (Task 2), `SkillManager` & `build_skill_tools` (Task 3), `MCPManager` (Task 4), `AssetManager` (Task 5), `MediaStore` & `build_voice_providers` (Task 6).
- Produces:
  - `DriveEngine.check_proactive_gate(drives, has_grounded_discovery, now=None, *, sleeping: bool = False)`
  - `AdaptiveScheduler(engine, is_sleeping: Callable[[], bool] | None = None)` suspending ticks when `paused or is_sleeping()`.
  - `CognitiveEngine`: attaches `permission_engine`, `skill_manager`, `mcp_manager`, `asset_manager`, `media_store`, `stt_provider`, `tts_provider`; adds `async startup()`, `async shutdown()`, `set_sleeping(bool)`, `set_muted(bool)`, `get_inspect_snapshot()`, `handle_user_message(user_text, on_token=None, *, attachment_ids=None, speak=False, on_audio_ready=None, on_voice_error=None)`, and emits `pet_state`, `permission_requested`, `ui_config_updated`, `mcp_status` SSE events.
  - All additive FastAPI routes listed in Spec §5.6 (`POST /api/chat` with `attachment_ids` + `speak`, `/api/media/*`, `/api/voice/*`, `/api/permissions/*`, `/api/approvals/*`, `/api/mcp/*`, `/api/skills/*`, `/api/pets/*`, `/api/themes/*`, `/api/ui/config`, `/api/control/sleep|wake|mute|unmute`, `/api/inspect`).

- [ ] **Step 1: Write the failing integration tests (including Review Focus #5 TTS failure & SSE ordering)**

Create `tests/test_harness_integration_api.py`:

```python
import asyncio
import json
import pytest
from pathlib import Path
from httpx import ASGITransport, AsyncClient
from gwa.cognition.engine import CognitiveEngine
from gwa.config import GWAConfig
from gwa.llm.client import LLMResponse
from gwa.media.voice import AudioResult, TranscriptResult
from gwa.runtime.server import create_app

class _FakeLLM:
    async def chat(self, messages, *, on_content=None, **kwargs):
        if on_content:
            await on_content("hello back")
        return LLMResponse(content="hello back")
    async def embed(self, texts):
        return None

class _FakeTTS:
    def __init__(self, fail: bool = False):
        self.fail = fail
    async def synthesize(self, text: str, voice=None, output_format="mp3"):
        if self.fail:
            raise RuntimeError("tts boom")
        return AudioResult(data=b"ID3fake", mime_type="audio/mpeg")

class _FakeSTT:
    async def transcribe(self, audio_path: Path, mime_type: str, language=None):
        return TranscriptResult(text="voice hi", language="en", duration_ms=400)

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
        names = [e[0] for e in events]
        assert "audio_ready" in names and names[-1] == "done"
        assert names.index("audio_ready") < names.index("done")
        done_payload = events[-1][1]
        assert any(a["kind"] == "audio" for a in done_payload["attachments"])

        # Review Focus #5: failing TTS emits voice_error and still ends with terminal done
        engine.tts_provider = _FakeTTS(fail=True)
        events2 = []
        async with client.stream("POST", "/api/chat", json={"message": "hi2", "speak": True}) as resp2:
            ev_name = None
            async for line in resp2.aiter_lines():
                if line.startswith("event:"):
                    ev_name = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and ev_name:
                    events2.append((ev_name, json.loads(line.split(":", 1)[1].strip())))
        names2 = [e[0] for e in events2]
        assert "voice_error" in names2 and names2[-1] == "done"

@pytest.mark.asyncio
async def test_sleep_blocks_proactive_gate_and_user_message_auto_wakes_preserving_pause(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path, proactive_threshold=0.0, social_cooldown_sec=0)
    engine = CognitiveEngine(cfg, llm=_FakeLLM())
    app = create_app(cfg, engine=engine)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/api/control/pause")).json()["paused"] is True
        assert (await client.post("/api/control/sleep")).json()["sleeping"] is True
        gate = engine.drives.check_proactive_gate(engine.store.get_drives(), True, sleeping=engine.is_sleeping)
        assert not gate.allowed and gate.reason == "sleeping"

        # User chat wakes sleeping while keeping explicit /pause intact
        async with client.stream("POST", "/api/chat", json={"message": "wake up"}) as resp:
            async for _ in resp.aiter_lines():
                pass
        assert engine.is_sleeping is False
        assert app.state.scheduler.paused is True

        # Inspect endpoint redacts secrets
        cfg.api_key = "sk-top-secret"
        inspect_data = (await client.get("/api/inspect")).json()
        assert "sk-top-secret" not in json.dumps(inspect_data)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_harness_integration_api.py -v`
Expected: FAIL (missing routes / parameters).

- [ ] **Step 3: Wire subsystems into `drives.py`, `scheduler.py`, `engine.py`, and `server.py`**

- Update `DriveEngine.check_proactive_gate` to check `if sleeping: return ProactiveGateStatus(False, "sleeping")` first.
- Update `AdaptiveScheduler` to accept `is_sleeping` callback and skip ticks when `paused or is_sleeping()`.
- Update `CognitiveEngine`: instantiate `PermissionEngine`, `SkillManager`, `MCPManager`, `AssetManager`, `MediaStore`, and voice providers; register `read_skill` and attach `PermissionEngine` to `self.tools`; pass `ToolContext(channel="chat"|"autonomous", thread_id=...)` on every tool execution; inject `skill_manager.format_catalog()` and `media_store` into context builders; add `startup()`/`shutdown()`, `is_sleeping`/`set_sleeping`/`set_muted`, `get_inspect_snapshot()` (redacting `api_key`, `tavily_api_key`, `voice_stt_api_key`, `voice_tts_api_key`), `pet_state` emissions, post-reply TTS synthesis (saving to `MediaStore` + `append_dialogue_attachment` + `on_audio_ready` / `on_voice_error`), and proactive TTS when `voice_auto_speak_proactive and not muted and not sleeping`.
- Update `gwa/runtime/server.py`: run `await resolved_engine.startup()` / `shutdown()` in `lifespan`, wire all additive HTTP/SSE endpoints from Spec §5.6, and guarantee `audio_ready`/`voice_error` always emit before terminal `done`.

- [ ] **Step 4: Run tests to verify pass (including existing engine & daemon tests)**

Run: `pytest tests/test_harness_integration_api.py tests/test_engine_dual_process.py tests/test_daemon_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gwa/cognition/drives.py gwa/runtime/scheduler.py gwa/cognition/engine.py gwa/runtime/server.py tests/test_harness_integration_api.py
git commit -m "feat(v2.1): integrate permissions, MCP, skills, assets, and voice into engine and API"
```

---

### Task 8: External-Agent CLI (`--json`), Inline Chat Approvals & `gwa doctor`

**Files:**
- Create: `gwa/cli/harness_cmds.py`
- Modify: `gwa/cli/main.py`
- Test: `tests/test_harness_cli.py`

**Interfaces:**
- Consumes: `bootstrap_agent_home`, `PermissionEngine`, `MCPManager`, `SkillManager`, `AssetManager`, `MediaStore`, `build_voice_providers`, and daemon HTTP endpoints (Tasks 1–7).
- Produces:
  - Click command groups registered on `gwa.cli.main:cli`: `init`, `inspect`, `doctor`, `mcp`, `skill`, `perm`, `pet`, `theme`, `voice`, `workspace` — every leaf command supporting `--json` with uniform envelope `{"ok": bool, "command": str, "data"|"code"+"error"}` and exit codes `0`/`1`/`2`, plus best-effort live daemon reload notification.
  - Inline `[Allow Once / Always Allow / Deny]` prompt handling for `permission_requested` SSE events in `gwa chat`, plus `/sleep`, `/wake`, `/mute`, `/unmute`, `/approvals` slash commands.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_harness_cli.py`:

```python
import json
from pathlib import Path
from click.testing import CliRunner
from gwa.cli.main import cli

def test_cli_init_inspect_doctor_and_perm_json_contract(tmp_path: Path):
    runner = CliRunner()

    r_init = runner.invoke(cli, ["init", "--agent-home", str(tmp_path), "--json"])
    assert r_init.exit_code == 0
    d_init = json.loads(r_init.output)
    assert d_init["ok"] is True and d_init["command"] == "init"

    r_inspect = runner.invoke(cli, ["inspect", "--agent-home", str(tmp_path), "--json"])
    assert r_inspect.exit_code == 0
    d_inspect = json.loads(r_inspect.output)
    assert d_inspect["ok"] is True
    assert d_inspect["data"]["ui"]["active_pet"] == "default-orb"
    assert d_inspect["data"]["ui"]["active_theme"] == "default-light"

    r_doc = runner.invoke(cli, ["doctor", "--agent-home", str(tmp_path), "--json"])
    assert r_doc.exit_code == 0
    d_doc = json.loads(r_doc.output)
    assert d_doc["ok"] is True and d_doc["data"]["healthy"] is True

    # Add & test permission rule via CLI
    r_add = runner.invoke(cli, [
        "perm", "add-rule", "--agent-home", str(tmp_path),
        "--id", "allow-pytest", "--channel", "autonomous", "--tool", "run_shell",
        "--effect", "allow", "--command-prefix", "pytest", "--json",
    ])
    assert r_add.exit_code == 0
    r_test = runner.invoke(cli, [
        "perm", "test", "--agent-home", str(tmp_path),
        "--channel", "autonomous", "--tool", "run_shell",
        "--args", '{"command": "pytest -q"}', "--json",
    ])
    assert r_test.exit_code == 0
    assert json.loads(r_test.output)["data"]["effect"] == "allow"

def test_cli_skill_pet_theme_mcp_and_validation_exit_code_2(tmp_path: Path):
    runner = CliRunner()
    runner.invoke(cli, ["init", "--agent-home", str(tmp_path), "--json"])

    # Invalid server name returns exit code 2 + structured JSON error
    r_bad = runner.invoke(cli, ["mcp", "add", "--agent-home", str(tmp_path), "bad name!", "--command", "echo", "--json"])
    assert r_bad.exit_code == 2
    err = json.loads(r_bad.output)
    assert err["ok"] is False and err["code"] == "INVALID_ARGUMENT"

    # Pet & theme set roundtrip
    r_theme = runner.invoke(cli, ["theme", "set", "--agent-home", str(tmp_path), "default-dark", "--json"])
    assert r_theme.exit_code == 0
    assert json.loads(r_theme.output)["data"]["active_theme"] == "default-dark"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_harness_cli.py -v`
Expected: FAIL (`No such command 'init'`).

- [ ] **Step 3: Implement `gwa/cli/harness_cmds.py` and wire into `gwa/cli/main.py`**

- Create `gwa/cli/harness_cmds.py` with clean JSON envelope helper (`_emit_ok`, `_emit_error` with exit code `1` or `2`), best-effort daemon HTTP reload notifier (`_notify_daemon`), and Click groups `init`, `inspect`, `doctor`, `mcp`, `skill`, `perm`, `pet`, `theme`, `voice`, `workspace`.
- Register all groups on `cli` in `gwa/cli/main.py`; wire `permission_requested` inline approval prompt (`[1] Allow once / [2] Always allow (rule) / [3] Deny`) into `_run_daemon_chat` and add `/sleep`, `/wake`, `/mute`, `/unmute`, `/approvals` slash commands.

- [ ] **Step 4: Run full test suite (all v2.0.0 + v2.1 tests)**

Run: `pytest tests/ -q`
Expected: ALL tests pass (72 existing v2.0.0 tests + all new v2.1 tests, 0 failures).

- [ ] **Step 5: Commit**

```bash
git add gwa/cli/harness_cmds.py gwa/cli/main.py tests/test_harness_cli.py
git commit -m "feat(v2.1): add external-agent --json CLI, gwa doctor, and inline chat approvals"
```
