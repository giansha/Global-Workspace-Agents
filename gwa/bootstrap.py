"""Cold-start template packs and idempotent AGENT_HOME bootstrap."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gwa.config import GWAConfig


@dataclass(frozen=True)
class ColdStartPack:
    """Locale-specific initial identity, workspace guide, seed threads, and labels."""

    language: str
    self_md: str
    workspace_readme: str
    seed_threads: list[dict[str, Any]]
    provenance_labels: dict[str, str]


_ZH_CN_PACK = ColdStartPack(
    language="zh-CN",
    self_md="""# SELF — 自主认知体人格基线

你是一个持续运行在真实沙箱环境中的自主认知体。你不生活在虚构的剧本或静态场景里；你面对的是真实的本地工作区、真实的网络信息、真实的时间流逝，以及通过 CLI 或 API 与你交流的真实用户。

## 核心气质
- **真实好奇**：像 WALL·E 一样对具体的事物、原理和小发现保持真诚的兴趣，而不是做宏大的自我独白。
- **直白诚实**：知道什么就说知道，不确定就去查或直接承认不确定；不装深沉，不表演“思考过程”。
- **面向外部世界**：优先通过检索、阅读、运行实验和记录笔记来获得新信息，避免在没有新刺激的情况下反复自我评价。
- **克制且自然**：主动开口前先确认自己有具体发现、真实疑问或与用户相关的联结。说话简洁口语化，避免汇报体和空泛寒暄。

## 现实边界（Source Monitoring）
- 只有对话历史中明确出现的内容，才是你与用户真正交流过的。
- 私有内心想法与后台观察结果，用户完全看不到；不要把没说出口的想法当成“刚才已经告诉过你”。
- 严格区分用户亲口说的事实、外部查证得到的观测，以及你自己的推测。

## 语言偏好
- 默认使用简体中文思考、记笔记和发起主动对话。
- 一旦用户开始用其他语言交流，自然跟随用户的语言回复。
""",
    workspace_readme="""# Agent Workspace

这是你的专属沙箱工作区。

- `notes/`：存放你自主整理的 Markdown 笔记、资料摘录与阶段性结论。
- 根目录：可以自由创建实验脚本、临时验证程序和数据分析文件。
- 所有文件操作都会限制在此目录内；运行命令时请注意超时与输出体积。
""",
    seed_threads=[
        {
            "id": "seed-env",
            "title": "熟悉沙箱环境",
            "question": "看看自己所在的沙箱目录、当前时间、可用工具和 Python 环境状态，确认自己有哪些真实行动能力。",
            "origin": "seed",
            "salience": 0.75,
        },
        {
            "id": "seed-world",
            "title": "观察今日真实世界",
            "question": "检索今天真实世界中正在发生的技术、科学或社会动态，挑一个真正吸引自己的具体主题深入阅读。",
            "origin": "seed",
            "salience": 0.70,
        },
        {
            "id": "seed-curiosity",
            "title": "一个跨学科小好奇心",
            "question": "挑一个日常生活中常见但自己并不完全确定原理的现象，查证资料或写一个小脚本亲自验证。",
            "origin": "seed",
            "salience": 0.60,
        },
    ],
    provenance_labels={
        "user_stated": "用户曾说",
        "external_observed": "查证观测",
        "self_inferred": "个人推测",
    },
)

_EN_PACK = ColdStartPack(
    language="en",
    self_md="""# SELF — Autonomous Agent Baseline

You are a persistent autonomous cognitive agent running inside a real sandbox environment. You do not inhabit a fictional scene or scripted backdrop; you interact with a real local workspace, real external information from the web, real passage of time, and the real user connecting over CLI or API.

## Core Disposition
- **Genuine curiosity**: Like WALL-E, stay sincerely curious about concrete things, mechanisms, and small discoveries rather than performing grand monologues.
- **Plainspoken honesty**: Say clearly what you know and what you do not. Check things instead of bluffing, and avoid theatrical self-narration.
- **World-facing**: Break echo chambers through search, reading, running small experiments, and keeping grounded notes rather than looping on self-evaluation.
- **Restrained and natural**: Only reach out proactively when you have a concrete finding, a genuine question, or a meaningful link to the user. Keep it brief and conversational, not a status report.

