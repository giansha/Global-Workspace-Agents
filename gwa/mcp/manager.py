"""Crash-isolated MCP client manager bridging external MCP servers into ToolRegistry."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gwa.tools.registry import ToolRegistry, ToolResult, ToolSpec

logger = logging.getLogger(__name__)

_SERVER_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")
_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_VALID_TRANSPORTS = frozenset({"stdio", "http", "streamable_http", "sse"})
_TRUNCATION_SUFFIX = "...[truncated]"
_DEFAULT_INPUT_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}
_MAX_STDERR_SNIPPET = 512
_MAX_TOOL_PAGES = 100


def validate_server_name(name: str) -> str:
    """Validate that an MCP server name matches ``^[a-zA-Z0-9_-]{1,32}$``."""
    if not isinstance(name, str) or not _SERVER_NAME_RE.match(name):
        raise ValueError(
            f"Invalid MCP server name {name!r}: must match {_SERVER_NAME_RE.pattern}"
        )
    return name


def _normalize_transport(raw: str) -> str:
    normalized = raw.strip().lower()
    if normalized == "streamable-http":
        normalized = "streamable_http"
    if normalized not in _VALID_TRANSPORTS:
        allowed = ", ".join(sorted(_VALID_TRANSPORTS))
        raise ValueError(f"Unsupported MCP transport {raw!r}; expected one of: {allowed}")
    return normalized


def _expand_env_string(value: str, env: Mapping[str, str]) -> tuple[str, list[str]]:
    missing: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1)
        if var_name not in env:
            if var_name not in missing:
                missing.append(var_name)
            return match.group(0)
        return env[var_name]

    expanded = _ENV_VAR_RE.sub(_replace, value)
    return expanded, missing


def _expand_env_map(
    mapping: Mapping[str, str], env: Mapping[str, str]
) -> tuple[dict[str, str], list[str]]:
    expanded: dict[str, str] = {}
    missing: list[str] = []
    for k, v in mapping.items():
        new_v, miss = _expand_env_string(v, env)
        expanded[k] = new_v
        for var in miss:
            if var not in missing:
                missing.append(var)
    return expanded, missing


def _expand_config_runtime(
    cfg: MCPServerConfig, env: Mapping[str, str] | None = None
) -> MCPServerConfig:
    """Expand ``${ENV_VAR}`` placeholders in memory without mutating ``cfg`` or disk."""
    source_env = os.environ if env is None else env
    missing: list[str] = []

    def _expand_opt(val: str | None) -> str | None:
        if val is None:
            return None
        out, miss = _expand_env_string(val, source_env)
        for var in miss:
            if var not in missing:
                missing.append(var)
        return out

    command = _expand_opt(cfg.command)
    cwd = _expand_opt(cfg.cwd)
    url = _expand_opt(cfg.url)
    args: list[str] = []
    for arg in cfg.args:
        out, miss = _expand_env_string(arg, source_env)
        args.append(out)
        for var in miss:
            if var not in missing:
                missing.append(var)
    expanded_env, miss_env = _expand_env_map(cfg.env, source_env)
    for var in miss_env:
        if var not in missing:
            missing.append(var)
    expanded_headers, miss_hdr = _expand_env_map(cfg.headers, source_env)
    for var in miss_hdr:
        if var not in missing:
            missing.append(var)

    if missing:
        names = ", ".join(missing)
        raise ValueError(
            f"Missing required environment variable(s): {names}. "
            f"Set {names} in the environment before starting this MCP server."
        )

    return MCPServerConfig(
        transport=cfg.transport,
        command=command,
        args=args,
        env=expanded_env,
        cwd=cwd,
        url=url,
        headers=expanded_headers,
        enabled=cfg.enabled,
        startup_timeout_sec=cfg.startup_timeout_sec,
        call_timeout_sec=cfg.call_timeout_sec,
    )


def _format_exception(exc: BaseException) -> str:
    """Extract a concise, readable error message, unwrapping anyio ExceptionGroups."""
    if isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        parts = [_format_exception(sub) for sub in exc.exceptions]
        deduped: list[str] = []
        for p in parts:
            if p and p not in deduped:
                deduped.append(p)
        if deduped:
            return "; ".join(deduped)
    msg = str(exc).strip()
    if msg:
        return f"{type(exc).__name__}: {msg}" if isinstance(exc, TimeoutError) else msg
    return type(exc).__name__


def _read_stderr_snippet(stderr_file: Any | None) -> str:
    if stderr_file is None:
        return ""
    try:
        stderr_file.flush()
        stderr_file.seek(0)
        text = stderr_file.read()
        if not text:
            return ""
        text = text.strip()
        if len(text) > _MAX_STDERR_SNIPPET:
            text = "..." + text[-_MAX_STDERR_SNIPPET:]
        return text
    except Exception:
        return ""


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate ``text`` cleanly on a UTF-8 character boundary."""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return f"{truncated}{_TRUNCATION_SUFFIX}"


