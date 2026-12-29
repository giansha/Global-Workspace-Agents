"""Path-jailed workspace file tools and process-group-timeout shell runner."""

from __future__ import annotations

import asyncio
import os
import re
import signal
import sys
from pathlib import Path

from gwa.config import GWAConfig
from gwa.tools.registry import ToolResult, ToolSpec

_DENYLIST_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?:^|[;&|(\s])rm\s+(?:-[a-zA-Z]+\s+|--[a-zA-Z-]+\s+)*"
            r"(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\s+"
            r"(?:-[a-zA-Z]+\s+|--[a-zA-Z-]+\s+)*"
            r"(?:/(?:\*|\s|$|[;&|)])|~(?:/|\s|$|[;&|)]))",
        ),
        "recursive delete of root or home directory",
    ),
    (
        re.compile(r"(?:^|[;&|(\s])sudo\s+"),
        "privilege escalation via sudo",
    ),
    (
        re.compile(r"(?:^|[;&|(\s])mkfs(?:\.[a-zA-Z0-9_]+)?(?:\s|$|[;&|)])"),
        "filesystem formatting (mkfs)",
    ),
    (
        re.compile(r"(?:^|[;&|(\s])dd\s+[^;&|\n]*\bif="),
        "raw block copy (dd if=)",
    ),
    (
        re.compile(r":\s*\(\s*\)\s*\{"),
        "fork bomb pattern",
    ),
)

_TRUNCATION_MARKER_BYTES = b"\n...[truncated]"
_TRUNCATION_MARKER_CHARS = "\n...[truncated]"
_SAFE_ENV_KEYS = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ", "NO_PROXY", "no_proxy",
    "SystemRoot", "ComSpec", "PATHEXT", "TEMP", "TMP",
)


def _resolve_in_workspace(workspace_dir: Path, rel_path: str) -> Path:
    """Resolve ``rel_path`` inside ``workspace_dir`` and block traversal/symlink escapes."""
    root = workspace_dir.resolve()
    raw = rel_path.strip()
    if not raw:
        raise ValueError("Path must not be empty.")
    candidate = Path(raw)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"Path escapes workspace sandbox: {rel_path!r}")
    return resolved


def _check_shell_denylist(command: str) -> str | None:
    """Return a human-readable reason if ``command`` matches a dangerous pattern."""
    for pattern, reason in _DENYLIST_PATTERNS:
        if pattern.search(command):
            return reason
    return None


_IGNORED_DIR_NAMES = frozenset({"__pycache__", "node_modules"})


def _build_minimal_env(workspace_dir: Path) -> dict[str, str]:
    """Construct a minimal subprocess environment that avoids leaking API secrets
    and keeps package-manager caches out of workspace/."""
    ws = workspace_dir.resolve()
    cache_root = (ws.parent / ".cache").resolve()
    env: dict[str, str] = {
        "HOME": str(ws),
        "XDG_CACHE_HOME": str(cache_root),
        "PIP_CACHE_DIR": str(cache_root / "pip"),
        "RUSTUP_HOME": str(cache_root / "rustup"),
        "CARGO_HOME": str(cache_root / "cargo"),
        "NPM_CONFIG_CACHE": str(cache_root / "npm"),
        "TERM": "dumb",
        "PYTHONUNBUFFERED": "1",
    }
    for key in _SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


def _truncate_utf8_bytes(raw: bytes, max_bytes: int) -> tuple[str, bool]:
    """Decode and truncate ``raw`` to at most ``max_bytes`` UTF-8 bytes."""
    if max_bytes <= 0:
        return "", bool(raw)
    if len(raw) <= max_bytes:
        return raw.decode("utf-8", errors="replace"), False

    marker = _TRUNCATION_MARKER_BYTES
    if max_bytes > len(marker) + 16:
        budget = max_bytes - len(marker)
        prefix = raw[:budget].decode("utf-8", errors="ignore")
        # Ensure encoded prefix + marker never exceeds max_bytes.
        encoded = prefix.encode("utf-8")
        if len(encoded) > budget:
            prefix = encoded[:budget].decode("utf-8", errors="ignore")
        return prefix + marker.decode("ascii"), True

    return raw[:max_bytes].decode("utf-8", errors="ignore"), True


