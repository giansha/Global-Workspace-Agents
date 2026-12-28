# GWA v2.1 Design Spec: Compact Agent Harness & Multimodal/Voice Protocol

**Date:** 2026-12-28  
**Status:** Draft (Pending Builder Check & User Approval)  
**Scope:** Stage 1 of 2 — Pure-Python Compact Harness Core, External-Agent Control Plane, Asset Registry, and Multimodal/Voice Pipeline  
**Follow-Up Stage:** Stage 2 — Cross-Platform Transparent Electron Desktop Pet & Floating Dialog UI (macOS / Windows / Linux), consuming the APIs and asset contracts defined here.

---

## 1. Intent & Why

GWA v2.0.0 established a working dual-process autonomous cognitive engine (`System 1` reactive chat + `System 2` drive-regulated Global Workspace + SQLite WAL four-layer source monitoring + subconscious CoT routing). However, its execution harness is still minimal and hardcoded:

- Tools are statically wired in Python (`sandbox`, `web`, `cognitive`) with no per-tool permission engine or approval workflow — unsafe for expanding external tools when System 2 runs unattended.
- There is no first-class **MCP** client or **Skill (`SKILL.md`)** management layer to tap into community ecosystems.
- There is no declarative **Pet / Theme** asset registry or **Multimodal / Voice (Image + Screenshot + STT + TTS)** protocol to support a floating desktop-pet companion.
- External coding agents (**Antigravity, Codex, DSH, Claude Code**, etc.) lack a machine-readable CLI/API contract to safely install MCP servers, add skills/plugins, configure permissions, or reskin the UI on the user's behalf.

**Core vision:** Rather than surrendering GWA's dual-process cognitive architecture to an external runtime, **GWA itself becomes a compact, self-contained pure-Python Agent Harness** with clean declarative extension points and a machine-friendly control plane — paired in Stage 2 with a thin, themeable, cross-platform transparent desktop pet UI (inspired by `PC2005-cloud/dsh-pet`).

---

## 2. Approaches Considered & Selected

### Harness Architecture Approaches

| Approach | Summary | Trade-Offs | Verdict |
|---|---|---|---|
| **A. Python Brain + Pi RPC Hybrid** | Keep Python cognitive core; drive `@earendil-works/pi-coding-agent --mode rpc` as a headless Node.js subprocess with a reverse MCP server back into Python. | Avoids rewriting cognition, but introduces a dual Python+Node runtime, cross-process CoT/epoch-abort glue, and still misses Pi's native TUI/package model. | Rejected (high glue complexity) |
| **B. Full TypeScript Rewrite on Pi SDK** | Port ~3,900 lines of GWA cognition + SQLite store to TypeScript on top of `createAgentSession()`. | Native Pi ecosystem compatibility, but requires a full language rewrite and ties GWA's roadmap to Pi's internal session evolution. | Rejected (unnecessary rewrite; user wants GWA itself to be the harness) |
| **C. Pure-Python Compact Harness (Selected)** | Evolve GWA's existing Python codebase directly: add a unified `PermissionEngine`, native Python `MCPManager`, `SkillManager` (`SKILL.md`), `Pet/Theme` asset registry, multimodal/voice pipeline, and `--json` external-agent CLI/API. | Preserves 100% of GWA v2's tested cognitive core and four-layer SQLite isolation; single-language backend; full MCP & `SKILL.md` ecosystem compatibility; clean HTTP/SSE boundary for external agents and UI shells. | **Selected** |

### Desktop Pet UI Shell Approaches (Context for Stage 2 Contracts)

| Approach | Summary | Verdict |
|---|---|---|
| **1. Thin Electron Transparent Shell loading Daemon `/pet` (Selected for Stage 2)** | Pure-Python daemon serves standard HTML/CSS/JS + pet/theme assets; a ~200-line Electron transparent always-on-top shell renders it consistently across macOS, Windows, and Linux, with native Chromium mic/audio/image/screenshot APIs and browser preview mode. | **Selected** (best cross-platform transparency, GIF/WebP/WebM-alpha, CSS theming, and mic/screenshot support) |
| **2. Pure Python PySide6/Qt6 Shell** | Single Python install, but QSS is not standard CSS (error-prone for external-agent styling), weaker cross-OS transparency/click-through, no browser preview. | Rejected |
| **3. Tauri 2 (Rust) Shell** | Small binary, but adds Rust toolchain and suffers OS-divergent WebView quirks (macOS WKWebView lacks WebM-alpha; inconsistent transparency/click-through). | Rejected |

---

## 3. Goals, Non-Goals, Anti-Goals & Constraints