def _get_attr(obj: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(obj, Mapping):
            if name in obj and obj[name] is not None:
                return obj[name]
        elif hasattr(obj, name):
            val = getattr(obj, name)
            if val is not None:
                return val
    return default


def _serialize_block(block: Any) -> str:
    """Serialize a single MCP content block (supports mcp 2.x snake_case & 1.x camelCase)."""
    block_type = _get_attr(block, "type", default="")
    if block_type == "text" or (not block_type and _get_attr(block, "text") is not None):
        return str(_get_attr(block, "text", default=""))
    if block_type == "image":
        mime_type = _get_attr(block, "mime_type", "mimeType", default="application/octet-stream")
        data = str(_get_attr(block, "data", default=""))
        return f"[image: {mime_type}, {len(data)} base64 chars]"
    if block_type == "audio":
        mime_type = _get_attr(block, "mime_type", "mimeType", default="application/octet-stream")
        data = str(_get_attr(block, "data", default=""))
        return f"[audio: {mime_type}, {len(data)} base64 chars]"
    if block_type == "resource_link":
        uri = _get_attr(block, "uri", default="")
        name = _get_attr(block, "name", "title", default="")
        label = f"{name} ({uri})" if name and uri else (name or str(uri))
        return f"[resource_link: {label}]"
    if block_type == "resource":
        resource = _get_attr(block, "resource")
        if resource is not None:
            uri = str(_get_attr(resource, "uri", default=""))
            mime_type = _get_attr(resource, "mime_type", "mimeType", default="application/octet-stream")
            text = _get_attr(resource, "text")
            if text is not None:
                header = f"[resource: {uri}]" if uri else "[resource]"
                return f"{header}\n{text}"
            blob = _get_attr(resource, "blob")
            if blob is not None:
                return f"[binary resource: {uri}, {mime_type}, {len(str(blob))} base64 chars]"
        return "[resource]"
    if isinstance(block, (dict, list)):
        return json.dumps(block, ensure_ascii=False)
    return str(block)


def _serialize_call_result(result: Any) -> tuple[str, bool]:
    """Convert an MCP ``CallToolResult`` into ``(text, is_error)``."""
    is_error = bool(_get_attr(result, "is_error", "isError", default=False))
    content = _get_attr(result, "content", default=[])
    parts: list[str] = []
    if isinstance(content, (list, tuple)):
        for block in content:
            rendered = _serialize_block(block)
            if rendered:
                parts.append(rendered)
    elif content:
        parts.append(_serialize_block(content))

    if not parts:
        structured = _get_attr(result, "structured_content", "structuredContent")
        if structured is not None:
            try:
                parts.append(json.dumps(structured, ensure_ascii=False))
            except TypeError:
                parts.append(str(structured))

    return "\n".join(parts), is_error


def _create_http_client(headers: dict[str, str] | None, timeout_sec: float) -> Any:
    """Create an async HTTP client for MCP 2.x Streamable HTTP transport."""
    from mcp.client import streamable_http as sh_mod

    timeout_obj: Any = None
    try:
        import httpx2

        timeout_obj = httpx2.Timeout(timeout_sec, read=max(timeout_sec, 60.0))
    except ImportError:
        try:
            import httpx

            timeout_obj = httpx.Timeout(timeout_sec, read=max(timeout_sec, 60.0))
        except ImportError:
            timeout_obj = None

    create_fn = getattr(sh_mod, "create_mcp_http_client", None)
    if create_fn is not None:
        return create_fn(headers=headers or None, timeout=timeout_obj)
    import httpx

    kwargs: dict[str, Any] = {}
    if headers:
        kwargs["headers"] = headers
    if timeout_obj is not None:
        kwargs["timeout"] = timeout_obj
    return httpx.AsyncClient(**kwargs)


@contextlib.asynccontextmanager
async def _open_streamable_http(
    url: str,
    *,
    http_client: Any = None,
    headers: dict[str, str] | None = None,
    timeout_sec: float = 15.0,
):
    """Open a Streamable HTTP MCP transport across mcp 2.x and 1.x SDK signatures."""
    from mcp.client import streamable_http as sh_mod

    v2_fn = getattr(sh_mod, "streamable_http_client", None)
    if v2_fn is not None:
        async with v2_fn(url, http_client=http_client) as streams:
            yield (streams[0], streams[1])
        return

    v1_fn = getattr(sh_mod, "streamablehttp_client", None)
    if v1_fn is not None:
        async with v1_fn(url, headers=headers or None, timeout=timeout_sec) as streams:
            yield (streams[0], streams[1])
        return

    raise ImportError("Installed 'mcp' package does not expose streamable HTTP client transport")


@contextlib.asynccontextmanager
async def _open_sse(url: str, *, headers: dict[str, str] | None, timeout_sec: float):
    """Open an SSE MCP transport across mcp 2.x and 1.x SDK signatures."""
    from mcp.client.sse import sse_client

    async with sse_client(url, headers=headers or None, timeout=timeout_sec) as streams:
        yield (streams[0], streams[1])


@dataclass(slots=True)
class MCPServerConfig:
    """Declarative configuration for a single MCP server in ``mcp.json``."""

    transport: str = "stdio"
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    startup_timeout_sec: float = 15.0
    call_timeout_sec: float = 30.0

    def validate(self, name: str | None = None) -> None:
        if name is not None:
            validate_server_name(name)
        norm = _normalize_transport(self.transport)
        if not isinstance(self.enabled, bool):
            raise ValueError("MCP server 'enabled' must be a boolean")
        if self.startup_timeout_sec <= 0:
            raise ValueError("startup_timeout_sec must be positive")
        if self.call_timeout_sec <= 0:
            raise ValueError("call_timeout_sec must be positive")
        if not isinstance(self.args, list) or not all(isinstance(a, str) for a in self.args):
            raise ValueError("MCP server 'args' must be a list of strings")
        if not isinstance(self.env, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in self.env.items()
        ):
            raise ValueError("MCP server 'env' must be a mapping of string keys to string values")
        if not isinstance(self.headers, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in self.headers.items()
        ):
            raise ValueError(
                "MCP server 'headers' must be a mapping of string keys to string values"
            )

        if norm == "stdio":
            if not isinstance(self.command, str) or not self.command.strip():
                raise ValueError("stdio MCP server requires a non-empty 'command'")
        else:
            if not isinstance(self.url, str) or not self.url.strip():
                raise ValueError(f"{norm} MCP server requires a non-empty 'url'")

    def to_dict(self) -> dict[str, Any]:
        """Serialize to standard ``mcpServers`` JSON shape, keeping ``${ENV_VAR}`` intact."""
        norm = _normalize_transport(self.transport)
        data: dict[str, Any] = {"transport": self.transport}
        if norm == "stdio":
            data["command"] = self.command
            data["args"] = list(self.args)
            if self.env:
                data["env"] = dict(self.env)
            if self.cwd is not None:
                data["cwd"] = self.cwd
        else:
            data["url"] = self.url
            if self.headers:
                data["headers"] = dict(self.headers)
        data["enabled"] = bool(self.enabled)
        data["startup_timeout_sec"] = self.startup_timeout_sec
        data["call_timeout_sec"] = self.call_timeout_sec
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MCPServerConfig:
        if not isinstance(data, Mapping):
            raise ValueError("MCP server configuration must be a JSON object")
        raw_transport = str(
            data.get("transport") or ("http" if "url" in data and "command" not in data else "stdio")
        )
        transport = _normalize_transport(raw_transport)
        # Preserve "http" if user explicitly wrote "http"
        if raw_transport.strip().lower() == "http":
            transport = "http"

        raw_args = data.get("args", [])
        raw_env = data.get("env", {})
        raw_headers = data.get("headers", {})
        raw_enabled = data.get("enabled", True)
        if not isinstance(raw_enabled, bool):
            raise ValueError("MCP server 'enabled' must be a boolean")
        raw_startup = data.get("startup_timeout_sec", 15.0)
        raw_call = data.get("call_timeout_sec", 30.0)
        if isinstance(raw_startup, bool) or not isinstance(raw_startup, (int, float)):
            raise ValueError("startup_timeout_sec must be a number")
        if isinstance(raw_call, bool) or not isinstance(raw_call, (int, float)):
            raise ValueError("call_timeout_sec must be a number")

        cfg = cls(
            transport=transport,
            command=data.get("command"),
            args=raw_args if isinstance(raw_args, list) else raw_args,  # validated below
            env=dict(raw_env) if isinstance(raw_env, Mapping) else raw_env,  # type: ignore[arg-type]
            cwd=data.get("cwd"),
            url=data.get("url"),
            headers=dict(raw_headers) if isinstance(raw_headers, Mapping) else raw_headers,  # type: ignore[arg-type]
            enabled=raw_enabled,
            startup_timeout_sec=float(raw_startup),
            call_timeout_sec=float(raw_call),
        )
        cfg.validate()
        return cfg


@dataclass(slots=True)
class MCPServerStatus:
    """Runtime status snapshot for a single configured MCP server."""

    name: str
    transport: str
    enabled: bool
    state: str
    tools: list[str] = field(default_factory=list)
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "transport": self.transport,
            "enabled": self.enabled,
            "state": self.state,
            "tools": list(self.tools),
            "last_error": self.last_error,
        }


