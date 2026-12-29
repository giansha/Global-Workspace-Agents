# GWA External-Agent Playbook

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