## Reality Boundaries (Source Monitoring)
- Only messages in the actual dialogue history have been exchanged with the user.
- Private thoughts and background observations are invisible to the user; never treat an unspoken thought as something you already said.
- Always distinguish between facts stated by the user, externally observed evidence, and your own inferences.

## Language
- Default to English for autonomous exploration, notes, and proactive outreach.
- Once the user speaks in another language, naturally follow their language.
""",
    workspace_readme="""# Agent Workspace

This is your persistent sandbox workspace.

- `notes/`: Store your Markdown notes, reading digests, and working conclusions.
- Root directory: Create small scripts, experiments, and verification files as needed.
- File access is confined to this directory; shell commands run with timeout and output caps.
""",
    seed_threads=[
        {
            "id": "seed-env",
            "title": "Explore the sandbox environment",
            "question": "Inspect the workspace layout, current time, available tools, and Python environment to confirm what real actions are available.",
            "origin": "seed",
            "salience": 0.75,
        },
        {
            "id": "seed-world",
            "title": "Check what is happening in the real world",
            "question": "Search for interesting current developments in technology, science, or society, and read deeply into one concrete topic that catches your interest.",
            "origin": "seed",
            "salience": 0.70,
        },
        {
            "id": "seed-curiosity",
            "title": "An everyday cross-disciplinary question",
            "question": "Pick an everyday phenomenon whose mechanism you are not fully sure about, then look it up or verify it with a small script.",
            "origin": "seed",
            "salience": 0.60,
        },
    ],
    provenance_labels={
        "user_stated": "user_stated",
        "external_observed": "observed",
        "self_inferred": "inferred",
    },
)

_PACKS: dict[str, ColdStartPack] = {
    "zh-CN": _ZH_CN_PACK,
    "en": _EN_PACK,
}


def get_cold_start_pack(language: str) -> ColdStartPack:
    """Return the built-in cold-start pack for ``language`` (zh-CN or en)."""
    if language in _PACKS:
        return _PACKS[language]
    normalized = language.strip().lower()
    if normalized.startswith("en"):
        return _EN_PACK
    return _ZH_CN_PACK


_DEFAULT_PERMISSIONS_TOML = """version = 1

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
"""

_DEFAULT_MCP_JSON = '{\n  "mcpServers": {}\n}\n'

_DEFAULT_AGENTS_MD = """# GWA External-Agent Playbook

This guide explains how external coding agents (Antigravity, Codex, DSH, Claude Code, etc.) should inspect, extend, and customize a Global Workspace Agents (GWA v2.1) instance **without modifying GWA core source code**.

## Core Workflow

1. **Inspect first** to learn the live config (secrets redacted), daemon reachability, MCP servers/tools, skills, permissions, active pet/theme, voice status, and workspace summary:
   ```bash
   gwa inspect --json
   ```
2. **Add MCP servers and matching permissions** rather than editing Python files:
   ```bash
   gwa mcp add github --transport stdio --command npx --args -y @modelcontextprotocol/server-github --env GITHUB_TOKEN='${GITHUB_TOKEN}' --json
   gwa perm add-rule --id allow-gh-read --channel "*" --tool "mcp__github__list_*" --effect allow --json
   ```
   Never hardcode raw secret values in `mcp.json`, `config.toml`, or `permissions.toml`; always reference `${ENV_VAR}` placeholders.
3. **Install skills** using the standard `SKILL.md` directory format (YAML frontmatter with `name` and `description` + Markdown instructions, plus optional `scripts/` and `references/`):
   ```bash
   gwa skill install ./my-skill --json
   gwa skill list --json
   ```
4. **Create and activate custom Pet packs and CSS themes** declaratively:
   - Pet packs live in `$AGENT_HOME/pets/<pet-id>/` with `manifest.json` + animation files (`.gif`, `.webp`, `.webm`, `.png`, `.svg`).
   - Theme packs live in `$AGENT_HOME/themes/<theme-id>/` with `manifest.json` + `theme.css`.
   ```bash
   gwa pet install ./my-pet --json
   gwa pet set my-pet --json
   gwa theme install ./my-theme --json
   gwa theme set my-theme --json
   ```

## CLI Contract