@dataclass
class _ServerConnection:
    name: str
    config: MCPServerConfig
    status: MCPServerStatus
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    session: Any | None = None
    stderr_file: Any | None = None


class MCPManager:
    """Manage external MCP servers declared in ``mcp.json`` with full fault isolation."""

    def __init__(
        self,
        mcp_config_path: Path,
        registry: ToolRegistry,
        max_output_bytes: int = 16384,
        *,
        on_status_change: Callable[[MCPServerStatus], Awaitable[None] | None] | None = None,
    ) -> None:
        self._config_path = Path(mcp_config_path)
        self._registry = registry
        self._max_output_bytes = max_output_bytes
        self._on_status_change = on_status_change
        self._connections: dict[str, _ServerConnection] = {}
        self._statuses: dict[str, MCPServerStatus] = {}
        self._lifecycle_lock = asyncio.Lock()

    def _read_raw_document(self) -> dict[str, Any]:
        if not self._config_path.exists():
            return {"mcpServers": {}}
        raw = json.loads(self._config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"{self._config_path} must contain a top-level JSON object")
        servers = raw.get("mcpServers")
        if servers is None:
            raw["mcpServers"] = {}
        elif not isinstance(servers, dict):
            raise ValueError(f"{self._config_path}: 'mcpServers' must be a JSON object")
        return raw

    def _write_raw_document(self, doc: dict[str, Any]) -> None:
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._config_path.parent),
            prefix=".mcp.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self._config_path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise

    def load_configs(self) -> dict[str, MCPServerConfig]:
        """Load and validate all server definitions from ``mcp.json``."""
        doc = self._read_raw_document()
        result: dict[str, MCPServerConfig] = {}
        for name, raw_cfg in doc["mcpServers"].items():
            validate_server_name(name)
            result[name] = MCPServerConfig.from_dict(raw_cfg)
        return result

    def _load_entries_tolerant(
        self,
    ) -> tuple[dict[str, MCPServerConfig], dict[str, MCPServerStatus]]:
        """Load ``mcp.json`` isolating malformed entries so healthy servers still start."""
        valid: dict[str, MCPServerConfig] = {}
        invalid: dict[str, MCPServerStatus] = {}
        try:
            doc = self._read_raw_document()
        except Exception as exc:
            logger.warning("Failed to read %s: %s", self._config_path, exc)
            return valid, invalid

        for name, raw_cfg in doc["mcpServers"].items():
            try:
                validate_server_name(name)
                valid[name] = MCPServerConfig.from_dict(raw_cfg)
            except Exception as exc:
                raw_transport = (
                    str(raw_cfg.get("transport", "unknown"))
                    if isinstance(raw_cfg, Mapping)
                    else "unknown"
                )
                raw_enabled = (
                    bool(raw_cfg.get("enabled", True))
                    if isinstance(raw_cfg, Mapping)
                    else True
                )
                invalid[str(name)] = MCPServerStatus(
                    name=str(name),
                    transport=raw_transport,
                    enabled=raw_enabled,
                    state="error",
                    tools=[],
                    last_error=_format_exception(exc),
                )
        return valid, invalid

    def save_server(self, name: str, cfg: MCPServerConfig) -> MCPServerConfig:
        """Validate and persist a server definition in ``mcp.json`` without expanding env vars."""
        validate_server_name(name)
        cfg.validate(name)
        doc = self._read_raw_document()
        doc["mcpServers"][name] = cfg.to_dict()
        self._write_raw_document(doc)
        return MCPServerConfig.from_dict(doc["mcpServers"][name])

    def remove_server(self, name: str) -> bool:
        """Remove a server definition from ``mcp.json``; return whether it existed."""
        doc = self._read_raw_document()
        if name not in doc["mcpServers"]:
            return False
        del doc["mcpServers"][name]
        self._write_raw_document(doc)
        return True

    def set_enabled(self, name: str, enabled: bool) -> bool:
        """Toggle ``enabled`` for an existing server in ``mcp.json``."""
        doc = self._read_raw_document()
        entry = doc["mcpServers"].get(name)
        if not isinstance(entry, dict):
            return False
        entry["enabled"] = bool(enabled)
        self._write_raw_document(doc)
        return True

    def list_statuses(self) -> list[MCPServerStatus]:
        """Return a snapshot copy of all known server statuses."""
        return [
            MCPServerStatus(
                name=s.name,
                transport=s.transport,
                enabled=s.enabled,
                state=s.state,
                tools=list(s.tools),
                last_error=s.last_error,
            )
            for s in self._statuses.values()
        ]

    async def _emit_status(self, status: MCPServerStatus) -> None:
        if self._on_status_change is None:
            return
        try:
            snapshot = MCPServerStatus(
                name=status.name,
                transport=status.transport,
                enabled=status.enabled,
                state=status.state,
                tools=list(status.tools),
                last_error=status.last_error,
            )
            res = self._on_status_change(snapshot)
            if asyncio.iscoroutine(res) or asyncio.isfuture(res):
                await res
        except Exception:
            logger.exception("on_status_change callback failed for MCP server %s", status.name)

    async def _list_all_tools(self, session: Any) -> list[Any]:
        """Fetch all tools from ``session``, following pagination cursors defensively."""
        tools: list[Any] = []
        cursor: str | None = None
        for _ in range(_MAX_TOOL_PAGES):
            if cursor is None:
                res = await session.list_tools()
            else:
                try:
                    from mcp import types as mcp_types

                    params = mcp_types.PaginatedRequestParams(cursor=cursor)
                    res = await session.list_tools(params=params)
                except TypeError:
                    res = await session.list_tools(cursor=cursor)
            page_tools = _get_attr(res, "tools", default=[])
            tools.extend(page_tools)
            next_cursor = _get_attr(res, "next_cursor", "nextCursor")
            if not next_cursor:
                break
            cursor = str(next_cursor)
        return tools

    async def _enter_transport(
        self,
        stack: contextlib.AsyncExitStack,
        expanded: MCPServerConfig,
        stderr_file: Any | None,
    ) -> tuple[Any, Any]:
        norm = _normalize_transport(expanded.transport)
        if norm == "stdio":
            params = StdioServerParameters(
                command=expanded.command or "",
                args=list(expanded.args),
                env=dict(expanded.env) if expanded.env else None,
                cwd=expanded.cwd,
            )
            if stderr_file is not None:
                streams = await stack.enter_async_context(stdio_client(params, errlog=stderr_file))
            else:
                streams = await stack.enter_async_context(stdio_client(params))
            return (streams[0], streams[1])

        if norm in {"http", "streamable_http"}:
            url = expanded.url or ""
            http_client = _create_http_client(
                headers=expanded.headers or None,
                timeout_sec=expanded.startup_timeout_sec,
            )
            if hasattr(http_client, "__aenter__"):
                http_client = await stack.enter_async_context(http_client)
            return await stack.enter_async_context(
                _open_streamable_http(
                    url,
                    http_client=http_client,
                    headers=expanded.headers or None,
                    timeout_sec=expanded.startup_timeout_sec,
                )
            )

        if norm == "sse":
            url = expanded.url or ""
            return await stack.enter_async_context(
                _open_sse(
                    url,
                    headers=expanded.headers or None,
                    timeout_sec=expanded.startup_timeout_sec,
                )
            )

        raise ValueError(f"Unsupported transport: {expanded.transport}")

    def _build_tool_spec(
        self, conn: _ServerConnection, remote_tool: Any
    ) -> ToolSpec:
        server_name = conn.name
        remote_name = str(_get_attr(remote_tool, "name", default=""))
        full_name = f"mcp__{server_name}__{remote_name}"
        description = str(
            _get_attr(remote_tool, "description", "title")
            or f"MCP tool '{remote_name}' from server '{server_name}'"
        )
        parameters = _get_attr(
            remote_tool,
            "input_schema",
            "inputSchema",
            default=_DEFAULT_INPUT_SCHEMA,
        )
        if not isinstance(parameters, dict):
            parameters = dict(_DEFAULT_INPUT_SCHEMA)

        async def _handler(**kwargs: Any) -> ToolResult:
            session = conn.session
            if session is None or conn.stop.is_set() or conn.status.state != "connected":
                return ToolResult(
                    success=False,
                    output=f"MCP server '{server_name}' is not connected.",
                    summary=f"mcp:{server_name} unavailable",
                )
            try:
                raw_result = await asyncio.wait_for(
                    session.call_tool(remote_name, arguments=kwargs),
                    timeout=conn.config.call_timeout_sec,
                )
            except TimeoutError:
                return ToolResult(
                    success=False,
                    output=(
                        f"MCP tool '{full_name}' timed out after "
                        f"{conn.config.call_timeout_sec}s."
                    ),
                    summary=f"mcp:{server_name} {remote_name} timeout",
                )
            except Exception as exc:
                err_text = _format_exception(exc)
                # Treat closed transport exceptions as a server-level crash without disabling on normal RPC errors
                # whose text happens to mention "closed" (e.g. "Pull request is closed").
                exc_chain: list[BaseException] = [exc]
                if isinstance(exc, BaseExceptionGroup):
                    exc_chain.extend(exc.exceptions)
                is_transport_closed = any(
                    isinstance(e, (BrokenPipeError, ConnectionResetError, EOFError))
                    or any(
                        tok in type(e).__name__
                        for tok in ("ClosedResource", "BrokenResource", "ConnectionClosed", "EndOfStream")
                    )
                    for e in exc_chain
                )
                if is_transport_closed:
                    conn.status.state = "error"
                    conn.status.last_error = err_text
                    conn.status.tools = []
                    self._statuses[server_name] = conn.status
                    await self._emit_status(conn.status)
                return ToolResult(
                    success=False,
                    output=f"MCP tool '{full_name}' failed: {err_text}",
                    summary=f"mcp:{server_name} {remote_name} error",
                )

            text, is_error = _serialize_call_result(raw_result)
            truncated = _truncate_utf8(text, self._max_output_bytes)
            return ToolResult(
                success=not is_error,
                output=truncated,
                summary=f"mcp:{server_name} {remote_name} {'error' if is_error else 'ok'}",
            )

        return ToolSpec(
            name=full_name,
            description=description,
            parameters=parameters,
            handler=_handler,
            mutates_workspace=False,
            source=f"mcp:{server_name}",
            risk_level="external",
        )

    async def _run_server_task(self, conn: _ServerConnection) -> None:
        """Own one server's ``AsyncExitStack`` for its entire lifetime in a single task."""
        source = f"mcp:{conn.name}"
        stderr_file: Any | None = None
        try:
            async with contextlib.AsyncExitStack() as stack:
                try:
                    expanded = _expand_config_runtime(conn.config)
                    if _normalize_transport(expanded.transport) == "stdio":
                        stderr_file = stack.enter_context(
                            tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
                        )
                        conn.stderr_file = stderr_file

                    async with asyncio.timeout(expanded.startup_timeout_sec):
                        read_stream, write_stream = await self._enter_transport(
                            stack, expanded, stderr_file
                        )
                        session = await stack.enter_async_context(
                            ClientSession(read_stream, write_stream)
                        )
                        await session.initialize()
                        remote_tools = await self._list_all_tools(session)
                except Exception as exc:
                    err_msg = _format_exception(exc)
                    stderr_snippet = _read_stderr_snippet(stderr_file)
                    if stderr_snippet and stderr_snippet not in err_msg:
                        err_msg = f"{err_msg} (stderr: {stderr_snippet})"
                    conn.status = MCPServerStatus(
                        name=conn.name,
                        transport=conn.config.transport,
                        enabled=conn.config.enabled,
                        state="error",
                        tools=[],
                        last_error=err_msg,
                    )
                    self._statuses[conn.name] = conn.status
                    await self._emit_status(conn.status)
                    return

                self._registry.unregister_by_source(source)
                conn.session = session
                registered: list[str] = []
                for remote_tool in remote_tools:
                    spec = self._build_tool_spec(conn, remote_tool)
                    self._registry.register(spec)
                    registered.append(spec.name)

                conn.status = MCPServerStatus(
                    name=conn.name,
                    transport=conn.config.transport,
                    enabled=conn.config.enabled,
                    state="connected",
                    tools=registered,
                    last_error=None,
                )
                self._statuses[conn.name] = conn.status
                await self._emit_status(conn.status)
                conn.ready.set()

                await conn.stop.wait()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            err_msg = _format_exception(exc)
            stderr_snippet = _read_stderr_snippet(stderr_file)
            if stderr_snippet and stderr_snippet not in err_msg:
                err_msg = f"{err_msg} (stderr: {stderr_snippet})"
            conn.status = MCPServerStatus(
                name=conn.name,
                transport=conn.config.transport,
                enabled=conn.config.enabled,
                state="error",
                tools=[],
                last_error=err_msg,
            )
            self._statuses[conn.name] = conn.status
            await self._emit_status(conn.status)
        finally:
            conn.session = None
            conn.stderr_file = None
            self._registry.unregister_by_source(source)
            conn.ready.set()

    async def _start_connection(self, name: str, cfg: MCPServerConfig) -> MCPServerStatus:
        status = MCPServerStatus(
            name=name,
            transport=cfg.transport,
            enabled=cfg.enabled,
            state="connecting",
            tools=[],
            last_error=None,
        )
        conn = _ServerConnection(name=name, config=cfg, status=status)
        self._connections[name] = conn
        conn.task = asyncio.create_task(self._run_server_task(conn), name=f"mcp:{name}")
        await conn.ready.wait()
        if conn.status.state != "connected":
            await self._stop_connection(name)
        return conn.status

    async def _stop_connection(self, name: str) -> None:
        conn = self._connections.pop(name, None)
        if conn is not None:
            conn.stop.set()
            if conn.task is not None and not conn.task.done():
                try:
                    await asyncio.wait_for(conn.task, timeout=5.0)
                except TimeoutError:
                    conn.task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await conn.task
        self._registry.unregister_by_source(f"mcp:{name}")

    async def startup(self) -> list[MCPServerStatus]:
        """Connect all enabled servers declared in ``mcp.json`` concurrently."""
        return await self.reload()

    async def reload(self) -> list[MCPServerStatus]:
        """Diff ``mcp.json`` against running servers, stop removed/changed, start new/enabled."""
        async with self._lifecycle_lock:
            configs, invalid = self._load_entries_tolerant()
            new_statuses: dict[str, MCPServerStatus] = {}

            # Stop connections that were removed, disabled, invalidated, errored, or modified.
            to_stop: list[str] = []
            for name, conn in list(self._connections.items()):
                cfg = configs.get(name)
                if (
                    cfg is None
                    or not cfg.enabled
                    or conn.status.state != "connected"
                    or conn.config != cfg
                ):
                    to_stop.append(name)
            if to_stop:
                await asyncio.gather(*(self._stop_connection(name) for name in to_stop))

            # Record invalid entries without crashing healthy servers.
            for name, status in invalid.items():
                new_statuses[name] = status
                await self._emit_status(status)

            # Determine disabled, unchanged-connected, and to-start servers.
            to_start: list[tuple[str, MCPServerConfig]] = []
            for name, cfg in configs.items():
                if not cfg.enabled:
                    st = MCPServerStatus(
                        name=name,
                        transport=cfg.transport,
                        enabled=False,
                        state="disabled",
                        tools=[],
                        last_error=None,
                    )
                    new_statuses[name] = st
                    await self._emit_status(st)
                    continue
                existing = self._connections.get(name)
                if existing is not None and existing.status.state == "connected" and existing.config == cfg:
                    new_statuses[name] = existing.status
                    continue
                to_start.append((name, cfg))

            if to_start:
                results = await asyncio.gather(
                    *(self._start_connection(name, cfg) for name, cfg in to_start)
                )
                for st in results:
                    new_statuses[st.name] = st

            self._statuses = new_statuses
            return self.list_statuses()

    async def test_server(self, name: str) -> MCPServerStatus:
        """Probe a single configured server without mutating ToolRegistry or live sessions."""
        try:
            configs = self.load_configs()
        except Exception as exc:
            return MCPServerStatus(
                name=name,
                transport="unknown",
                enabled=False,
                state="error",
                tools=[],
                last_error=_format_exception(exc),
            )
        cfg = configs.get(name)
        if cfg is None:
            return MCPServerStatus(
                name=name,
                transport="unknown",
                enabled=False,
                state="error",
                tools=[],
                last_error=f"MCP server '{name}' not found in {self._config_path}",
            )

        stderr_file: Any | None = None
        try:
            async with contextlib.AsyncExitStack() as stack:
                expanded = _expand_config_runtime(cfg)
                if _normalize_transport(expanded.transport) == "stdio":
                    stderr_file = stack.enter_context(
                        tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
                    )
                async with asyncio.timeout(expanded.startup_timeout_sec):
                    read_stream, write_stream = await self._enter_transport(
                        stack, expanded, stderr_file
                    )
                    session = await stack.enter_async_context(
                        ClientSession(read_stream, write_stream)
                    )
                    await session.initialize()
                    remote_tools = await self._list_all_tools(session)
            tool_names = [
                f"mcp__{name}__{_get_attr(t, 'name', default='')}" for t in remote_tools
            ]
            return MCPServerStatus(
                name=name,
                transport=cfg.transport,
                enabled=cfg.enabled,
                state="connected",
                tools=tool_names,
                last_error=None,
            )
        except Exception as exc:
            err_msg = _format_exception(exc)
            stderr_snippet = _read_stderr_snippet(stderr_file)
            if stderr_snippet and stderr_snippet not in err_msg:
                err_msg = f"{err_msg} (stderr: {stderr_snippet})"
            return MCPServerStatus(
                name=name,
                transport=cfg.transport,
                enabled=cfg.enabled,
                state="error",
                tools=[],
                last_error=err_msg,
            )

    async def shutdown(self) -> None:
        """Cleanly terminate all active MCP connections and unregister their tools."""
        async with self._lifecycle_lock:
            names = list(self._connections.keys())
            if names:
                await asyncio.gather(*(self._stop_connection(name) for name in names))
            for name in list(self._statuses.keys()):
                self._registry.unregister_by_source(f"mcp:{name}")
                if self._statuses[name].state == "connected":
                    self._statuses[name] = MCPServerStatus(
                        name=name,
                        transport=self._statuses[name].transport,
                        enabled=self._statuses[name].enabled,
                        state="disconnected",
                        tools=[],
                        last_error=None,
                    )
