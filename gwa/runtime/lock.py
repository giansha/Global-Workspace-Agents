"""Single-engine PID lockfile (`runtime.lock`) and daemon port discovery (`daemon.port`)."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

RUNTIME_LOCK_FILENAME = "runtime.lock"
DAEMON_PORT_FILENAME = "daemon.port"


class RuntimeLockError(RuntimeError):
    """Raised when another live GWA engine already holds `$AGENT_HOME/runtime.lock`."""

    def __init__(self, message: str, holder: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.holder: dict[str, Any] = dict(holder or {})


def is_pid_alive(pid: int) -> bool:
    """Return True if a process with `pid` currently exists."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # Access denied: conservatively treat as alive.
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_temp_json(directory: Path, payload: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=".gwa-", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
            fh.flush()
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    tmp_path = _write_temp_json(path.parent, payload)
    try:
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return path


def _format_lock_error(home: Path, holder: dict[str, Any]) -> str:
    mode = holder.get("mode", "unknown")
    pid = holder.get("pid", "?")
    host = holder.get("host")
    port = holder.get("port")
    if mode == "daemon":
        endpoint = f" ({host}:{port})" if host and port else (f" (port {port})" if port else "")
        return (
            f"GWA daemon{endpoint} is already running for {home} (pid {pid}). "
            f"Connect with `gwa chat --agent-home {home}` or `gwa desktop --agent-home {home}`."
        )
    return (
        f"Another GWA process (mode={mode}, pid={pid}) is already running for {home}. "
        "Stop that process before starting a new engine."
    )


def _unlink_if_pid_matches(path: Path, *, pid: int | None = None) -> None:
    expected_pid = pid if pid is not None else os.getpid()
    data = _read_json_dict(path)
    if data is None:
        return
    recorded_pid = data.get("pid")
    if isinstance(recorded_pid, bool) or recorded_pid != expected_pid:
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def acquire_runtime_lock(
    agent_home: Path,
    mode: Literal["run", "daemon"],
    *,
    port: int | None = None,
    host: str | None = None,
) -> Path:
    """Atomically acquire `$AGENT_HOME/runtime.lock`, reclaiming stale dead-PID locks."""
    home = agent_home.expanduser()
    home.mkdir(parents=True, exist_ok=True)
    lock_path = home / RUNTIME_LOCK_FILENAME
    payload: dict[str, Any] = {
        "mode": mode,
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }

    for _ in range(5):
        tmp_path = _write_temp_json(home, payload)
        try:
            try:
                os.link(tmp_path, lock_path)
            except FileExistsError:
                holder = _read_json_dict(lock_path)
                holder_pid = holder.get("pid") if holder is not None else None
                if holder is not None and is_pid_alive(holder_pid):
                    raise RuntimeLockError(_format_lock_error(home, holder), holder=holder)
                try:
                    lock_path.unlink()
                except FileNotFoundError:
                    pass
                continue
            return lock_path
        finally:
            tmp_path.unlink(missing_ok=True)

    holder = _read_json_dict(lock_path) or {}
    raise RuntimeLockError(_format_lock_error(home, holder), holder=holder)


def release_runtime_lock(agent_home: Path, *, pid: int | None = None) -> None:
    """Remove `$AGENT_HOME/runtime.lock` only if its recorded PID matches `pid` (default current)."""
    _unlink_if_pid_matches(agent_home.expanduser() / RUNTIME_LOCK_FILENAME, pid=pid)


def write_daemon_port(
    agent_home: Path,
    host: str,
    port: int,
    *,
    pid: int | None = None,
) -> Path:
    """Atomically write `$AGENT_HOME/daemon.port` for CLI and desktop port discovery."""
    home = agent_home.expanduser()
    port_path = home / DAEMON_PORT_FILENAME
    payload: dict[str, Any] = {
        "host": host,
        "port": int(port),
        "pid": pid if pid is not None else os.getpid(),
    }
    return _atomic_write_json(port_path, payload)


def read_daemon_port(agent_home: Path) -> dict[str, Any] | None:
    """Read `$AGENT_HOME/daemon.port`, returning None if missing, invalid, or owned by a dead PID."""
    data = _read_json_dict(agent_home.expanduser() / DAEMON_PORT_FILENAME)
    if data is None:
        return None
    port = data.get("port")
    pid = data.get("pid")
    if isinstance(port, bool) or not isinstance(port, int) or port <= 0:
        return None
    if not is_pid_alive(pid):
        return None
    return data


def remove_daemon_port(agent_home: Path, *, pid: int | None = None) -> None:
    """Remove `$AGENT_HOME/daemon.port` only if its recorded PID matches `pid` (default current)."""
    _unlink_if_pid_matches(agent_home.expanduser() / DAEMON_PORT_FILENAME, pid=pid)