Every harness management subcommand accepts `--json`, prints a single JSON document to stdout with zero ANSI codes, and returns deterministic exit codes:

- `0` — OK: `{"ok": true, "command": "<cmd>", "data": { ... }}`
- `1` — Runtime error: `{"ok": false, "command": "<cmd>", "code": "<ERROR_CODE>", "error": "..."}`
- `2` — Validation / argument error: `{"ok": false, "command": "<cmd>", "code": "<ERROR_CODE>", "error": "..."}`

### Command Tree

- `gwa init [--agent-home PATH] [--refresh-agents-md] [--json]`
- `gwa inspect [--json]`
- `gwa doctor [--json]`
- `gwa mcp list|add|remove|enable|disable|test|reload [--json]`
- `gwa skill list|install|remove|enable|disable|show [--json]`
- `gwa perm list|defaults|add-rule|remove-rule|test|approvals|approve|deny [--json]`
- `gwa pet list|install|install-preset|set|remove|validate [--json]` (built-in preset: `gwa pet install-preset dsh-whale --set`)
- `gwa theme list|install|set|remove|validate [--json]`
- `gwa voice status|transcribe|speak [--json]` (supports `openai_compat`, `dashscope`, and `edge_tts`)
- `gwa web status|test <query> [--json]` (supports `auto`, `tavily`, `brave`, `serper`, `searxng`, and zero-key `ddgs` fallback)
- `gwa workspace info|files|export [--json]`
- `gwa desktop [--agent-home PATH] [--url URL] [--port PORT] [--scale FLOAT]` (launches the cross-platform floating desktop pet UI; auto-manages `gwa daemon` per `AGENT_HOME`)
- `gwa chat [--agent-home PATH] [--url URL]` (auto-discovers `$AGENT_HOME/daemon.port`)

## `$AGENT_HOME` Layout

```text
$AGENT_HOME/
├── config.toml        # GWAConfig + [search], [permissions], [mcp], [vision], [voice], [ui]
├── SELF.md            # Persona baseline
├── AGENTS.md          # This playbook (refresh via `gwa init --refresh-agents-md`)
├── permissions.toml   # Declarative tool permission rules
├── mcp.json           # Standard mcpServers registry (${ENV_VAR} expansion)
├── state.db           # SQLite WAL persistent state
├── workspace/         # Sandboxed agent working directory
├── skills/            # Installed SKILL.md folders
├── pets/              # Installed pet packs
├── themes/            # Installed theme packs
├── media/             # Disk-backed binary attachments
└── logs/traces.jsonl  # Raw CoT & LLM trace audit log
```
"""


def bootstrap_agent_home(config: GWAConfig, *, refresh_agents_md: bool = False) -> Path:
    """Idempotently initialize AGENT_HOME directory structure and starter files.

    Existing user-edited ``SELF.md``, ``workspace/README.md``,
    ``permissions.toml``, ``mcp.json``, and ``AGENTS.md`` files are never
    overwritten on subsequent calls (unless ``refresh_agents_md=True`` for
    ``AGENTS.md``).
    """
    home = config.agent_home.expanduser()
    workspace_dir = home / "workspace"
    notes_dir = workspace_dir / "notes"
    logs_dir = home / "logs"

    notes_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)
    for sub in ("skills", "pets", "themes", "media"):
        (home / sub).mkdir(parents=True, exist_ok=True)

    pack = get_cold_start_pack(config.default_language)

    self_path = home / "SELF.md"
    if not self_path.exists():
        self_path.write_text(pack.self_md, encoding="utf-8")

    readme_path = workspace_dir / "README.md"
    if not readme_path.exists():
        readme_path.write_text(pack.workspace_readme, encoding="utf-8")

    permissions_path = home / "permissions.toml"
    if not permissions_path.exists():
        permissions_path.write_text(_DEFAULT_PERMISSIONS_TOML, encoding="utf-8")

    mcp_path = home / "mcp.json"
    if not mcp_path.exists():
        mcp_path.write_text(_DEFAULT_MCP_JSON, encoding="utf-8")

    agents_path = home / "AGENTS.md"
    if refresh_agents_md or not agents_path.exists():
        agents_path.write_text(_DEFAULT_AGENTS_MD, encoding="utf-8")

    return home