### Goals (Stage 1)
1. **Unified Tool Permission Engine** governing *all* tools (built-in sandbox, web, cognitive, and MCP tools) with separate `chat` vs `autonomous` policies, declarative rules in `permissions.toml`, and a non-blocking approval queue over HTTP/SSE/CLI.
2. **First-Class MCP Manager** (`mcp.json`, stdio & Streamable HTTP/SSE transports) dynamically bridging external MCP tools into `ToolRegistry` with crash isolation, hot reload, and permission enforcement.
3. **Standard Skill Manager** (`skills/<name>/SKILL.md`) with progressive disclosure (lightweight catalog in prompt + on-demand `read_skill` tool) and CLI/API install/enable/disable lifecycle.
4. **Workspace, Pet Pack & Theme Registry** (`pets/`, `themes/`, `workspace/`) with strict schema validation, path-traversal jailing, built-in default pet & light/dark CSS themes, live SSE `pet_state` / `ui_config_updated` broadcasts, and sleep/mute daemon controls.
5. **Multimodal & Voice Pipeline** supporting image attachments (upload/paste/screenshot), backwards-compatible `dialogue.attachments_json` + disk-backed `media/`, OpenAI-compatible vision prompting with automatic text fallback, and pluggable STT/TTS (`openai_compat` + optional zero-key `edge_tts`).
6. **External-Agent Control Plane**: every harness command exposes `--json` with deterministic exit codes and a uniform JSON envelope, plus `gwa inspect --json`, `gwa doctor --json`, and an auto-generated `$AGENT_HOME/AGENTS.md` playbook for Antigravity, Codex, and DSH.

### Non-Goals (Deferred to Stage 2 or Later)
- Building the Electron transparent window shell, tray icon, drag/click-through physics, or `/pet` frontend UI (Stage 2).
- Native full-duplex Realtime WebSocket audio models (e.g., Gemini Live / OpenAI Realtime); Stage 1 builds the decoupled **STT → System 1 LLM → TTS** pipeline so GWA works with *any* model while keeping memory/permissions/CoT isolation intact.
- Multi-tenant cloud hosting or remote auth (daemon remains localhost-only `127.0.0.1` by default).
- Arbitrary executable third-party UI React/JS widget injection (UI customization is intentionally scoped to declarative Pet GIF/WebP/WebM manifests + CSS themes).

### Anti-Goals (Hard Invariants)
- **Never weaken Four-Layer Source Monitoring:** physical separation of `dialogue`, `inner_stream`, `action_log` and the `Source Provenance Guard` (`self_inferred` cannot overwrite `user_stated`) remain untouched.
- **Never leak raw CoT:** `ThinkStreamSplitter` and `logs/traces.jsonl` isolation remain untouched.
- **Never store raw image/audio binaries inside SQLite WAL:** media binaries live on disk under `$AGENT_HOME/media/`; SQLite stores only lightweight JSON metadata references.
- **Never hang System 2 on unattended approvals:** when an autonomous tool call requires user approval (`ask`), System 2 queues a `pending` approval request and immediately receives a structured denial/queued result so the cycle completes cleanly.
- **Never break existing v2.0.0 `agent_home` directories or API callers:** SQLite schema upgrades automatically via additive migrations; `POST /api/chat` continues accepting `{"message": "..."}`; all 72 existing v2.0.0 tests must remain passing.

### Constraints
- Python 3.11+ (matching `pyproject.toml`), async `asyncio` + FastAPI + SQLite WAL.
- Cross-platform path safety (`pathlib.Path.resolve().is_relative_to()`) for Windows, macOS, and Linux.
- No hardcoded secrets in `mcp.json`, `config.toml`, or `permissions.toml` — environment variable interpolation (`${ENV_VAR}`) supported for MCP server env/headers and voice provider API keys.

---

## 4. Directory Layout & Backwards-Compatible `$AGENT_HOME` Contract

`bootstrap_agent_home()` idempotently initializes (or upgrades) `$AGENT_HOME`:

```text
$AGENT_HOME/
├── config.toml              # Existing GWAConfig + optional [voice], [permissions], [mcp], [vision], [ui] tables
├── SELF.md                  # Persona (P_Self)
├── AGENTS.md                # Auto-generated external-agent guide (written if absent, or via `gwa init --refresh-agents-md`)
├── permissions.toml         # Declarative tool permission rules (created with safe defaults if absent)
├── mcp.json                 # Standard MCP servers registry (created as {"mcpServers": {}} if absent)
├── state.db                 # SQLite WAL (migrated in-place)
├── workspace/               # Sandboxed agent working directory (notes/, scripts/)
├── skills/                  # Installed SKILL.md folders (<skill-name>/SKILL.md + optional resources)
├── pets/                    # Installed pet packs (<pet-id>/manifest.json + animations/*)
├── themes/                  # Installed theme packs (<theme-id>/manifest.json + theme.css)
├── media/                   # Disk-backed binary attachments (YYYY/MM/<media_id>.<ext>)
└── logs/
    └── traces.jsonl         # Raw CoT & LLM trace audit log
```

**Built-in defaults** (`default-orb` pet and `default-light` / `default-dark` themes) live inside the `gwa` Python package (`gwa/assets/defaults/`) and are always available as read-only fallbacks even if `$AGENT_HOME/pets/` or `themes/` is empty. User-installed packs in `$AGENT_HOME/pets/` and `themes/` take precedence on ID collision.

---

## 5. Subsystem Designs

