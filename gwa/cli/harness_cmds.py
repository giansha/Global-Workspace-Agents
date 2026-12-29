"""External-agent `--json` CLI subcommands, `gwa doctor`, and daemon sync helpers."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal, NoReturn

import click
import httpx

from gwa import __version__
from gwa.assets.manager import AssetManager
from gwa.assets.presets import PresetFetchError, install_pet_preset
from gwa.bootstrap import bootstrap_agent_home
from gwa.config import GWAConfig, load_config
from gwa.mcp.manager import MCPManager, MCPServerConfig, validate_server_name
from gwa.media.store import ALLOWED_MIME_TYPES
from gwa.media.voice import VoiceUnavailableError, build_voice_providers
from gwa.permissions.policy import (
    VALID_CHANNELS,
    VALID_EFFECTS,
    VALID_REMEMBER_SCOPES,
    PermissionEngine,
    PermissionRule,
)
from gwa.skills.manager import SkillManager, _parse_skill_markdown
from gwa.storage.db import StateStore
from gwa.tools.registry import ToolContext, ToolResult, ToolSpec
from gwa.tools.web import build_web_tools, get_search_status

_SECRET_CONFIG_FIELDS: tuple[str, ...] = (
    "api_key",
    "tavily_api_key",
    "brave_api_key",
    "serper_api_key",
    "voice_stt_api_key",
    "voice_tts_api_key",
)

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

_AUDIO_EXT_MIME: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
}

_REQUIRED_DB_TABLES: frozenset[str] = frozenset(
    {
        "dialogue",
        "inner_stream",
        "action_log",
        "open_threads",
        "beliefs",
        "user_model",
        "episodes",
        "token_usage",
        "autonomous_cycles",
        "meta_kv",
        "permission_approvals",
    }
)


def _open_store(db_path: Path) -> StateStore:
    store = StateStore(db_path)
    store.initialize()
    return store


# ---------------------------------------------------------------------------
# Output envelope & daemon sync helpers
# ---------------------------------------------------------------------------


def _emit_ok(
    command: str,
    data: Any,
    as_json: bool,
    *,
    message: str | None = None,
    exit_code: int = 0,
) -> None:
    if as_json:
        click.echo(
            json.dumps(
                {"ok": True, "command": command, "data": data},
                ensure_ascii=False,
            )
        )
    elif message is not None:
        click.echo(message)
    else:
        click.echo(json.dumps(data, indent=2, ensure_ascii=False))
    if exit_code != 0:
        raise SystemExit(exit_code)


def _emit_error(
    command: str,
    code: str,
    error: str,
    as_json: bool,
    *,
    exit_code: int = 1,
) -> NoReturn:
    if as_json:
        click.echo(
            json.dumps(
                {"ok": False, "command": command, "code": code, "error": error},
                ensure_ascii=False,
            )
        )
    else:
        click.echo(f"Error [{code}]: {error}", err=True)
    raise SystemExit(exit_code)


def _daemon_base_url(cfg: GWAConfig) -> str:
    from gwa.runtime.lock import read_daemon_port

    port_info = read_daemon_port(cfg.agent_home.expanduser())
    if port_info is not None:
        raw_host = port_info.get("host")
        host = raw_host if isinstance(raw_host, str) else ""
        port = int(port_info["port"])
    else:
        host = cfg.daemon_host
        port = cfg.daemon_port
    if host in {"0.0.0.0", "::", ""}:
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


def _notify_daemon(
    cfg: GWAConfig,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 1.5,
) -> bool:
    """Best-effort HTTP reload notification to a running local daemon."""
    url = f"{_daemon_base_url(cfg)}{path}"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(method, url, json=payload)
            return 200 <= resp.status_code < 300
    except Exception:
        return False


def _fetch_daemon_json(
    cfg: GWAConfig,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 1.5,
) -> tuple[bool, int | None, dict[str, Any] | None]:
    """Send a best-effort JSON HTTP request to the local daemon."""
    url = f"{_daemon_base_url(cfg)}{path}"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(method, url, json=payload)
            body: dict[str, Any] | None = None
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    body = parsed
            except Exception:
                body = None
            return True, resp.status_code, body
    except Exception:
        return False, None, None


def _load_cfg_safe(command: str, agent_home: Path | None, as_json: bool) -> GWAConfig:
    try:
        return load_config(agent_home=agent_home)
    except Exception as exc:
        _emit_error(command, "INVALID_CONFIG", str(exc), as_json, exit_code=2)


def _redact_config(cfg: GWAConfig) -> dict[str, Any]:
    data = cfg.model_dump(mode="json")
    for field_name in _SECRET_CONFIG_FIELDS:
        raw_val = data.get(field_name)
        data[field_name] = "***" if raw_val else ""
    return data


def _list_workspace_files_safe(workspace_dir: Path, max_entries: int = 200) -> list[str]:
    if not workspace_dir.exists():
        return []
    ws_root = workspace_dir.resolve()
    files: list[str] = []
    for root_str, dirnames, filenames in os.walk(ws_root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_dir = Path(root_str)
        safe_dirs: list[str] = []
        for d in dirnames:
            dp = cur_dir / d
            if dp.is_symlink() and not dp.resolve().is_relative_to(ws_root):
                continue
            safe_dirs.append(d)
        dirnames[:] = safe_dirs

        for name in filenames:
            fp = cur_dir / name
            if fp.is_symlink() and not fp.resolve().is_relative_to(ws_root):
                continue
            files.append(str(fp.relative_to(ws_root)))
            if len(files) >= max_entries:
                return files
    return files


def _parse_kv_pairs(
    items: tuple[str, ...],
    label: str,
    command: str,
    as_json: bool,
) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in items:
        key, sep, value = raw.partition("=")
        key = key.strip()
        if not sep or not key:
            _emit_error(
                command,
                "INVALID_ARGUMENT",
                f"Invalid {label} entry {raw!r}: expected KEY=VALUE.",
                as_json,
                exit_code=2,
            )
        result[key] = value
    return result


def _parse_mcp_args(
    args_opt: tuple[str, ...],
    extra_args: tuple[str, ...],
    command: str,
    as_json: bool,
) -> list[str]:
    combined = list(args_opt) + list(extra_args)
    if len(combined) == 1 and combined[0].lstrip().startswith("["):
        try:
            parsed = json.loads(combined[0])
        except json.JSONDecodeError:
            return combined
        if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
            _emit_error(
                command,
                "INVALID_ARGUMENT",
                "JSON --args value must be an array of strings.",
                as_json,
                exit_code=2,
            )
        return parsed
    return combined


def _voice_status_dict(cfg: GWAConfig) -> dict[str, Any]:
    from gwa.media.voice import (
        DASHSCOPE_DEFAULT_STT_MODEL,
        DASHSCOPE_DEFAULT_TTS_MODEL,
        DASHSCOPE_DEFAULT_TTS_VOICE,
        _resolve_dashscope_tts_url,
    )

    edge_installed = importlib.util.find_spec("edge_tts") is not None
    stt_url = cfg.voice_stt_base_url or cfg.api_base_url
    tts_url = cfg.voice_tts_base_url or cfg.api_base_url

    stt_ready = cfg.voice_stt_provider in {"openai_compat", "dashscope"} and bool(stt_url)
    stt_model = cfg.voice_stt_model
    if cfg.voice_stt_provider == "dashscope" and (not stt_model or stt_model == "whisper-1"):
        stt_model = DASHSCOPE_DEFAULT_STT_MODEL

    tts_model = cfg.voice_tts_model
    tts_voice = cfg.voice_tts_voice
    if cfg.voice_tts_provider == "openai_compat":
        tts_ready = bool(tts_url)
        effective_tts_url = tts_url
    elif cfg.voice_tts_provider == "dashscope":
        tts_ready = bool(tts_url)
        effective_tts_url = _resolve_dashscope_tts_url(tts_url)
        if not tts_model or tts_model == "tts-1":
            tts_model = DASHSCOPE_DEFAULT_TTS_MODEL
        if not tts_voice or tts_voice == "alloy":
            tts_voice = DASHSCOPE_DEFAULT_TTS_VOICE
    elif cfg.voice_tts_provider == "edge_tts":
        tts_ready = edge_installed
        effective_tts_url = ""
    else:
        tts_ready = False
        effective_tts_url = ""

    return {
        "stt": {
            "provider": cfg.voice_stt_provider,
            "base_url": stt_url if cfg.voice_stt_provider in {"openai_compat", "dashscope"} else "",
            "model": stt_model,
            "api_key_set": bool(cfg.voice_stt_api_key or cfg.api_key),
            "configured": stt_ready,
        },
        "tts": {
            "provider": cfg.voice_tts_provider,
            "base_url": effective_tts_url,
            "model": tts_model,
            "voice": tts_voice,
            "api_key_set": bool(cfg.voice_tts_api_key or cfg.api_key),
            "edge_tts_installed": edge_installed,
            "configured": tts_ready,
        },
        "auto_speak_proactive": cfg.voice_auto_speak_proactive,
    }


def _collect_env_vars_in_mcp_cfg(cfg: MCPServerConfig) -> list[str]:
    found: list[str] = []
    values: list[str] = []
    if cfg.command:
        values.append(cfg.command)
    if cfg.cwd:
        values.append(cfg.cwd)
    if cfg.url:
        values.append(cfg.url)
    values.extend(cfg.args)
    values.extend(cfg.env.values())
    values.extend(cfg.headers.values())
    for val in values:
        for match in _ENV_VAR_RE.findall(val):
            if match not in found:
                found.append(match)
    return found


def _build_local_inspect(cfg: GWAConfig) -> dict[str, Any]:
    home = cfg.agent_home.expanduser()
    store = _open_store(home / "state.db")
    perm_engine = PermissionEngine(home / "permissions.toml", store, home / "workspace")
    skill_mgr = SkillManager(home / "skills")
    asset_mgr = AssetManager(home, store, cfg)
    from gwa.tools.registry import ToolRegistry

    mcp_mgr = MCPManager(home / "mcp.json", ToolRegistry(), max_output_bytes=cfg.mcp_max_output_bytes)
    servers_out: list[dict[str, Any]] = []
    try:
        for name, scfg in mcp_mgr.load_configs().items():
            servers_out.append(
                {
                    "name": name,
                    "transport": scfg.transport,
                    "enabled": scfg.enabled,
                    "state": "disabled" if not scfg.enabled else "disconnected",
                    "tools": [],
                    "last_error": None,
                }
            )
    except Exception as exc:
        servers_out.append(
            {
                "name": "_config_error",
                "transport": "unknown",
                "enabled": False,
                "state": "error",
                "tools": [],
                "last_error": str(exc),
            }
        )

    skills_payload = [
        {
            "name": s.name,
            "description": s.description,
            "enabled": s.enabled,
            "path": str(s.path),
            "resources": list(s.resources),
            "tags": list(s.tags),
            "version": s.version,
        }
        for s in skill_mgr.list_skills(enabled_only=False)
    ]

    return {
        "version": __version__,
        "agent_home": str(home),
        "config": _redact_config(cfg),
        "mcp": {
            "servers": servers_out,
            "tools": [],
        },
        "skills": skills_payload,
        "permissions": perm_engine.to_dict(),
        "pending_approvals": [asdict(a) for a in store.list_approvals(status="pending")],
        "ui": asset_mgr.get_ui_config().to_dict(),
        "pets": [p.to_dict() for p in asset_mgr.list_pets()],
        "themes": [t.to_dict() for t in asset_mgr.list_themes()],
        "voice": _voice_status_dict(cfg),
        "search": get_search_status(cfg),
        "workspace": {
            "path": str(home / "workspace"),
            "files": _list_workspace_files_safe(home / "workspace"),
        },
    }


def _agent_home_option(fn: Any) -> Any:
    return click.option(
        "--agent-home",
        default=None,
        type=click.Path(path_type=Path),
        help="Path to persistent AGENT_HOME directory.",
    )(fn)


def _json_option(fn: Any) -> Any:
    return click.option(
        "--json",
        "as_json",
        is_flag=True,
        default=False,
        help="Emit machine-readable JSON output with no ANSI codes.",
    )(fn)


# ---------------------------------------------------------------------------
# Top-level commands: init, inspect, doctor
# ---------------------------------------------------------------------------


@click.command("init")
@_agent_home_option
@click.option(
    "--refresh-agents-md",
    is_flag=True,
    default=False,
    help="Overwrite $AGENT_HOME/AGENTS.md with the latest external-agent playbook.",
)
@_json_option
def init_cmd(agent_home: Path | None, refresh_agents_md: bool, as_json: bool) -> None:
    """Idempotently initialize or upgrade AGENT_HOME for GWA v2.1."""
    cfg = _load_cfg_safe("init", agent_home, as_json)
    try:
        home = bootstrap_agent_home(cfg, refresh_agents_md=refresh_agents_md)
        _open_store(home / "state.db")
    except Exception as exc:
        _emit_error("init", "INIT_FAILED", str(exc), as_json, exit_code=1)

    data = {
        "agent_home": str(home),
        "refreshed_agents_md": refresh_agents_md,
        "files": {
            "self_md": (home / "SELF.md").is_file(),
            "agents_md": (home / "AGENTS.md").is_file(),
            "permissions_toml": (home / "permissions.toml").is_file(),
            "mcp_json": (home / "mcp.json").is_file(),
            "state_db": (home / "state.db").is_file(),
        },
    }
    _emit_ok(
        "init",
        data,
        as_json,
        message=f"Initialized GWA v{__version__} agent home at {home}",
    )


@click.command("inspect")
@_agent_home_option
@_json_option
def inspect_cmd(agent_home: Path | None, as_json: bool) -> None:
    """Inspect active config (secrets redacted), daemon status, MCP, skills, UI, and workspace."""
    cfg = _load_cfg_safe("inspect", agent_home, as_json)
    base_url = _daemon_base_url(cfg)
    reachable, status_code, remote_data = _fetch_daemon_json(cfg, "GET", "/api/inspect")
    if reachable and status_code == 200 and remote_data is not None:
        snapshot = dict(remote_data)
        daemon_info = dict(snapshot.get("daemon") or {})
        daemon_info["reachable"] = True
        daemon_info["url"] = base_url
        snapshot["daemon"] = daemon_info
        # Defense-in-depth redaction
        if isinstance(snapshot.get("config"), dict):
            for field_name in _SECRET_CONFIG_FIELDS:
                if field_name in snapshot["config"]:
                    snapshot["config"][field_name] = "***" if snapshot["config"][field_name] else ""
    else:
        try:
            snapshot = _build_local_inspect(cfg)
        except Exception as exc:
            _emit_error("inspect", "INSPECT_FAILED", str(exc), as_json, exit_code=1)
        snapshot["daemon"] = {"reachable": False, "url": base_url}

    _emit_ok("inspect", snapshot, as_json)


@click.command("doctor")
@_agent_home_option
@_json_option
def doctor_cmd(agent_home: Path | None, as_json: bool) -> None:
    """Run health checks across config, SQLite WAL, permissions, MCP, skills, assets, and voice."""
    checks: list[dict[str, Any]] = []

    def _add_check(name: str, ok: bool, status: str, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "status": status, "detail": detail})

    # 1. Config check
    cfg: GWAConfig | None = None
    try:
        cfg = load_config(agent_home=agent_home)
        _add_check("config", True, "ok", f"Loaded config for {cfg.agent_home}")
    except Exception as exc:
        _add_check("config", False, "error", str(exc))
        _emit_ok(
            "doctor",
            {"healthy": False, "checks": checks},
            as_json,
            message=f"Doctor found config error: {exc}",
            exit_code=1,
        )
        return

    home = cfg.agent_home.expanduser()

    # 2. SQLite WAL check
    db_path = home / "state.db"
    store: StateStore | None = None
    if not db_path.is_file():
        _add_check("sqlite_wal", False, "error", f"Missing {db_path}; run `gwa init`.")
    else:
        try:
            store = StateStore(db_path)
            with sqlite3.connect(db_path) as conn:
                mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
                tables = {
                    str(row[0])
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table';"
                    ).fetchall()
                }
            missing_tables = sorted(_REQUIRED_DB_TABLES - tables)
            if mode != "wal":
                _add_check("sqlite_wal", False, "error", f"Expected WAL mode, got {mode!r}")
            elif missing_tables:
                _add_check(
                    "sqlite_wal",
                    False,
                    "error",
                    f"Missing required tables: {', '.join(missing_tables)}",
                )
            else:
                _add_check("sqlite_wal", True, "ok", f"WAL enabled; {len(tables)} tables present")
        except Exception as exc:
            _add_check("sqlite_wal", False, "error", str(exc))

    # 3. Permissions check
    perm_path = home / "permissions.toml"
    if not perm_path.is_file():
        _add_check("permissions", False, "error", f"Missing {perm_path}; run `gwa init`.")
    else:
        try:
            if store is None:
                store = StateStore(db_path)
            perm_engine = PermissionEngine(perm_path, store, home / "workspace")
            _add_check(
                "permissions",
                True,
                "ok",
                f"Valid ({len(perm_engine.rules)} rules; defaults={perm_engine.defaults})",
            )
        except Exception as exc:
            _add_check("permissions", False, "error", str(exc))

    # 4. MCP config check
    mcp_path = home / "mcp.json"
    if not mcp_path.is_file():
        _add_check("mcp", False, "error", f"Missing {mcp_path}; run `gwa init`.")
    else:
        try:
            from gwa.tools.registry import ToolRegistry

            mcp_mgr = MCPManager(mcp_path, ToolRegistry(), max_output_bytes=cfg.mcp_max_output_bytes)
            configs = mcp_mgr.load_configs()
            missing_env: list[str] = []
            for sname, scfg in configs.items():
                if not scfg.enabled:
                    continue
                for var in _collect_env_vars_in_mcp_cfg(scfg):
                    if var not in os.environ:
                        missing_env.append(f"{sname}:${var}")
            if missing_env:
                _add_check(
                    "mcp",
                    True,
                    "warn",
                    f"{len(configs)} server(s) valid; unset env var(s): {', '.join(missing_env)}",
                )
            else:
                _add_check("mcp", True, "ok", f"{len(configs)} server(s) configured and valid")
        except Exception as exc:
            _add_check("mcp", False, "error", str(exc))

    # 5. Skills frontmatter check
    skills_dir = home / "skills"
    if not skills_dir.is_dir():
        _add_check("skills", True, "warn", f"Skills directory not found: {skills_dir}")
    else:
        bad_skills: list[str] = []
        valid_count = 0
        for child in sorted(skills_dir.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            skill_md = child / "SKILL.md"
            if not skill_md.is_file():
                bad_skills.append(f"{child.name}: missing SKILL.md")
                continue
            try:
                _parse_skill_markdown(
                    skill_md.read_text(encoding="utf-8"), source_label=str(skill_md)
                )
                valid_count += 1
            except Exception as exc:
                bad_skills.append(f"{child.name}: {exc}")
        if bad_skills:
            _add_check("skills", False, "error", "; ".join(bad_skills))
        else:
            _add_check("skills", True, "ok", f"{valid_count} valid skill(s)")

    # 6. Active pet & theme checks
    try:
        if store is None:
            store = StateStore(db_path)
        asset_mgr = AssetManager(home, store, cfg)
        ui = asset_mgr.get_ui_config()

        pet_found = asset_mgr.get_pet(ui.active_pet)
        if pet_found is None:
            _add_check("pet", False, "error", f"Active pet {ui.active_pet!r} not found or invalid")
        else:
            asset_mgr.validate_pet_dir(pet_found[1])
            _add_check("pet", True, "ok", f"Active pet {ui.active_pet!r} valid")

        theme_found = asset_mgr.get_theme(ui.active_theme)
        if theme_found is None:
            _add_check(
                "theme", False, "error", f"Active theme {ui.active_theme!r} not found or invalid"
            )
        else:
            asset_mgr.validate_theme_dir(theme_found[1])
            asset_mgr.get_theme_css(ui.active_theme)
            _add_check("theme", True, "ok", f"Active theme {ui.active_theme!r} valid")
    except Exception as exc:
        _add_check("assets", False, "error", str(exc))

    # 7. Voice provider check
    vs = _voice_status_dict(cfg)
    voice_issues: list[str] = []
    if cfg.voice_stt_provider in {"openai_compat", "dashscope"} and not vs["stt"]["configured"]:
        voice_issues.append(f"STT {cfg.voice_stt_provider} missing base_url")
    if cfg.voice_tts_provider in {"openai_compat", "dashscope"} and not vs["tts"]["configured"]:
        voice_issues.append(f"TTS {cfg.voice_tts_provider} missing base_url")
    if cfg.voice_tts_provider == "edge_tts" and not vs["tts"]["edge_tts_installed"]:
        voice_issues.append('TTS edge_tts selected but edge-tts not installed (pip install "gwa[voice]")')
    if voice_issues:
        _add_check("voice", False, "error", "; ".join(voice_issues))
    else:
        _add_check(
            "voice",
            True,
            "ok",
            f"stt={cfg.voice_stt_provider}, tts={cfg.voice_tts_provider}",
        )

    # 8. Web search provider check
    ws = get_search_status(cfg)
    if not ws["ready"]:
        _add_check("search", False, "error", ws["issue"] or "Web search not ready")
    elif ws["issue"]:
        _add_check("search", True, "warn", ws["issue"])
    else:
        order_str = " -> ".join(ws["effective_order"]) or "none"
        proxy_note = ", proxy=set" if ws["proxy_configured"] else ""
        _add_check(
            "search",
            True,
            "ok",
            f"provider={ws['provider']} (order: {order_str}{proxy_note})",
        )

    healthy = all(bool(c["ok"]) for c in checks)
    lines = [f"[{'OK' if c['ok'] else 'ERR'}] {c['name']}: {c['detail']}" for c in checks]
    lines.append(f"Overall: {'healthy' if healthy else 'unhealthy'}")
    _emit_ok(
        "doctor",
        {"healthy": healthy, "checks": checks},
        as_json,
        message="\n".join(lines),
        exit_code=0 if healthy else 1,
    )


# ---------------------------------------------------------------------------
# MCP group
# ---------------------------------------------------------------------------


@click.group("mcp")
def mcp_group() -> None:
    """Manage external MCP servers declared in mcp.json."""


@mcp_group.command("list")
@_agent_home_option
@_json_option
def mcp_list_cmd(agent_home: Path | None, as_json: bool) -> None:
    """List configured MCP servers (and live statuses if daemon is running)."""
    cfg = _load_cfg_safe("mcp.list", agent_home, as_json)
    home = cfg.agent_home.expanduser()
    from gwa.tools.registry import ToolRegistry

    mgr = MCPManager(home / "mcp.json", ToolRegistry(), max_output_bytes=cfg.mcp_max_output_bytes)
    try:
        configs = mgr.load_configs()
    except ValueError as exc:
        _emit_error("mcp.list", "INVALID_SCHEMA", str(exc), as_json, exit_code=2)

    reachable, status_code, remote = _fetch_daemon_json(cfg, "GET", "/api/mcp/servers")
    live_map: dict[str, dict[str, Any]] = {}
    if reachable and status_code == 200 and remote is not None:
        for srv in remote.get("servers") or []:
            if isinstance(srv, dict) and "name" in srv:
                live_map[str(srv["name"])] = srv

    servers: list[dict[str, Any]] = []
    for name, scfg in sorted(configs.items()):
        live = live_map.get(name)
        servers.append(
            {
                "name": name,
                "transport": scfg.transport,
                "enabled": scfg.enabled,
                "state": live.get("state") if live else ("disabled" if not scfg.enabled else "disconnected"),
                "tools": live.get("tools", []) if live else [],
                "last_error": live.get("last_error") if live else None,
                "config": scfg.to_dict(),
            }
        )

    lines = [
        f"{s['name']} ({s['transport']}) enabled={s['enabled']} state={s['state']}"
        for s in servers
    ] or ["(no MCP servers configured)"]
    _emit_ok("mcp.list", {"servers": servers, "daemon_reachable": reachable}, as_json, message="\n".join(lines))


@mcp_group.command("add")
@click.argument("name")
@click.argument("extra_args", nargs=-1)
@_agent_home_option
@click.option("--transport", default="stdio", show_default=True, help="stdio, http, streamable_http, or sse.")
@click.option("--command", "cmd_bin", default=None, help="Executable for stdio transport.")
@click.option("--args", "args_opt", multiple=True, help="Command arguments (repeatable or JSON list).")
@click.option("--env", "env_opt", multiple=True, help="Environment variable KEY=VALUE (supports ${ENV_VAR}).")
@click.option("--cwd", default=None, help="Working directory for stdio server.")
@click.option("--url", default=None, help="Endpoint URL for http/streamable_http/sse transport.")
@click.option("--header", "header_opt", multiple=True, help="HTTP header KEY=VALUE (supports ${ENV_VAR}).")
@click.option("--disabled", is_flag=True, default=False, help="Register server initially disabled.")
@click.option("--startup-timeout", default=15.0, type=float, show_default=True)
@click.option("--call-timeout", default=30.0, type=float, show_default=True)
@_json_option
def mcp_add_cmd(
    name: str,
    extra_args: tuple[str, ...],
    agent_home: Path | None,
    transport: str,
    cmd_bin: str | None,
    args_opt: tuple[str, ...],
    env_opt: tuple[str, ...],
    cwd: str | None,
    url: str | None,
    header_opt: tuple[str, ...],
    disabled: bool,
    startup_timeout: float,
    call_timeout: float,
    as_json: bool,
) -> None:
    """Add or update an MCP server in mcp.json."""
    cfg = _load_cfg_safe("mcp.add", agent_home, as_json)
    try:
        validate_server_name(name)
    except ValueError as exc:
        _emit_error("mcp.add", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)

    parsed_args = _parse_mcp_args(args_opt, extra_args, "mcp.add", as_json)
    parsed_env = _parse_kv_pairs(env_opt, "--env", "mcp.add", as_json)
    parsed_headers = _parse_kv_pairs(header_opt, "--header", "mcp.add", as_json)

    server_cfg = MCPServerConfig(
        transport=transport,
        command=cmd_bin,
        args=parsed_args,
        env=parsed_env,
        cwd=cwd,
        url=url,
        headers=parsed_headers,
        enabled=not disabled,
        startup_timeout_sec=startup_timeout,
        call_timeout_sec=call_timeout,
    )
    home = cfg.agent_home.expanduser()
    from gwa.tools.registry import ToolRegistry

    mgr = MCPManager(home / "mcp.json", ToolRegistry(), max_output_bytes=cfg.mcp_max_output_bytes)
    try:
        saved = mgr.save_server(name, server_cfg)
    except ValueError as exc:
        _emit_error("mcp.add", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)

    synced = _notify_daemon(cfg, "POST", "/api/mcp/reload")
    _emit_ok(
        "mcp.add",
        {"name": name, "config": saved.to_dict(), "daemon_synced": synced},
        as_json,
        message=f"Saved MCP server '{name}' (daemon_synced={synced})",
    )


@mcp_group.command("remove")
@click.argument("name")
@_agent_home_option
@_json_option
def mcp_remove_cmd(name: str, agent_home: Path | None, as_json: bool) -> None:
    """Remove an MCP server from mcp.json."""
    cfg = _load_cfg_safe("mcp.remove", agent_home, as_json)
    home = cfg.agent_home.expanduser()
    from gwa.tools.registry import ToolRegistry

    mgr = MCPManager(home / "mcp.json", ToolRegistry(), max_output_bytes=cfg.mcp_max_output_bytes)
    removed = mgr.remove_server(name)
    if not removed:
        _emit_error("mcp.remove", "NOT_FOUND", f"MCP server not found: {name}", as_json, exit_code=1)
    synced = _notify_daemon(cfg, "POST", "/api/mcp/reload")
    _emit_ok(
        "mcp.remove",
        {"name": name, "removed": True, "daemon_synced": synced},
        as_json,
        message=f"Removed MCP server '{name}' (daemon_synced={synced})",
    )


@mcp_group.command("enable")
@click.argument("name")
@_agent_home_option
@_json_option
def mcp_enable_cmd(name: str, agent_home: Path | None, as_json: bool) -> None:
    """Enable a configured MCP server in mcp.json."""
    cfg = _load_cfg_safe("mcp.enable", agent_home, as_json)
    home = cfg.agent_home.expanduser()
    from gwa.tools.registry import ToolRegistry

    mgr = MCPManager(home / "mcp.json", ToolRegistry(), max_output_bytes=cfg.mcp_max_output_bytes)
    if not mgr.set_enabled(name, True):
        _emit_error("mcp.enable", "NOT_FOUND", f"MCP server not found: {name}", as_json, exit_code=1)
    synced = _notify_daemon(cfg, "POST", "/api/mcp/reload")
    _emit_ok(
        "mcp.enable",
        {"name": name, "enabled": True, "daemon_synced": synced},
        as_json,
        message=f"Enabled MCP server '{name}' (daemon_synced={synced})",
    )


@mcp_group.command("disable")
@click.argument("name")
@_agent_home_option
@_json_option
def mcp_disable_cmd(name: str, agent_home: Path | None, as_json: bool) -> None:
    """Disable a configured MCP server in mcp.json."""
    cfg = _load_cfg_safe("mcp.disable", agent_home, as_json)
    home = cfg.agent_home.expanduser()
    from gwa.tools.registry import ToolRegistry

    mgr = MCPManager(home / "mcp.json", ToolRegistry(), max_output_bytes=cfg.mcp_max_output_bytes)
    if not mgr.set_enabled(name, False):
        _emit_error("mcp.disable", "NOT_FOUND", f"MCP server not found: {name}", as_json, exit_code=1)
    synced = _notify_daemon(cfg, "POST", "/api/mcp/reload")
    _emit_ok(
        "mcp.disable",
        {"name": name, "enabled": False, "daemon_synced": synced},
        as_json,
        message=f"Disabled MCP server '{name}' (daemon_synced={synced})",
    )


@mcp_group.command("test")
@click.argument("name")
@_agent_home_option
@_json_option
def mcp_test_cmd(name: str, agent_home: Path | None, as_json: bool) -> None:
    """Probe connectivity and list tools from a single configured MCP server."""
    cfg = _load_cfg_safe("mcp.test", agent_home, as_json)
    home = cfg.agent_home.expanduser()
    from gwa.tools.registry import ToolRegistry

    mgr = MCPManager(home / "mcp.json", ToolRegistry(), max_output_bytes=cfg.mcp_max_output_bytes)
    status = asyncio.run(mgr.test_server(name))
    ok = status.state == "connected"
    if ok:
        _emit_ok(
            "mcp.test",
            status.to_dict(),
            as_json,
            message=f"MCP server '{name}' connected ({len(status.tools)} tools)",
        )
    else:
        _emit_error(
            "mcp.test",
            "MCP_TEST_FAILED",
            status.last_error or f"MCP server '{name}' state={status.state}",
            as_json,
            exit_code=1,
        )


@mcp_group.command("reload")
@_agent_home_option
@_json_option
def mcp_reload_cmd(agent_home: Path | None, as_json: bool) -> None:
    """Reload MCP servers on the running local daemon."""
    cfg = _load_cfg_safe("mcp.reload", agent_home, as_json)
    reachable, status_code, body = _fetch_daemon_json(cfg, "POST", "/api/mcp/reload", timeout=15.0)
    if reachable and status_code == 200 and body is not None:
        servers = body.get("servers") or []
        _emit_ok(
            "mcp.reload",
            {"daemon_synced": True, "servers": servers},
            as_json,
            message=f"Reloaded {len(servers)} MCP server(s) on daemon.",
        )
    elif reachable:
        _emit_error(
            "mcp.reload",
            "DAEMON_ERROR",
            f"Daemon returned HTTP {status_code}: {body}",
            as_json,
            exit_code=1,
        )
    else:
        _emit_ok(
            "mcp.reload",
            {"daemon_synced": False, "servers": []},
            as_json,
            message="Daemon is not reachable; changes will take effect on next start.",
        )


# ---------------------------------------------------------------------------
# Skill group
# ---------------------------------------------------------------------------


@click.group("skill")
def skill_group() -> None:
    """Manage SKILL.md progressive-disclosure skills."""


def _serialize_skill_info(info: Any) -> dict[str, Any]:
    return {
        "name": info.name,
        "description": info.description,
        "enabled": info.enabled,
        "path": str(info.path),
        "resources": list(info.resources),
        "tags": list(info.tags),
        "version": info.version,
    }


@skill_group.command("list")
@_agent_home_option
@click.option("--enabled-only", is_flag=True, default=False, help="Show only enabled skills.")
@_json_option
def skill_list_cmd(agent_home: Path | None, enabled_only: bool, as_json: bool) -> None:
    """List installed SKILL.md skills."""
    cfg = _load_cfg_safe("skill.list", agent_home, as_json)
    mgr = SkillManager(cfg.agent_home.expanduser() / "skills")
    skills = [_serialize_skill_info(s) for s in mgr.list_skills(enabled_only=enabled_only)]
    lines = [
        f"{s['name']} [{'on' if s['enabled'] else 'off'}] - {s['description']}"
        for s in skills
    ] or ["(no skills installed)"]
    _emit_ok("skill.list", {"skills": skills}, as_json, message="\n".join(lines))


@skill_group.command("install")
@click.argument("source", type=click.Path(path_type=Path))
@_agent_home_option
@_json_option
def skill_install_cmd(source: Path, agent_home: Path | None, as_json: bool) -> None:
    """Install a skill from a directory, .md file, or .zip archive."""
    cfg = _load_cfg_safe("skill.install", agent_home, as_json)
    mgr = SkillManager(cfg.agent_home.expanduser() / "skills")
    try:
        info = mgr.install(source)
    except ValueError as exc:
        _emit_error("skill.install", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    except FileNotFoundError as exc:
        _emit_error("skill.install", "NOT_FOUND", str(exc), as_json, exit_code=2)
    except Exception as exc:
        _emit_error("skill.install", "INSTALL_FAILED", str(exc), as_json, exit_code=1)

    synced = _notify_daemon(cfg, "POST", f"/api/skills/{info.name}/enable") if info.enabled else False
    data = _serialize_skill_info(info)
    data["daemon_synced"] = synced
    _emit_ok("skill.install", data, as_json, message=f"Installed skill '{info.name}'")


@skill_group.command("remove")
@click.argument("name")
@_agent_home_option
@_json_option
def skill_remove_cmd(name: str, agent_home: Path | None, as_json: bool) -> None:
    """Remove an installed skill by name."""
    cfg = _load_cfg_safe("skill.remove", agent_home, as_json)
    mgr = SkillManager(cfg.agent_home.expanduser() / "skills")
    try:
        removed = mgr.remove(name)
    except ValueError as exc:
        _emit_error("skill.remove", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    if not removed:
        _emit_error("skill.remove", "NOT_FOUND", f"Skill not found: {name}", as_json, exit_code=1)
    _emit_ok("skill.remove", {"name": name, "removed": True}, as_json, message=f"Removed skill '{name}'")


@skill_group.command("enable")
@click.argument("name")
@_agent_home_option
@_json_option
def skill_enable_cmd(name: str, agent_home: Path | None, as_json: bool) -> None:
    """Enable an installed skill."""
    cfg = _load_cfg_safe("skill.enable", agent_home, as_json)
    mgr = SkillManager(cfg.agent_home.expanduser() / "skills")
    try:
        info = mgr.set_enabled(name, True)
    except FileNotFoundError as exc:
        _emit_error("skill.enable", "NOT_FOUND", str(exc), as_json, exit_code=1)
    synced = _notify_daemon(cfg, "POST", f"/api/skills/{info.name}/enable")
    data = _serialize_skill_info(info)
    data["daemon_synced"] = synced
    _emit_ok("skill.enable", data, as_json, message=f"Enabled skill '{info.name}'")


@skill_group.command("disable")
@click.argument("name")
@_agent_home_option
@_json_option
def skill_disable_cmd(name: str, agent_home: Path | None, as_json: bool) -> None:
    """Disable an installed skill."""
    cfg = _load_cfg_safe("skill.disable", agent_home, as_json)
    mgr = SkillManager(cfg.agent_home.expanduser() / "skills")
    try:
        info = mgr.set_enabled(name, False)
    except FileNotFoundError as exc:
        _emit_error("skill.disable", "NOT_FOUND", str(exc), as_json, exit_code=1)
    synced = _notify_daemon(cfg, "POST", f"/api/skills/{info.name}/disable")
    data = _serialize_skill_info(info)
    data["daemon_synced"] = synced
    _emit_ok("skill.disable", data, as_json, message=f"Disabled skill '{info.name}'")


@skill_group.command("show")
@click.argument("name")
@_agent_home_option
@click.option("--resource", default=None, help="Optional relative resource path inside the skill.")
@_json_option
def skill_show_cmd(name: str, agent_home: Path | None, resource: str | None, as_json: bool) -> None:
    """Display a skill's SKILL.md body or a bundled resource file."""
    cfg = _load_cfg_safe("skill.show", agent_home, as_json)
    mgr = SkillManager(cfg.agent_home.expanduser() / "skills")
    try:
        content, resources = mgr.read_skill(name, resource=resource)
    except FileNotFoundError as exc:
        _emit_error("skill.show", "NOT_FOUND", str(exc), as_json, exit_code=1)
    except ValueError as exc:
        _emit_error("skill.show", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    _emit_ok(
        "skill.show",
        {"name": name, "resource": resource, "content": content, "resources": resources},
        as_json,
        message=content,
    )


# ---------------------------------------------------------------------------
# Permissions & approvals group
# ---------------------------------------------------------------------------


@click.group("perm")
def perm_group() -> None:
    """Manage tool permission rules and approval queue."""


def _make_perm_engine(cfg: GWAConfig) -> tuple[PermissionEngine, StateStore]:
    home = cfg.agent_home.expanduser()
    store = _open_store(home / "state.db")
    engine = PermissionEngine(
        home / "permissions.toml",
        store,
        home / "workspace",
        approval_timeout_sec=cfg.approval_timeout_sec,
    )
    return engine, store


@perm_group.command("list")
@_agent_home_option
@_json_option
def perm_list_cmd(agent_home: Path | None, as_json: bool) -> None:
    """List default policies and declarative rules from permissions.toml."""
    cfg = _load_cfg_safe("perm.list", agent_home, as_json)
    try:
        engine, _ = _make_perm_engine(cfg)
    except Exception as exc:
        _emit_error("perm.list", "INVALID_SCHEMA", str(exc), as_json, exit_code=2)
    data = engine.to_dict()
    lines = [f"Defaults: {data['defaults']}"]
    for r in data["rules"]:
        lines.append(f"  - {r['id']}: channel={r['channel']} tool={r['tool']} effect={r['effect']}")
    _emit_ok("perm.list", data, as_json, message="\n".join(lines))


@perm_group.command("defaults")
@_agent_home_option
@click.option("--chat", default=None, help="Default effect for chat channel (allow|ask|deny).")
@click.option("--autonomous", default=None, help="Default effect for autonomous channel (allow|ask|deny).")
@_json_option
def perm_defaults_cmd(
    agent_home: Path | None,
    chat: str | None,
    autonomous: str | None,
    as_json: bool,
) -> None:
    """Show or update default fallback effects in permissions.toml."""
    cfg = _load_cfg_safe("perm.defaults", agent_home, as_json)
    if chat is not None and chat not in VALID_EFFECTS:
        _emit_error(
            "perm.defaults",
            "INVALID_ARGUMENT",
            f"Invalid --chat effect {chat!r} (expected one of {sorted(VALID_EFFECTS)})",
            as_json,
            exit_code=2,
        )
    if autonomous is not None and autonomous not in VALID_EFFECTS:
        _emit_error(
            "perm.defaults",
            "INVALID_ARGUMENT",
            f"Invalid --autonomous effect {autonomous!r} (expected one of {sorted(VALID_EFFECTS)})",
            as_json,
            exit_code=2,
        )
    engine, _ = _make_perm_engine(cfg)
    try:
        defaults = engine.set_defaults(chat=chat, autonomous=autonomous)
    except ValueError as exc:
        _emit_error("perm.defaults", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    synced = (
        _notify_daemon(cfg, "POST", "/api/permissions/reload")
        if (chat is not None or autonomous is not None)
        else False
    )
    _emit_ok(
        "perm.defaults",
        {"defaults": defaults, "daemon_synced": synced},
        as_json,
        message=f"Defaults: {defaults} (daemon_synced={synced})",
    )


@perm_group.command("add-rule")
@_agent_home_option
@click.option("--id", "rule_id", required=True, help="Unique rule identifier.")
@click.option("--channel", default="*", show_default=True, help="*, chat, or autonomous.")
@click.option("--tool", "tools", multiple=True, required=True, help="Tool name or glob (repeatable).")
@click.option("--effect", required=True, help="allow, ask, or deny.")
@click.option("--reason", default="", help="Optional human-readable reason.")
@click.option("--path-prefix", default=None, help="Match resolved relative workspace path prefix.")
@click.option("--domain-allow", multiple=True, help="Allowed URL hostname (repeatable).")
@click.option("--domain-deny", multiple=True, help="Denied URL hostname (repeatable).")
@click.option("--command-prefix", multiple=True, help="Matched shell command prefix (repeatable).")
@click.option("--command-regex", default=None, help="Matched shell command regex.")
@_json_option
def perm_add_rule_cmd(
    agent_home: Path | None,
    rule_id: str,
    channel: str,
    tools: tuple[str, ...],
    effect: str,
    reason: str,
    path_prefix: str | None,
    domain_allow: tuple[str, ...],
    domain_deny: tuple[str, ...],
    command_prefix: tuple[str, ...],
    command_regex: str | None,
    as_json: bool,
) -> None:
    """Append a declarative permission rule to permissions.toml."""
    cfg = _load_cfg_safe("perm.add-rule", agent_home, as_json)
    tool_val: str | list[str] = tools[0] if len(tools) == 1 else list(tools)
    try:
        rule = PermissionRule(
            id=rule_id,
            channel=channel,
            tool=tool_val,
            effect=effect,
            reason=reason,
            path_prefix=path_prefix,
            domain_allowlist=list(domain_allow) if domain_allow else None,
            domain_denylist=list(domain_deny) if domain_deny else None,
            command_prefix=list(command_prefix) if command_prefix else None,
            command_regex=command_regex,
        )
        engine, _ = _make_perm_engine(cfg)
        saved = engine.add_rule(rule)
    except ValueError as exc:
        _emit_error("perm.add-rule", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)

    synced = _notify_daemon(cfg, "POST", "/api/permissions/reload")
    data = saved.to_dict()
    data["daemon_synced"] = synced
    _emit_ok(
        "perm.add-rule",
        data,
        as_json,
        message=f"Added rule '{saved.id}' (daemon_synced={synced})",
    )


@perm_group.command("remove-rule")
@click.argument("rule_id")
@_agent_home_option
@_json_option
def perm_remove_rule_cmd(rule_id: str, agent_home: Path | None, as_json: bool) -> None:
    """Remove a permission rule by ID from permissions.toml."""
    cfg = _load_cfg_safe("perm.remove-rule", agent_home, as_json)
    engine, _ = _make_perm_engine(cfg)
    removed = engine.remove_rule(rule_id)
    if not removed:
        _emit_error("perm.remove-rule", "NOT_FOUND", f"Rule not found: {rule_id}", as_json, exit_code=1)
    synced = _notify_daemon(cfg, "POST", "/api/permissions/reload")
    _emit_ok(
        "perm.remove-rule",
        {"id": rule_id, "removed": True, "daemon_synced": synced},
        as_json,
        message=f"Removed rule '{rule_id}' (daemon_synced={synced})",
    )


@perm_group.command("test")
@_agent_home_option
@click.option("--channel", required=True, help="Channel to evaluate (chat or autonomous).")
@click.option("--tool", required=True, help="Tool name to evaluate.")
@click.option("--args", "args_json", default="{}", show_default=True, help="JSON object of tool arguments.")
@_json_option
def perm_test_cmd(
    agent_home: Path | None,
    channel: str,
    tool: str,
    args_json: str,
    as_json: bool,
) -> None:
    """Dry-run permission rule evaluation for a hypothetical tool call."""
    cfg = _load_cfg_safe("perm.test", agent_home, as_json)
    if channel not in {"chat", "autonomous"}:
        _emit_error(
            "perm.test",
            "INVALID_ARGUMENT",
            f"Invalid --channel {channel!r} (expected 'chat' or 'autonomous')",
            as_json,
            exit_code=2,
        )
    try:
        parsed_args = json.loads(args_json)
    except json.JSONDecodeError as exc:
        _emit_error("perm.test", "INVALID_ARGUMENT", f"Invalid --args JSON: {exc}", as_json, exit_code=2)
    if not isinstance(parsed_args, dict):
        _emit_error(
            "perm.test",
            "INVALID_ARGUMENT",
            "--args must be a JSON object.",
            as_json,
            exit_code=2,
        )

    engine, _ = _make_perm_engine(cfg)
    spec = ToolSpec(
        name=tool,
        description="",
        parameters={},
        handler=lambda **_: ToolResult(True, "", ""),
    )
    ch: Literal["chat", "autonomous"] = "chat" if channel == "chat" else "autonomous"
    decision = engine.evaluate(spec, parsed_args, ToolContext(channel=ch))
    data = {
        "channel": ch,
        "tool": tool,
        "effect": decision.effect,
        "rule_id": decision.rule_id,
        "reason": decision.reason,
    }
    _emit_ok(
        "perm.test",
        data,
        as_json,
        message=f"{ch}:{tool} -> {decision.effect} (rule={decision.rule_id}, reason={decision.reason})",
    )


@perm_group.command("approvals")
@_agent_home_option
@click.option("--status", default=None, help="Filter by pending, approved, denied, or expired.")
@click.option("--limit", default=50, type=int, show_default=True)
@_json_option
def perm_approvals_cmd(
    agent_home: Path | None,
    status: str | None,
    limit: int,
    as_json: bool,
) -> None:
    """List approval requests from SQLite state.db."""
    cfg = _load_cfg_safe("perm.approvals", agent_home, as_json)
    _, store = _make_perm_engine(cfg)
    try:
        items = [asdict(a) for a in store.list_approvals(status=status, limit=limit)]
    except ValueError as exc:
        _emit_error("perm.approvals", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    lines = [
        f"{a['id']} [{a['status']}] {a['channel']}:{a['tool_name']} args={a['args_json']}"
        for a in items
    ] or ["(no approvals)"]
    _emit_ok("perm.approvals", {"approvals": items}, as_json, message="\n".join(lines))


def _resolve_approval_cli(
    command: str,
    approval_id: str,
    decision: Literal["approve", "deny"],
    remember: str,
    resolved_by: str,
    agent_home: Path | None,
    as_json: bool,
) -> None:
    cfg = _load_cfg_safe(command, agent_home, as_json)
    if remember not in VALID_REMEMBER_SCOPES:
        _emit_error(
            command,
            "INVALID_ARGUMENT",
            f"Invalid --remember scope {remember!r} (expected one of {sorted(VALID_REMEMBER_SCOPES)})",
            as_json,
            exit_code=2,
        )

    # Prefer live daemon so in-memory chat waiters wake immediately.
    reachable, status_code, body = _fetch_daemon_json(
        cfg,
        "POST",
        f"/api/approvals/{approval_id}/resolve",
        payload={"decision": decision, "remember": remember, "resolved_by": resolved_by},
    )
    if reachable and status_code == 200 and body is not None:
        data = dict(body)
        data["daemon_synced"] = True
        _emit_ok(command, data, as_json, message=f"{approval_id}: {data.get('status')} (daemon_synced=True)")
        return
    if reachable and status_code == 404:
        _emit_error(command, "NOT_FOUND", f"Approval not found: {approval_id}", as_json, exit_code=1)

    engine, _ = _make_perm_engine(cfg)
    rem: Literal["once", "session", "rule"] = (
        "rule" if remember == "rule" else "session" if remember == "session" else "once"
    )
    try:
        updated = engine.resolve_approval(
            approval_id,
            decision=decision,
            remember=rem,
            resolved_by=resolved_by,
        )
    except ValueError as exc:
        _emit_error(command, "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    if updated is None:
        _emit_error(command, "NOT_FOUND", f"Approval not found: {approval_id}", as_json, exit_code=1)
    data = asdict(updated)
    data["daemon_synced"] = False
    _emit_ok(command, data, as_json, message=f"{approval_id}: {updated.status} (daemon_synced=False)")


@perm_group.command("approve")
@click.argument("approval_id")
@_agent_home_option
@click.option("--remember", default="once", show_default=True, help="once, session, or rule.")
@click.option("--resolved-by", default="cli", show_default=True)
@_json_option
def perm_approve_cmd(
    approval_id: str,
    agent_home: Path | None,
    remember: str,
    resolved_by: str,
    as_json: bool,
) -> None:
    """Approve a pending permission request."""
    _resolve_approval_cli(
        "perm.approve", approval_id, "approve", remember, resolved_by, agent_home, as_json
    )


@perm_group.command("deny")
@click.argument("approval_id")
@_agent_home_option
@click.option("--resolved-by", default="cli", show_default=True)
@_json_option
def perm_deny_cmd(
    approval_id: str,
    agent_home: Path | None,
    resolved_by: str,
    as_json: bool,
) -> None:
    """Deny a pending permission request."""
    _resolve_approval_cli(
        "perm.deny", approval_id, "deny", "once", resolved_by, agent_home, as_json
    )


# ---------------------------------------------------------------------------
# Pet group
# ---------------------------------------------------------------------------


@click.group("pet")
def pet_group() -> None:
    """Manage declarative desktop pet animation packs."""


def _make_asset_manager(cfg: GWAConfig) -> AssetManager:
    home = cfg.agent_home.expanduser()
    store = _open_store(home / "state.db")
    return AssetManager(home, store, cfg)


@pet_group.command("list")
@_agent_home_option
@_json_option
def pet_list_cmd(agent_home: Path | None, as_json: bool) -> None:
    """List built-in and installed pet packs."""
    cfg = _load_cfg_safe("pet.list", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    ui = mgr.get_ui_config()
    pets = [p.to_dict() for p in mgr.list_pets()]
    lines = [
        f"{'* ' if p['id'] == ui.active_pet else '  '}{p['id']} ({p['name']}) builtin={p['builtin']}"
        for p in pets
    ]
    _emit_ok(
        "pet.list",
        {"active_pet": ui.active_pet, "pets": pets},
        as_json,
        message="\n".join(lines),
    )


@pet_group.command("validate")
@click.argument("source", type=click.Path(path_type=Path))
@_agent_home_option
@_json_option
def pet_validate_cmd(source: Path, agent_home: Path | None, as_json: bool) -> None:
    """Validate a pet pack directory manifest and asset paths."""
    cfg = _load_cfg_safe("pet.validate", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        manifest = mgr.validate_pet_dir(source)
    except ValueError as exc:
        _emit_error("pet.validate", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    _emit_ok("pet.validate", manifest.to_dict(), as_json, message=f"Valid pet pack: {manifest.id}")


@pet_group.command("install")
@click.argument("source", type=click.Path(path_type=Path))
@_agent_home_option
@_json_option
def pet_install_cmd(source: Path, agent_home: Path | None, as_json: bool) -> None:
    """Validate and install a pet pack into $AGENT_HOME/pets/."""
    cfg = _load_cfg_safe("pet.install", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        manifest = mgr.install_pet(source)
    except ValueError as exc:
        _emit_error("pet.install", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    _emit_ok("pet.install", manifest.to_dict(), as_json, message=f"Installed pet pack '{manifest.id}'")


@pet_group.command("install-preset")
@click.argument("preset_id")
@click.option(
    "--from-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Offline import from a local preset repository directory (e.g., cloned dsh-pet).",
)
@click.option(
    "--set",
    "activate",
    is_flag=True,
    default=False,
    help="Activate the installed preset immediately and notify any running daemon.",
)
@_agent_home_option
@_json_option
def pet_install_preset_cmd(
    preset_id: str,
    from_dir: Path | None,
    activate: bool,
    agent_home: Path | None,
    as_json: bool,
) -> None:
    """Install a curated pet animation preset (e.g., dsh-whale) into $AGENT_HOME/pets/."""
    cfg = _load_cfg_safe("pet.install-preset", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        pet, ui = install_pet_preset(
            mgr,
            preset_id,
            from_dir=from_dir,
            activate=activate,
        )
    except ValueError as exc:
        _emit_error("pet.install-preset", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    except PresetFetchError as exc:
        _emit_error("pet.install-preset", "PRESET_FETCH_FAILED", str(exc), as_json, exit_code=1)

    synced = False
    if activate:
        synced = _notify_daemon(cfg, "PUT", "/api/ui/config", {"active_pet": pet.id})
    data = {
        "installed": True,
        "pet": pet.to_dict(),
        "ui": ui.to_dict(),
        "daemon_synced": synced,
    }
    msg = (
        f"Installed preset '{pet.id}' (active={ui.active_pet}, daemon_synced={synced})"
        if activate
        else f"Installed preset '{pet.id}'"
    )
    _emit_ok("pet.install-preset", data, as_json, message=msg)


@pet_group.command("set")
@click.argument("pet_id")
@_agent_home_option
@_json_option
def pet_set_cmd(pet_id: str, agent_home: Path | None, as_json: bool) -> None:
    """Set the active pet pack and notify the running daemon if reachable."""
    cfg = _load_cfg_safe("pet.set", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        ui = mgr.update_ui_config(active_pet=pet_id)
    except ValueError as exc:
        _emit_error("pet.set", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    synced = _notify_daemon(cfg, "PUT", "/api/ui/config", {"active_pet": pet_id})
    data = ui.to_dict()
    data["daemon_synced"] = synced
    _emit_ok("pet.set", data, as_json, message=f"Active pet set to '{ui.active_pet}' (daemon_synced={synced})")


@pet_group.command("remove")
@click.argument("pet_id")
@_agent_home_option
@_json_option
def pet_remove_cmd(pet_id: str, agent_home: Path | None, as_json: bool) -> None:
    """Remove a user-installed pet pack."""
    cfg = _load_cfg_safe("pet.remove", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        removed = mgr.remove_pet(pet_id)
    except ValueError as exc:
        _emit_error("pet.remove", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    if not removed:
        _emit_error("pet.remove", "NOT_FOUND", f"Pet pack not found: {pet_id}", as_json, exit_code=1)
    _emit_ok("pet.remove", {"id": pet_id, "removed": True}, as_json, message=f"Removed pet pack '{pet_id}'")


# ---------------------------------------------------------------------------
# Theme group
# ---------------------------------------------------------------------------


@click.group("theme")
def theme_group() -> None:
    """Manage declarative CSS theme packs."""


@theme_group.command("list")
@_agent_home_option
@_json_option
def theme_list_cmd(agent_home: Path | None, as_json: bool) -> None:
    """List built-in and installed theme packs."""
    cfg = _load_cfg_safe("theme.list", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    ui = mgr.get_ui_config()
    themes = [t.to_dict() for t in mgr.list_themes()]
    lines = [
        f"{'* ' if t['id'] == ui.active_theme else '  '}{t['id']} ({t['name']}, {t['mode']}) builtin={t['builtin']}"
        for t in themes
    ]
    _emit_ok(
        "theme.list",
        {"active_theme": ui.active_theme, "themes": themes},
        as_json,
        message="\n".join(lines),
    )


@theme_group.command("validate")
@click.argument("source", type=click.Path(path_type=Path))
@_agent_home_option
@_json_option
def theme_validate_cmd(source: Path, agent_home: Path | None, as_json: bool) -> None:
    """Validate a theme pack directory manifest and stylesheet."""
    cfg = _load_cfg_safe("theme.validate", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        manifest = mgr.validate_theme_dir(source)
    except ValueError as exc:
        _emit_error("theme.validate", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    _emit_ok("theme.validate", manifest.to_dict(), as_json, message=f"Valid theme pack: {manifest.id}")


@theme_group.command("install")
@click.argument("source", type=click.Path(path_type=Path))
@_agent_home_option
@_json_option
def theme_install_cmd(source: Path, agent_home: Path | None, as_json: bool) -> None:
    """Validate and install a theme pack into $AGENT_HOME/themes/."""
    cfg = _load_cfg_safe("theme.install", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        manifest = mgr.install_theme(source)
    except ValueError as exc:
        _emit_error("theme.install", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    _emit_ok("theme.install", manifest.to_dict(), as_json, message=f"Installed theme pack '{manifest.id}'")


@theme_group.command("set")
@click.argument("theme_id")
@_agent_home_option
@_json_option
def theme_set_cmd(theme_id: str, agent_home: Path | None, as_json: bool) -> None:
    """Set the active theme pack and notify the running daemon if reachable."""
    cfg = _load_cfg_safe("theme.set", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        ui = mgr.update_ui_config(active_theme=theme_id)
    except ValueError as exc:
        _emit_error("theme.set", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    synced = _notify_daemon(cfg, "PUT", "/api/ui/config", {"active_theme": theme_id})
    data = ui.to_dict()
    data["daemon_synced"] = synced
    _emit_ok(
        "theme.set",
        data,
        as_json,
        message=f"Active theme set to '{ui.active_theme}' (daemon_synced={synced})",
    )


@theme_group.command("remove")
@click.argument("theme_id")
@_agent_home_option
@_json_option
def theme_remove_cmd(theme_id: str, agent_home: Path | None, as_json: bool) -> None:
    """Remove a user-installed theme pack."""
    cfg = _load_cfg_safe("theme.remove", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        removed = mgr.remove_theme(theme_id)
    except ValueError as exc:
        _emit_error("theme.remove", "INVALID_ARGUMENT", str(exc), as_json, exit_code=2)
    if not removed:
        _emit_error("theme.remove", "NOT_FOUND", f"Theme pack not found: {theme_id}", as_json, exit_code=1)
    _emit_ok("theme.remove", {"id": theme_id, "removed": True}, as_json, message=f"Removed theme pack '{theme_id}'")


# ---------------------------------------------------------------------------
# Voice group
# ---------------------------------------------------------------------------


@click.group("voice")
def voice_group() -> None:
    """Inspect and test STT/TTS voice providers."""


@voice_group.command("status")
@_agent_home_option
@_json_option
def voice_status_cmd(agent_home: Path | None, as_json: bool) -> None:
    """Report configured STT/TTS providers and availability."""
    cfg = _load_cfg_safe("voice.status", agent_home, as_json)
    data = _voice_status_dict(cfg)
    msg = (
        f"STT: {data['stt']['provider']} (configured={data['stt']['configured']})\n"
        f"TTS: {data['tts']['provider']} (configured={data['tts']['configured']}, "
        f"edge_tts_installed={data['tts']['edge_tts_installed']})\n"
        f"auto_speak_proactive: {data['auto_speak_proactive']}"
    )
    _emit_ok("voice.status", data, as_json, message=msg)


@voice_group.command("transcribe")
@click.argument("audio_path", type=click.Path(path_type=Path))
@_agent_home_option
@click.option("--language", default=None, help="Optional BCP-47 language hint.")
@_json_option
def voice_transcribe_cmd(
    audio_path: Path,
    agent_home: Path | None,
    language: str | None,
    as_json: bool,
) -> None:
    """Transcribe a local audio file using the configured STT provider."""
    cfg = _load_cfg_safe("voice.transcribe", agent_home, as_json)
    if not audio_path.is_file():
        _emit_error("voice.transcribe", "NOT_FOUND", f"Audio file not found: {audio_path}", as_json, exit_code=2)
    ext = audio_path.suffix.lower()
    guessed, _ = mimetypes.guess_type(str(audio_path))
    mime_type = _AUDIO_EXT_MIME.get(ext) or guessed or "audio/wav"
    if mime_type not in ALLOWED_MIME_TYPES:
        mime_type = "audio/wav"

    stt, _ = build_voice_providers(cfg)
    try:
        result = asyncio.run(stt.transcribe(audio_path, mime_type, language=language))
    except VoiceUnavailableError as exc:
        _emit_error("voice.transcribe", "VOICE_UNAVAILABLE", exc.message, as_json, exit_code=1)
    except Exception as exc:
        _emit_error("voice.transcribe", "STT_FAILED", str(exc), as_json, exit_code=1)

    _emit_ok(
        "voice.transcribe",
        {
            "text": result.text,
            "language": result.language,
            "duration_ms": result.duration_ms,
        },
        as_json,
        message=result.text,
    )


@voice_group.command("speak")
@click.argument("text")
@_agent_home_option
@click.option("--output", "output_path", default=None, type=click.Path(path_type=Path), help="Write synthesized audio to file.")
@click.option("--voice", default=None, help="Override TTS voice name.")
@click.option("--format", "output_format", default="mp3", show_default=True, help="Audio format (mp3, wav, ogg).")
@_json_option
def voice_speak_cmd(
    text: str,
    agent_home: Path | None,
    output_path: Path | None,
    voice: str | None,
    output_format: str,
    as_json: bool,
) -> None:
    """Synthesize speech using the configured TTS provider."""
    cfg = _load_cfg_safe("voice.speak", agent_home, as_json)
    _, tts = build_voice_providers(cfg)
    try:
        audio = asyncio.run(tts.synthesize(text, voice=voice, output_format=output_format))
    except VoiceUnavailableError as exc:
        _emit_error("voice.speak", "VOICE_UNAVAILABLE", exc.message, as_json, exit_code=1)
    except Exception as exc:
        _emit_error("voice.speak", "TTS_FAILED", str(exc), as_json, exit_code=1)

    saved_path: str | None = None
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(audio.data)
        saved_path = str(output_path)

    _emit_ok(
        "voice.speak",
        {
            "output_path": saved_path,
            "mime_type": audio.mime_type,
            "size_bytes": len(audio.data),
        },
        as_json,
        message=(
            f"Wrote {len(audio.data)} bytes ({audio.mime_type}) to {saved_path}"
            if saved_path
            else f"Synthesized {len(audio.data)} bytes ({audio.mime_type})"
        ),
    )


# ---------------------------------------------------------------------------
# Workspace group
# ---------------------------------------------------------------------------


@click.group("workspace")
def workspace_group() -> None:
    """Inspect and export agent workspace files safely."""


@workspace_group.command("info")
@_agent_home_option
@_json_option
def workspace_info_cmd(agent_home: Path | None, as_json: bool) -> None:
    """Return summary metadata about AGENT_HOME and workspace/."""
    cfg = _load_cfg_safe("workspace.info", agent_home, as_json)
    home = cfg.agent_home.expanduser()
    ws_dir = home / "workspace"
    files = _list_workspace_files_safe(ws_dir, max_entries=10_000)
    total_bytes = 0
    for rel in files:
        try:
            total_bytes += (ws_dir / rel).stat().st_size
        except OSError:
            pass
    media_dir = home / "media"
    media_count = (
        sum(1 for p in media_dir.rglob("*") if p.is_file() and p.name != "index.json")
        if media_dir.is_dir()
        else 0
    )
    data = {
        "agent_home": str(home),
        "workspace_path": str(ws_dir),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "has_self_md": (home / "SELF.md").is_file(),
        "has_agents_md": (home / "AGENTS.md").is_file(),
        "media_count": media_count,
    }
    _emit_ok(
        "workspace.info",
        data,
        as_json,
        message=f"workspace={ws_dir} files={len(files)} bytes={total_bytes} media={media_count}",
    )


@workspace_group.command("files")
@_agent_home_option
@click.option("--limit", default=200, type=int, show_default=True)
@_json_option
def workspace_files_cmd(agent_home: Path | None, limit: int, as_json: bool) -> None:
    """List files contained inside workspace/."""
    cfg = _load_cfg_safe("workspace.files", agent_home, as_json)
    home = cfg.agent_home.expanduser()
    files = _list_workspace_files_safe(home / "workspace", max_entries=max(1, limit))
    lines = [f"  - {f}" for f in files] or ["(workspace is empty)"]
    _emit_ok("workspace.files", {"files": files}, as_json, message="\n".join(lines))


@workspace_group.command("export")
@click.argument("output_path", type=click.Path(path_type=Path))
@_agent_home_option
@_json_option
def workspace_export_cmd(output_path: Path, agent_home: Path | None, as_json: bool) -> None:
    """Export a portable tar.gz snapshot excluding secrets, state.db, logs/, and caches."""
    cfg = _load_cfg_safe("workspace.export", agent_home, as_json)
    mgr = _make_asset_manager(cfg)
    try:
        archive = mgr.export_workspace_archive(output_path)
    except Exception as exc:
        _emit_error("workspace.export", "EXPORT_FAILED", str(exc), as_json, exit_code=1)
    size_bytes = archive.stat().st_size
    _emit_ok(
        "workspace.export",
        {"archive_path": str(archive), "size_bytes": size_bytes},
        as_json,
        message=f"Exported workspace snapshot to {archive} ({size_bytes} bytes)",
    )


# ---------------------------------------------------------------------------
# Desktop pet UI launcher
# ---------------------------------------------------------------------------


def resolve_desktop_dir() -> Path | None:
    """Locate the Electron desktop app directory (GWA_DESKTOP_DIR or <repo_root>/desktop)."""
    env_dir = os.environ.get("GWA_DESKTOP_DIR", "").strip()
    if env_dir:
        candidate = Path(env_dir).expanduser()
        return candidate if candidate.is_dir() else None
    repo_desktop = Path(__file__).resolve().parents[2] / "desktop"
    return repo_desktop if repo_desktop.is_dir() else None


@click.command("desktop")
@_agent_home_option
@click.option("--url", default=None, help="Attach to an existing GWA daemon URL without spawning.")
@click.option("--port", default=None, type=int, help="Preferred daemon port when spawning or attaching.")
@click.option("--scale", default=None, type=float, help="Pet window scale factor (e.g., 0.75, 1.0, 1.25, 1.5).")
@click.option("--no-spawn", is_flag=True, default=False, help="Do not spawn a managed local gwa daemon.")
def desktop_cmd(
    agent_home: Path | None,
    url: str | None,
    port: int | None,
    scale: float | None,
    no_spawn: bool,
) -> None:
    """Launch the cross-platform Electron floating desktop pet companion UI."""
    desktop_dir = resolve_desktop_dir()
    electron_name = "electron.cmd" if os.name == "nt" else "electron"
    electron_bin = desktop_dir / "node_modules" / ".bin" / electron_name if desktop_dir else None
    main_entry = desktop_dir / "dist" / "main" / "index.js" if desktop_dir else None

    if (
        desktop_dir is None
        or electron_bin is None
        or main_entry is None
        or not electron_bin.is_file()
        or not main_entry.is_file()
    ):
        target = desktop_dir if desktop_dir is not None else Path("desktop")
        click.echo(
            f"Desktop UI build not found in '{target}'.\n"
            "Build it first with:\n"
            "  cd desktop && npm install && npm run build",
            err=True,
        )
        raise SystemExit(1)

    cmd: list[str] = [str(electron_bin), "."]
    if agent_home is not None:
        cmd.extend(["--agent-home", str(agent_home.expanduser().resolve())])
    if url is not None:
        cmd.extend(["--url", url])
    if port is not None:
        cmd.extend(["--port", str(port)])
    if scale is not None:
        cmd.extend(["--scale", str(scale)])
    if no_spawn:
        cmd.append("--no-spawn")

    result = subprocess.run(cmd, cwd=str(desktop_dir))
    raise SystemExit(result.returncode)


# ---------------------------------------------------------------------------
# Web search group (`gwa web status|test`)
# ---------------------------------------------------------------------------


@click.group("web")
def web_group() -> None:
    """Inspect and test web search provider configuration (tavily, brave, serper, searxng, ddgs)."""


@web_group.command("status")
@_agent_home_option
@_json_option
def web_status_cmd(agent_home: Path | None, as_json: bool) -> None:
    """Show configured web search provider, effective fallback order, and config hints."""
    cfg = _load_cfg_safe("web.status", agent_home, as_json)
    status = get_search_status(cfg)
    order = " -> ".join(status["effective_order"]) or "(none)"
    lines = [
        f"provider:        {status['provider']}",
        f"effective_order: {order}",
        f"ready:           {status['ready']}",
        f"proxy_configured:{status['proxy_configured']}",
        "configured_keys: "
        + ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in status["configured_providers"].items()),
    ]
    if status["issue"]:
        lines.append(f"issue:           {status['issue']}")
    lines.append(
        "config_hint:     Configure [search] in $AGENT_HOME/config.toml "
        "(provider, tavily_api_key, brave_api_key, serper_api_key, searxng_url, proxy) "
        "or GWA_SEARCH_PROVIDER / GWA_TAVILY_API_KEY / GWA_BRAVE_API_KEY / GWA_SERPER_API_KEY / "
        "GWA_SEARXNG_URL / GWA_SEARCH_PROXY."
    )
    _emit_ok("web.status", status, as_json, message="\n".join(lines))


@web_group.command("test")
@click.argument("query")
@_agent_home_option
@click.option("--max-results", default=3, type=int, show_default=True, help="Maximum search results (1-15).")
@_json_option
def web_test_cmd(query: str, agent_home: Path | None, max_results: int, as_json: bool) -> None:
    """Run a live web_search smoke test using the active [search] provider configuration."""
    cfg = _load_cfg_safe("web.test", agent_home, as_json)
    specs = {spec.name: spec for spec in build_web_tools(cfg)}
    search_spec = specs["web_search"]
    res: ToolResult = asyncio.run(search_spec.handler(query=query, max_results=max_results))
    if not res.success:
        _emit_error("web.test", "WEB_SEARCH_FAILED", res.output, as_json, exit_code=1)
    payload = {
        "query": query,
        "provider": (res.data or {}).get("provider", ""),
        "count": len((res.data or {}).get("results") or []),
        "results": (res.data or {}).get("results") or [],
        "summary": res.summary,
    }
    _emit_ok("web.test", payload, as_json, message=res.output)


def register_harness_commands(cli: click.Group) -> None:
    """Register all v2.1 external-agent harness commands and groups onto ``cli``."""
    cli.add_command(init_cmd)
    cli.add_command(inspect_cmd)
    cli.add_command(doctor_cmd)
    cli.add_command(mcp_group)
    cli.add_command(skill_group)
    cli.add_command(perm_group)
    cli.add_command(pet_group)
    cli.add_command(theme_group)
    cli.add_command(voice_group)
    cli.add_command(web_group)
    cli.add_command(workspace_group)
    cli.add_command(desktop_cmd)