def _truncate_chars(text: str, max_chars: int) -> tuple[str, bool]:
    """Truncate ``text`` to at most ``max_chars`` characters."""
    if max_chars <= 0:
        return "", bool(text)
    if len(text) <= max_chars:
        return text, False
    marker = _TRUNCATION_MARKER_CHARS
    if max_chars > len(marker) + 10:
        return text[: max_chars - len(marker)] + marker, True
    return text[:max_chars], True


async def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Terminate the entire process group started with ``start_new_session=True``."""
    if os.name == "nt":
        # The Windows runner owns a kill-on-close job containing the shell tree.
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except PermissionError:
        try:
            proc.kill()
        except ProcessLookupError:
            return


async def _read_stream_capped(stream: asyncio.StreamReader | None, capture_bytes: int) -> tuple[bytes, bool]:
    """Read a subprocess stream to EOF while keeping only the first ``capture_bytes`` bytes."""
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    buffered = 0
    overflowed = False
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        if buffered < capture_bytes:
            remaining = capture_bytes - buffered
            if len(chunk) <= remaining:
                chunks.append(chunk)
                buffered += len(chunk)
            else:
                chunks.append(chunk[:remaining])
                buffered = capture_bytes
                overflowed = True
        else:
            overflowed = True
    return b"".join(chunks), overflowed


def build_sandbox_tools(workspace_dir: Path, config: GWAConfig) -> list[ToolSpec]:
    """Build path-jailed file tools and timeout-bounded ``run_shell`` for ``workspace_dir``."""
    ws_root = workspace_dir.resolve()

    async def read_file(path: str, max_chars: int = 16000) -> ToolResult:
        try:
            target = _resolve_in_workspace(ws_root, path)
        except ValueError as exc:
            return ToolResult(success=False, output=str(exc), summary=f"read blocked: {path}")

        if not target.exists():
            return ToolResult(
                success=False,
                output=f"File not found: {path}",
                summary=f"read missing: {path}",
            )
        if not target.is_file():
            return ToolResult(
                success=False,
                output=f"Not a regular file: {path}",
                summary=f"read non-file: {path}",
            )

        try:
            content = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return ToolResult(
                success=False,
                output=f"Failed to read '{path}': {exc}",
                summary=f"read error: {path}",
            )

        output, truncated = _truncate_chars(content, int(max_chars))
        rel = target.relative_to(ws_root)
        summary = f"read {rel} ({len(content)} chars{', truncated' if truncated else ''})"
        return ToolResult(
            success=True,
            output=output,
            summary=summary,
            novelty_score=0.2,
            data={"path": str(rel), "chars": len(content), "truncated": truncated},
        )

    async def write_file(path: str, content: str, append: bool = False) -> ToolResult:
        try:
            target = _resolve_in_workspace(ws_root, path)
        except ValueError as exc:
            return ToolResult(
                success=False,
                output=str(exc),
                summary=f"write blocked: {path}",
                mutates_workspace=False,
            )

        if target == ws_root or (target.exists() and target.is_dir()):
            return ToolResult(
                success=False,
                output=f"Cannot overwrite directory: {path}",
                summary=f"write invalid target: {path}",
                mutates_workspace=False,
            )

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Re-verify after creating parents in case of concurrent symlink swaps.
            if not target.resolve().is_relative_to(ws_root):
                return ToolResult(
                    success=False,
                    output=f"Path escapes workspace sandbox: {path!r}",
                    summary=f"write blocked: {path}",
                    mutates_workspace=False,
                )
            mode = "a" if append else "w"
            with target.open(mode, encoding="utf-8") as f:
                f.write(content)
        except OSError as exc:
            return ToolResult(
                success=False,
                output=f"Failed to write '{path}': {exc}",
                summary=f"write error: {path}",
                mutates_workspace=True,
            )

        rel = target.relative_to(ws_root)
        byte_count = len(content.encode("utf-8"))
        verb = "appended" if append else "wrote"
        return ToolResult(
            success=True,
            output=f"{verb} {byte_count} bytes to {rel}",
            summary=f"{verb} {rel} ({byte_count} bytes)",
            novelty_score=0.3,
            mutates_workspace=True,
            data={"path": str(rel), "bytes": byte_count, "append": bool(append)},
        )

    async def list_files(path: str = ".", max_entries: int = 100) -> ToolResult:
        try:
            target = _resolve_in_workspace(ws_root, path)
        except ValueError as exc:
            return ToolResult(success=False, output=str(exc), summary=f"list blocked: {path}")

        if not target.exists():
            return ToolResult(
                success=False,
                output=f"Directory not found: {path}",
                summary=f"list missing: {path}",
            )
        if not target.is_dir():
            return ToolResult(
                success=False,
                output=f"Not a directory: {path}",
                summary=f"list non-dir: {path}",
            )

        limit = max(1, int(max_entries))
        entries: list[str] = []
        truncated = False
        try:
            for root_str, dirnames, filenames in os.walk(target, followlinks=False):
                dirnames.sort()
                filenames.sort()
                cur_dir = Path(root_str)
                # Filter out hidden/cache directories and symlinks pointing outside workspace.
                safe_dirs: list[str] = []
                for d in dirnames:
                    if d.startswith(".") or d in _IGNORED_DIR_NAMES:
                        continue
                    dp = cur_dir / d
                    if dp.is_symlink() and not dp.resolve().is_relative_to(ws_root):
                        continue
                    safe_dirs.append(d)
                dirnames[:] = safe_dirs

                for name in filenames:
                    fp = cur_dir / name
                    if fp.is_symlink() and not fp.resolve().is_relative_to(ws_root):
                        continue
                    rel = fp.relative_to(ws_root)
                    entries.append(rel.as_posix())
                    if len(entries) >= limit:
                        truncated = True
                        break
                if truncated:
                    break
        except OSError as exc:
            return ToolResult(
                success=False,
                output=f"Failed to list '{path}': {exc}",
                summary=f"list error: {path}",
            )

        if not entries:
            output = "(empty directory)"
        else:
            output = "\n".join(entries)
            if truncated:
                output += f"\n...[truncated at {limit} entries]"
        rel_dir = "." if target == ws_root else target.relative_to(ws_root).as_posix()
        return ToolResult(
            success=True,
            output=output,
            summary=f"listed {rel_dir} ({len(entries)} files{', truncated' if truncated else ''})",
            novelty_score=0.1,
            data={"path": rel_dir, "files": entries, "truncated": truncated},
        )

    async def run_shell(
        command: str,
        purpose: str = "",
        timeout_sec: int | None = None,
    ) -> ToolResult:
        _ = purpose  # Recorded by permission/audit layer as GWA's intent explanation.
        cmd = command.strip()
        if not cmd:
            return ToolResult(
                success=False,
                output="Command must not be empty.",
                summary="shell empty command",
                mutates_workspace=False,
            )

        if not config.shell_allow_unsafe:
            reason = _check_shell_denylist(cmd)
            if reason is not None:
                return ToolResult(
                    success=False,
                    output=f"Blocked by safety denylist: {reason}",
                    summary=f"shell blocked: {reason}",
                    mutates_workspace=False,
                )

        ws_root.mkdir(parents=True, exist_ok=True)
        requested_timeout = config.shell_timeout_sec if timeout_sec is None else int(timeout_sec)
        effective_timeout = max(1, min(requested_timeout, config.shell_timeout_sec))
        max_bytes = config.shell_max_output_bytes
        env = _build_minimal_env(ws_root)

        proc: asyncio.subprocess.Process | None = None
        try:
            if os.name == "nt":
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, str(Path(__file__).with_name("_windows_job.py")), cmd,
                    cwd=str(ws_root), stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT, env=env,
                )
            else:
                proc = await asyncio.create_subprocess_shell(
                    cmd, cwd=str(ws_root), stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT, env=env, start_new_session=True,
                )
            read_task = asyncio.create_task(_read_stream_capped(proc.stdout, max_bytes + 1))
            wait_task = asyncio.create_task(proc.wait())
            done, pending = await asyncio.wait(
                {read_task, wait_task},
                timeout=effective_timeout,
                return_when=asyncio.ALL_COMPLETED,
            )
            if pending:
                await _kill_process_group(proc)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                partial_bytes = read_task.result()[0] if read_task in done and not read_task.cancelled() else b""
                partial_text, _ = _truncate_utf8_bytes(partial_bytes, max(0, max_bytes - 64))
                msg = f"Command timeout after {effective_timeout}s; killed process group."
                if partial_text:
                    msg = f"{msg}\n{partial_text}"
                return ToolResult(
                    success=False,
                    output=msg,
                    summary=f"shell timeout ({effective_timeout}s)",
                    novelty_score=0.1,
                    mutates_workspace=True,
                    data={"timeout_sec": effective_timeout, "timed_out": True},
                )

            raw_output, overflowed = read_task.result()
            returncode = wait_task.result()
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                await _kill_process_group(proc)
            raise
        except OSError as exc:
            return ToolResult(
                success=False,
                output=f"Failed to execute command: {exc}",
                summary=f"shell error: {type(exc).__name__}",
                mutates_workspace=True,
            )

        decoded, truncated = _truncate_utf8_bytes(
            raw_output + (b"x" if overflowed and len(raw_output) <= max_bytes else b""),
            max_bytes,
        )
        # Ensure we didn't append a literal sentinel byte if not actually truncated.
        if not truncated and overflowed:
            truncated = True
        success = returncode == 0
        if not success and returncode is not None:
            output = f"[exit {returncode}]\n{decoded}" if decoded else f"[exit {returncode}]"
        else:
            output = decoded
        novelty = 0.5 if (success and decoded.strip()) else 0.25 if success else 0.2
        return ToolResult(
            success=success,
            output=output,
            summary=f"shell exit={returncode} ({len(output.encode('utf-8'))}B{', truncated' if truncated else ''})",
            novelty_score=novelty,
            mutates_workspace=True,
            data={"returncode": returncode, "truncated": truncated},
        )

    return [
        ToolSpec(
            name="read_file",
            description="Read a UTF-8 text file inside the agent workspace sandbox.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside workspace/."},
                    "max_chars": {"type": "integer", "description": "Maximum characters to return.", "default": 16000},
                },
                "required": ["path"],
            },
            handler=read_file,
            mutates_workspace=False,
            source="builtin:sandbox",
            risk_level="read",
        ),
        ToolSpec(
            name="write_file",
            description="Create, overwrite, or append to a UTF-8 text file inside the agent workspace sandbox.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside workspace/."},
                    "content": {"type": "string", "description": "Text content to write."},
                    "append": {"type": "boolean", "description": "Append instead of overwriting.", "default": False},
                },
                "required": ["path", "content"],
            },
            handler=write_file,
            mutates_workspace=True,
            source="builtin:sandbox",
            risk_level="write",
        ),
        ToolSpec(
            name="list_files",
            description="List files inside the agent workspace sandbox.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative directory inside workspace/.", "default": "."},
                    "max_entries": {"type": "integer", "description": "Maximum number of entries to return.", "default": 100},
                },
            },
            handler=list_files,
            mutates_workspace=False,
            source="builtin:sandbox",
            risk_level="read",
        ),
        ToolSpec(
            name="run_shell",
            description=(
                "Execute a bash/shell command inside workspace/ with minimal environment, timeout, and output cap. "
                "Always provide a brief 1-sentence `purpose` in the user's language explaining what you intend to do."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to execute inside workspace/."},
                    "purpose": {
                        "type": "string",
                        "description": (
                            "Brief 1-sentence explanation (in the user's language) of your intent for running this "
                            "command; shown to the user if approval is required."
                        ),
                    },
                    "timeout_sec": {"type": "integer", "description": "Optional timeout in seconds (capped by config)."},
                },
                "required": ["command"],
            },
            handler=run_shell,
            mutates_workspace=True,
            source="builtin:sandbox",
            risk_level="exec",
        ),
    ]