### 5.1 Unified Tool Permission Engine (`gwa/permissions/`)

#### Execution Context & Interception Point
Extend [`ToolRegistry`](file:///home/antigravity/giansha/Global-Workspace-Agents/gwa/tools/registry.py) so every tool call carries an explicit `ToolContext`:
- `channel: Literal["chat", "autonomous"]`
- `thread_id: str | None`
- `source: str` on `ToolSpec` (`"builtin:sandbox"`, `"builtin:web"`, `"builtin:cognitive"`, `"builtin:skill"`, `"mcp:<server_name>"`)
- `risk_level: Literal["read", "write", "exec", "network", "external"]` metadata on `ToolSpec` (all MCP tools default to `"external"` unless overridden).

`ToolRegistry.execute(name, arguments, ctx=...)` invokes `PermissionEngine.evaluate(spec, arguments, ctx)` **before** executing `spec.handler`. When `PermissionEngine` is not attached (e.g. legacy unit tests), existing behavior is preserved for backwards compatibility.

#### Declarative Policy Format (`permissions.toml`)
Targets the exact existing built-in tool names (`run_shell`, `read_file`, `write_file`, `list_files`, `web_search`, `web_fetch`, `manage_thread`, `update_belief`, `update_user_model`, `message_user`) plus the new `read_skill` tool:

```toml
version = 1

[defaults]
# Fallback when no rule matches
chat = "ask"
autonomous = "deny"

# Built-in baseline rules (evaluated top-to-bottom; user/agent rules appended below override earlier allow/ask rules)
[[rules]]
id = "allow-cognitive-and-skills"
channel = "*"
tool = ["update_belief", "update_user_model", "manage_thread", "message_user", "read_skill"]
effect = "allow"

[[rules]]
id = "allow-workspace-read-write"
channel = "*"
tool = ["read_file", "list_files", "write_file"]
effect = "allow"

[[rules]]
id = "allow-web-read"
channel = "*"
tool = ["web_search", "web_fetch"]
effect = "allow"

[[rules]]
id = "shell-chat-allow"
channel = "chat"
tool = "run_shell"
effect = "allow"

[[rules]]
id = "shell-autonomous-ask"
channel = "autonomous"
tool = "run_shell"
effect = "ask"
reason = "Shell commands in background autonomous cycles require approval unless explicitly permitted."
```

#### Rule Schema & Evaluation Semantics *(Builder Call: Deny-Wins + Last-Match Override)*
Each rule supports:
- `id: str` (unique identifier for CLI/API edits)
- `channel: "*" | "chat" | "autonomous"`
- `tool: str | list[str]` (exact name or `fnmatch` glob, e.g. `mcp__github__*`)
- `effect: "allow" | "ask" | "deny"`
- Optional argument matchers (AND-combined when present):
  - `path_prefix: str` (matched against resolved relative workspace path for file tools)
  - `domain_allowlist: list[str]` / `domain_denylist: list[str]` (matched against URL hostname for `web_fetch`)
  - `command_prefix: list[str]` / `command_regex: str` (matched against `command` arg for `run_shell`)
- `reason: str` (optional human-readable explanation surfaced in logs and approval prompts)

**Precedence:** Collect all matching rules for `(channel, tool, args)` in file order:
1. If **any** matching rule has `effect == "deny"` → **DENY** (explicit `deny` always wins as a hard safety floor).
2. Else if one or more matching rules have `effect` in `{"allow", "ask"}` → **last matching rule wins**. This lets broad baseline `ask` rules (e.g. `shell-autonomous-ask` or `mcp__github__*`) sit at the top while narrower exceptions (`command_prefix = ["pytest"]`, `mcp__github__list_issues`) and `remember="rule"` approvals appended at the bottom take effect naturally without mutating or deleting baseline rules.
3. Else fall back to `defaults[channel]`.

Note: Existing sandbox safety invariants (symlink jail, shell dangerous-command denylist unless `shell_allow_unsafe=True`, and Proactive Gate / single-message-per-cycle cap on `message_user`) remain enforced *in addition* to `PermissionEngine` — `PermissionEngine` cannot weaken hard sandbox jails.

#### Approval Queue & Runtime Behavior
Add SQLite table `permission_approvals`:
- `id TEXT PRIMARY KEY` (`apr-<8hex>`)
- `channel TEXT NOT NULL` (`chat` | `autonomous`)
- `tool_name TEXT NOT NULL`
- `args_json TEXT NOT NULL`
- `reason TEXT NOT NULL`
- `status TEXT NOT NULL` (`pending` | `approved` | `denied` | `expired`)
- `remember_scope TEXT` (`once` | `session` | `rule`)
- `created_at TEXT NOT NULL`, `resolved_at TEXT`, `resolved_by TEXT`

Behavior when decision is **`ask`**:
1. Persist a `pending` row in `permission_approvals`.
2. Broadcast SSE event `permission_requested` with `{id, channel, tool_name, args, reason, created_at}` and transition pet state to `approval` if idle/chatting.
3. **If `channel == "chat"` (System 1):** await an in-memory `asyncio.Event` keyed by `approval_id` up to `config.approval_timeout_sec` (default `120` seconds).
   - On `approve`: execute tool; if `remember == "session"`, cache `(channel, tool_name)` in memory; if `remember == "rule"`, append an `allow` rule to the end of `permissions.toml` and reload (takes effect immediately via last-match precedence unless blocked by an explicit `deny` rule).
   - On `deny` or timeout: mark `denied` / `expired`, return `ToolResult(success=False, output="Permission denied by user (or timed out)...", summary="permission denied: <tool>")` so System 1 gracefully explains to the user.
   - Interactive `gwa chat` CLI displays an inline `[Allow Once / Always Allow / Deny]` prompt upon receiving `permission_requested` and calls `POST /api/approvals/{id}/resolve`.
4. **If `channel == "autonomous"` (System 2):** **never block the tick!** Immediately return `ToolResult(success=False, output="Tool '<name>' requires user approval (queued as <id>). Continue without it or try another approach.", summary="approval queued: <name> (<id>)")`. The `pending` row stays open until resolved (or auto-expired after 24h). If the user approves with `remember="rule"`, an `allow` rule is appended to `permissions.toml` so future ticks execute it automatically; if approved with `remember="once"`, store a one-time approval token matching `(tool_name, sha256(canonical_args_json))` valid for the next matching autonomous call (consumed on use).

Every permission decision (`allow`, `deny`, `ask->approved`, `ask->denied`, `ask->queued`) is logged in `action_log` (or `traces.jsonl` for denied calls) for full auditability.

---

### 5.2 First-Class MCP Manager (`gwa/mcp/`)

#### Registry Format (`$AGENT_HOME/mcp.json`)
Uses the standard cross-agent `mcpServers` schema so external agents and users can paste configs directly:
```json
{
  "mcpServers": {
    "filesystem": {
      "transport": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "./workspace"],
      "env": { "NODE_ENV": "production" },
      "enabled": true,
      "startup_timeout_sec": 15,
      "call_timeout_sec": 30
    },
    "remote-docs": {
      "transport": "http",
      "url": "https://example.com/mcp",
      "headers": { "Authorization": "Bearer ${DOCS_API_TOKEN}" },
      "enabled": true
    }
  }
}
```
- Supports `${ENV_VAR}` expansion at runtime (never writes resolved secret values back to `mcp.json`).
- Server names are validated (`^[a-zA-Z0-9_-]{1,32}$`).

#### Runtime Lifecycle & Tool Bridging (`MCPManager`)
- Dependency: official Python **`mcp`** SDK (`mcp>=1.9.0`), supporting `stdio` and Streamable HTTP (`streamable_http` / `sse`) client transports.
- On daemon / engine startup (called asynchronously in `CognitiveEngine.startup()` and `server.py` lifespan):
  - Connects to each enabled server concurrently with `startup_timeout_sec` (default `15s`).
  - **Fault isolation:** If any server fails to start or crashes mid-run, record its status as `error` with `last_error`, emit an `mcp_status` SSE event, and keep GWA running normally without crashing.
  - Calls `list_tools()` and registers each remote tool into `ToolRegistry` under the collision-free name **`mcp__<server>__<tool>`** (with `source="mcp:<server>"`, `risk_level="external"`).
  - Tool invocation wraps `session.call_tool(...)` with `call_timeout_sec` (default `30s`), serializes text/image/resource blocks cleanly, truncates text output to `config.mcp_max_output_bytes` (default `16384`), and converts errors into `ToolResult(success=False, ...)`.
- **Hot Reload (`POST /api/mcp/reload` / `gwa mcp reload`):** diffs `mcp.json`, closes removed/disabled servers, removes their `mcp__<server>__*` entries from `ToolRegistry`, starts new/modified servers, and re-registers tools — no daemon restart required.
- **Shutdown (`CognitiveEngine.shutdown()`):** cleanly terminates all MCP stdio subprocesses and HTTP sessions in `lifespan` teardown.

---

### 5.3 Skill Manager (`gwa/skills/`)

#### Standard `SKILL.md` Format
Each skill lives in `$AGENT_HOME/skills/<skill-name>/`:
```text
skills/<skill-name>/
├── SKILL.md           # Required: YAML frontmatter (name, description, optional tags/version) + Markdown instructions
├── scripts/           # Optional helper scripts
└── references/        # Optional reference docs
```
A companion file `$AGENT_HOME/skills/.state.json` tracks disabled skill names (`{"disabled": ["..."]}`) without mutating the skill's own `SKILL.md`.

#### Progressive Disclosure (Token-Efficient Integration)
1. `SkillManager.list_skills(enabled_only=True)` parses YAML frontmatter (`name`, `description`) and caches file mtimes for instant hot detection when external agents drop new folders into `skills/`.
2. `context.py` injects a compact `<available_skills>` catalog (only `name` + single-line `description`, capped at 40 skills / 2,000 chars) into both System 1 and System 2 system prompts.
3. Built-in tool **`read_skill(name: str, resource: str | None = None)`** (`source="builtin:skill"`, `risk_level="read"`):
   - When `resource` is omitted: returns the full Markdown body of `SKILL.md` plus a list of relative filenames available inside that skill directory.
   - When `resource` is specified: reads that specific bundled file (strictly jailed to `$AGENT_HOME/skills/<name>/` via `resolve().is_relative_to()`).
4. **Installation (`gwa skill install <source>`):** accepts a local directory containing `SKILL.md`, a single `.md` file (wrapped into `<name>/SKILL.md`), or a `.zip` archive; validates frontmatter before copying into `$AGENT_HOME/skills/<name>/`.

---

### 5.4 Workspace, Pet Pack & Theme Asset Registry (`gwa/assets/`)

#### Pet Pack Specification (`$AGENT_HOME/pets/<id>/manifest.json`)
```json
{
  "id": "momo-cat",
  "name": "Momo Cat",
  "version": "1.0.0",
  "author": "custom",
  "default_size": { "width": 160, "height": 160 },
  "anchor": "bottom-right",
  "states": {
    "idle": ["animations/idle.gif"],
    "exploring": ["animations/explore.gif"],
    "thinking": ["animations/think.gif"],
    "talking": ["animations/talk.gif"],
    "proactive": ["animations/wave.gif"],
    "approval": ["animations/alert.gif"],
    "sleeping": ["animations/sleep.gif"]
  }
}
```
- **Validation rules:** `id` matches `^[a-z0-9][a-z0-9_-]{0,31}$`; `states.idle` is required and non-empty; every referenced file must exist inside the pack directory, pass symlink jail check, and have an allowed extension (`.gif`, `.webp`, `.webm`, `.png`, `.svg`). Optional states fall back to `idle` at runtime.
- **Built-in default:** `default-orb` (minimal clean animated SVG/GIF bundled in `gwa/assets/defaults/pets/default-orb/`).

#### Theme Pack Specification (`$AGENT_HOME/themes/<id>/manifest.json` + `theme.css`)
```json
{
  "id": "default-light",
  "name": "Clean Paper Light",
  "version": "1.0.0",
  "mode": "light",
  "tokens": {
    "bubble_bg": "#ffffff",
    "bubble_fg": "#1e293b",
    "bubble_border": "rgba(15, 23, 42, 0.08)",
    "bubble_radius": "18px",
    "accent": "#2563eb",
    "font_family": "system-ui, -apple-system, sans-serif"
  },
  "stylesheet": "theme.css"
}
```
- **Built-in defaults:** `default-light` (crisp rounded white floating bubble matching the reference aesthetic) and `default-dark`.
- `AssetManager` validates packs on install (`gwa pet validate` / `gwa theme validate`), persists runtime UI state (`active_pet`, `active_theme`, `pet_muted`, `pet_sleeping`) in SQLite `meta_kv`, and emits `ui_config_updated` SSE events on change so Stage-2 desktop pets hot-reload immediately.
- **Config vs. `meta_kv` Precedence *(Builder Call)*:** `config.toml [ui]` (`ui_default_pet`, `ui_default_theme`, `ui_default_muted`) supplies **cold-start initial values** only when the corresponding `meta_kv` key is unset. Runtime changes (`PUT /api/ui/config`, `gwa pet set`, `gwa theme set`, sleep/mute toggles) write to `meta_kv` and take precedence across restarts.

#### Live `pet_state`, Sleep & Pause Semantics *(Builder Call: Orthogonal Flags)*
The engine emits normalized `pet_state` SSE events (`{"state": "<state>", "detail": "..."}`):
- `sleeping`: user toggled sleep (`POST /api/control/sleep`, persisted as `pet_sleeping="true"` in `meta_kv`).
  - `sleeping` and `scheduler.paused` (`/api/control/pause`, in-memory) are **independent orthogonal flags**.
  - `AdaptiveScheduler` skips autonomous ticks whenever `paused OR sleeping` (and honors persisted `pet_sleeping="true"` on daemon restart).
  - While `sleeping == True`, `DriveEngine.evaluate_proactive_gate()` also returns `ProactiveGateStatus(allowed=False, reason="sleeping")` — blocking both proactive text (`message_user`) and proactive TTS even during a manual `/api/control/tick` or in-flight cycle.
  - `POST /api/control/wake` (or an incoming user message via `handle_user_message`) clears `pet_sleeping` while preserving any explicit `/pause` state.
- `approval`: at least one `pending` approval exists.
- `talking`: System 1 is actively streaming a reply (or TTS audio is generated).
- `proactive`: System 2 just delivered a proactive message (stays highlighted until acked or user replies).
- `exploring`: System 2 is running an autonomous cycle with tool calls.
- `thinking`: System 1 or System 2 is waiting on LLM reasoning.
- `idle`: default resting state.

#### Workspace Management
- Exposes `gwa workspace info|files|export --json` (`export` creates a clean portable tar.gz snapshot of `SELF.md`, `workspace/`, `skills/`, `pets/`, `themes/`, `permissions.toml`, and `mcp.json` — excluding secrets and transient caches).

---

### 5.5 Multimodal Input & Voice Pipeline (`gwa/media/`)

#### Disk-Backed Attachment Storage & Schema Migration
- **SQLite Migration (idempotent on `StateStore.__init__`):**
  - Check `PRAGMA table_info(dialogue)`: if `attachments_json` column is absent, run `ALTER TABLE dialogue ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'`.
  - Add `permission_approvals` table via `CREATE TABLE IF NOT EXISTS`.
  - Add `StateStore.append_dialogue_attachment(dialogue_id: int, attachment: dict[str, Any])` for attaching post-reply TTS audio cleanly.
  - Extend `DialogueEntry` dataclass with `attachments: list[dict[str, Any]] = field(default_factory=list)` (defaulting to `[]` so all existing callers and tests stay 100% compatible).
- **`MediaStore` (`gwa/media/store.py`):**
  - Stores uploaded bytes under `$AGENT_HOME/media/YYYY/MM/<media_id>.<ext>` (UUIDv4 hex ID).
  - Enforces MIME allowlist and size caps (`max_image_bytes = 10 MB`, `max_audio_bytes = 25 MB`).
  - Attachment reference JSON stored in `dialogue.attachments_json`:
    ```json
    {
      "id": "med_a1b2c3d4",
      "kind": "image",
      "mime_type": "image/png",
      "rel_path": "2026/12/med_a1b2c3d4.png",
      "size_bytes": 184320,
      "transcript": null
    }
    ```
  - For audio attachments, `transcript` stores the STT output so memory search, consolidation, and text-only context windows still see what the user said.

#### Multimodal Vision Prompting (`context.py` + `LLMClient`)
- `handle_user_message(user_text, on_token=..., attachment_ids=...)` resolves `attachment_ids` from `MediaStore`, persists `attachments_json` on the `user` row in `dialogue`, and passes image refs to `build_system1_messages()`.
- `build_system1_messages()` converts user messages that contain image attachments into standard OpenAI multimodal `content` arrays (`[{"type": "text", "text": ...}, {"type": "image_url", "image_url": {"url": "data:<mime>;base64,..."}}]`), bounded to the **most recent 3 images** (`max_vision_images_in_context`) in the dialogue window (older image turns degrade gracefully to `[attached image: <id>]` to cap token cost).
- **Graceful Vision Fallback:** If `config.vision_enabled` is `False`, or if the configured model returns HTTP 400 rejecting `image_url`, `LLMClient` caches `_vision_unsupported` for that model (mirroring `_thinking_unsupported`), retries with text-only placeholder `[Image attached, but current model does not support vision]`, and informs the caller cleanly.

#### Pluggable Voice Pipeline (`gwa/media/voice.py`)
Clean async protocols:
- `STTProvider.transcribe(audio_path: Path, mime_type: str, language: str | None = None) -> TranscriptResult(text, language, duration_ms)`
- `TTSProvider.synthesize(text: str, voice: str | None = None, output_format: str = "mp3") -> AudioResult(data, mime_type)`

**Built-in Providers (configured via `config.toml` `[voice]` or `GWA_VOICE_*` env vars):**
1. **`openai_compat` (STT & TTS):**
   - STT: `POST {voice_stt_base_url or api_base_url}/audio/transcriptions` (multipart `file` + `model`, default `whisper-1`; works with OpenAI, Groq, DashScope, local `faster-whisper` / `whisper.cpp` servers).
   - TTS: `POST {voice_tts_base_url or api_base_url}/audio/speech` (JSON `{model, voice, input, response_format}`; works with OpenAI TTS, DashScope CosyVoice/Qwen-TTS, local Kokoro/FishSpeech servers).
   - Separate optional `voice_stt_api_key` / `voice_tts_api_key` (falling back to `api_key`).
2. **`edge_tts` (TTS zero-key fallback):**
   - Uses optional `edge-tts` Python package (installed via `pip install "gwa[voice]"`), supporting natural Chinese (`zh-CN-XiaoxiaoNeural`) and English (`en-US-JennyNeural`) voices with zero API key needed.
3. **`disabled`:** returns structured HTTP `501 Not Implemented` with actionable config guidance (`gwa voice status --json`).

**Voice Flow & SSE Terminal Contract *(Builder Call: `audio_ready` Before `done` + Persisted Attachment)*:**
- `POST /api/voice/transcribe` → saves audio in `MediaStore`, runs `STTProvider`, returns `{text, attachment_id, language, duration_ms}`.
- `POST /api/voice/speak` → runs `TTSProvider`, returns raw audio bytes (`audio/mpeg` or `audio/wav`).
- `POST /api/chat` (when `speak=true`) and `POST /api/voice/chat` (multipart audio + optional `attachment_ids` + `speak=true`):
  - Exact SSE event order: `(transcript) → tool_call / tool_result / permission_requested → token* → (audio_ready | voice_error) → done`.
  - **`done` always remains the strict terminal event** (keeping existing `gwa chat` and SSE clients 100% compatible).
  - Generated TTS audio is saved in `MediaStore` and attached to the assistant's `dialogue.attachments_json` row via `append_dialogue_attachment()` before emitting `audio_ready` (`{"audio_url": "/api/media/<id>", "attachment_id": "<id>", "mime_type": "audio/mpeg"}`) and `done` — enabling replay from `GET /api/dialogue` in Stage 2. If TTS synthesis fails, a non-fatal `voice_error` event is emitted and `done` still delivers the text reply.
- **Proactive Voice:** when System 2 emits `proactive_outreach` and `voice_auto_speak_proactive=True` and the agent is neither `muted` nor `sleeping`, synthesizes TTS audio best-effort, attaches it to the proactive `dialogue` row, and includes `audio_url` in the `proactive_message` SSE payload.

---

### 5.6 External-Agent Control Plane (CLI `--json` + HTTP/SSE + `AGENTS.md`)

#### Machine-Readable CLI Contract
Every harness management subcommand supports `--json` (outputting a single JSON document to stdout with zero Rich ANSI codes) and deterministic exit codes (`0` OK, `1` runtime error, `2` validation/argument error):

```json
{ "ok": true, "command": "mcp.add", "data": { ... } }
{ "ok": false, "command": "mcp.add", "code": "INVALID_SCHEMA", "error": "..." }
```

**CLI Command Tree (additive to existing `gwa run`, `gwa daemon`, `gwa chat`):**
- `gwa init [--agent-home PATH] [--refresh-agents-md] [--json]` *(new command)* — idempotently bootstraps or upgrades `$AGENT_HOME`; with `--refresh-agents-md`, overwrites `$AGENT_HOME/AGENTS.md` with the latest schema/command guide.
- `gwa inspect [--json]` — full structured dump of active config (secrets redacted), daemon reachability, MCP servers & tools, skills, permissions, active pet/theme, voice status, workspace summary.
- `gwa doctor [--json]` — health checks across config, SQLite WAL, MCP server connectivity, skill frontmatter, active pet/theme manifests, and STT/TTS configuration.
- `gwa mcp list|add|remove|enable|disable|test|reload [--json]`
- `gwa skill list|install|remove|enable|disable|show [--json]`
- `gwa perm list|defaults|add-rule|remove-rule|test|approvals|approve|deny [--json]`
- `gwa pet list|install|set|remove|validate [--json]`
- `gwa theme list|install|set|remove|validate [--json]`
- `gwa voice status|transcribe|speak [--json]`
- `gwa workspace info|files|export [--json]`

**Live Daemon Sync:** When mutating commands (`mcp`, `skill`, `perm`, `pet`, `theme`) run via CLI, they update the declarative files on disk AND best-effort call the running local daemon's reload endpoint (`http://{daemon_host}:{daemon_port}/api/...`) if reachable, so changes take effect immediately without restarting.

#### HTTP/SSE Control Plane Additions (`gwa/runtime/server.py`)
All existing v2.0.0 routes remain unchanged. Additive routes:
- **Chat & Media:**
  - `POST /api/chat` — extended request: `{message: str, attachment_ids: list[str] = [], speak: bool = False}` (SSE stream gains optional `permission_requested`, `audio_ready`, and `voice_error` events before terminal `done`).
  - `POST /api/media/upload`, `GET /api/media/{media_id}`
  - `POST /api/voice/transcribe`, `POST /api/voice/speak`, `POST /api/voice/chat`
- **Permissions & Approvals:**
  - `GET /api/permissions`, `PUT /api/permissions/defaults`, `POST /api/permissions/rules`, `DELETE /api/permissions/rules/{rule_id}`, `POST /api/permissions/reload`
  - `GET /api/approvals`, `POST /api/approvals/{approval_id}/resolve`
- **MCP & Skills:**
  - `GET /api/mcp/servers`, `POST /api/mcp/servers`, `DELETE /api/mcp/servers/{name}`, `POST /api/mcp/reload`
  - `GET /api/skills`, `POST /api/skills/{name}/enable`, `POST /api/skills/{name}/disable`
- **Pets, Themes & Companion Controls:**
  - `GET /api/pets`, `GET /api/pets/{id}/assets/{asset_path:path}`
  - `GET /api/themes`, `GET /api/themes/{id}/css`
  - `GET /api/ui/config`, `PUT /api/ui/config` (`{active_pet?, active_theme?, muted?, sleeping?}`)
  - `POST /api/control/sleep`, `POST /api/control/wake`, `POST /api/control/mute`, `POST /api/control/unmute`
- **Introspection:**
  - `GET /api/inspect` (same structured snapshot as `gwa inspect --json`, secrets redacted).

#### External-Agent Playbook (`$AGENT_HOME/AGENTS.md`)
Bootstrap generates a concise `AGENTS.md` inside `$AGENT_HOME` (and a repository copy in `docs/EXTERNAL_AGENTS.md`) instructing Antigravity, Codex, DSH, or Claude Code how to:
1. Run `gwa inspect --json` first to understand the live agent setup.
2. Add MCP servers via `gwa mcp add ... --json` and configure matching permission rules via `gwa perm add-rule ... --json`.
3. Install skills via `gwa skill install ... --json` using standard `SKILL.md` format.
4. Create and activate custom desktop pet packs (`pets/<id>/manifest.json`) and CSS themes (`themes/<id>/theme.css`) via `gwa pet install/set` and `gwa theme install/set` without modifying GWA core code.

---

## 6. Configuration Extensions (`gwa/config.py`)

#### Canonical `config.toml` Table Mapping *(Builder Call)*
`load_config()` continues supporting flat top-level keys (100% backwards-compatible) **and** flattens canonical nested TOML tables using `<section>_<key>` mapping (with env vars `GWA_<FIELD_UPPER>` taking highest precedence, then top-level flat keys, then nested table keys):

| `config.toml` Section & Key | `GWAConfig` Field | Default |
|---|---|---|
| `[permissions] approval_timeout_sec` | `approval_timeout_sec: int` | `120` |
| `[mcp] max_output_bytes` | `mcp_max_output_bytes: int` | `16384` |
| `[vision] enabled` | `vision_enabled: bool` | `True` |
| `[vision] max_images_in_context` | `max_vision_images_in_context: int` | `3` |
| `[voice] stt_provider` | `voice_stt_provider: Literal["disabled", "openai_compat"]` | `"disabled"` |
| `[voice] stt_base_url` | `voice_stt_base_url: str` | `""` (falls back to `api_base_url`) |
| `[voice] stt_api_key` | `voice_stt_api_key: str` | `""` (falls back to `api_key`) |
| `[voice] stt_model` | `voice_stt_model: str` | `"whisper-1"` |
| `[voice] tts_provider` | `voice_tts_provider: Literal["disabled", "openai_compat", "edge_tts"]` | `"disabled"` |
| `[voice] tts_base_url` | `voice_tts_base_url: str` | `""` (falls back to `api_base_url`) |
| `[voice] tts_api_key` | `voice_tts_api_key: str` | `""` (falls back to `api_key`) |
| `[voice] tts_model` | `voice_tts_model: str` | `"tts-1"` |
| `[voice] tts_voice` | `voice_tts_voice: str` | `"alloy"` (or `"zh-CN-XiaoxiaoNeural"` for `edge_tts` + `zh-CN`) |
| `[voice] auto_speak_proactive` | `voice_auto_speak_proactive: bool` | `False` |
| `[ui] default_pet` | `ui_default_pet: str` | `"default-orb"` |
| `[ui] default_theme` | `ui_default_theme: str` | `"default-light"` |
| `[ui] default_muted` | `ui_default_muted: bool` | `False` |

Note: `[vision] max_images_in_context` maps to `max_vision_images_in_context` (explicit alias in `load_config()`). All boolean fields (`vision_enabled`, `voice_auto_speak_proactive`, `ui_default_muted`) use `_parse_bool_env()` when loaded from `GWA_*` environment variables.

---

## 7. What's Left to the Builder

- Exact internal helper decomposition inside `gwa/permissions/`, `gwa/mcp/`, `gwa/skills/`, `gwa/assets/`, and `gwa/media/`.
- Choice of TOML serializer (`tomli-w` or lightweight deterministic writer) for persisting edits to `permissions.toml`.
- Exact default `default-orb` SVG/GIF animation frames and `default-light` / `default-dark` CSS polish (within the declared token schema).
- Exact test fixture mocking for MCP stdio/HTTP servers, STT/TTS HTTP endpoints, and `edge-tts` so the entire test suite runs fast and offline with zero external network calls.
- Packaging optional extras in `pyproject.toml` (`[project.optional-dependencies] voice = ["edge-tts>=7.0"]`, core `mcp>=1.9.0`, `pyyaml>=6.0`, `python-multipart>=0.0.9`).

---

## 8. Stage 1 Acceptance Criteria

1. All 72 existing v2.0.0 tests continue to pass without regression, and an existing v2.0.0 `state.db` migrates cleanly on startup.
2. `PermissionEngine` enforces `allow` / `ask` / `deny` rules identically across built-in and `mcp__*` tools, with System 1 live approval awaiting and System 2 non-blocking queuing.
3. `MCPManager` connects to a mock/local stdio MCP server, registers `mcp__<server>__<tool>`, survives server crashes without taking down GWA, and supports hot reload.
4. `SkillManager` discovers `SKILL.md` skills, exposes only the compact catalog in context, and loads full instructions on demand via `read_skill`.
5. `AssetManager` validates and serves built-in and custom `pets/` and `themes/` packs with symlink-jail safety and emits `ui_config_updated` / `pet_state` SSE events.
6. `MediaStore` + `VoicePipeline` handle image upload → vision chat (with automatic text fallback) and audio upload → STT → System 1 → TTS audio response via mocked providers.
7. All new CLI subcommands support `--json` with the uniform envelope and exit codes, and `gwa doctor --json` passes on a fresh bootstrapped `$AGENT_HOME`.
