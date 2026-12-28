"""Tests for GWA v2.1 first-class MCPManager."""

from __future__ import annotations

import json
import sys
import types
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from gwa.mcp.manager import MCPManager, MCPServerConfig, _serialize_call_result, _truncate_utf8
from gwa.tools.registry import ToolRegistry

_ECHO_SERVER_CODE = """
import os
import time
try:
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:
    from mcp.server.fastmcp import FastMCP as _Server

mcp = _Server("echo")

@mcp.tool()
def echo(text: str) -> str:
    return f"{os.environ.get('ECHO_PREFIX', 'ok')}:{text}"

@mcp.tool()
def slow(seconds: float) -> str:
    time.sleep(seconds)
    return "done"

@mcp.tool()
def fail_tool(reason: str) -> str:
    raise RuntimeError(reason)

if __name__ == "__main__":
    mcp.run(transport="stdio")
"""


@pytest.mark.asyncio
async def test_mcp_stdio_lifecycle_env_expansion_truncation_and_crash_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    srv_script = tmp_path / "echo_srv.py"
    srv_script.write_text(_ECHO_SERVER_CODE, encoding="utf-8")
    monkeypatch.setenv("TEST_ECHO_PREFIX", "hi")
    monkeypatch.delenv("UNSET_SECRET_GWA_XYZ", raising=False)

    mcp_json = tmp_path / "mcp.json"
    mcp_json.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "echo": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": [str(srv_script)],
                        "env": {"ECHO_PREFIX": "${TEST_ECHO_PREFIX}"},
                        "enabled": True,
                        "startup_timeout_sec": 10,
                        "call_timeout_sec": 5,
                    },
                    # Review Focus #3: missing env var must fail ONLY this server cleanly
                    "missing_env": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": [str(srv_script)],
                        "env": {"TOKEN": "${UNSET_SECRET_GWA_XYZ}"},
                        "enabled": True,
                        "startup_timeout_sec": 5,
                    },
                    # Review Focus #3: broken binary must not crash startup
                    "broken_bin": {
                        "transport": "stdio",
                        "command": "nonexistent_binary_gwa_xyz",
                        "args": [],
                        "enabled": True,
                        "startup_timeout_sec": 3,
                    },
                    "disabled_srv": {
                        "transport": "stdio",
                        "command": "nonexistent_disabled_gwa_xyz",
                        "args": [],
                        "enabled": False,
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    events: list[tuple[str, str]] = []
    reg = ToolRegistry()
    mgr = MCPManager(
        mcp_json,
        reg,
        max_output_bytes=32,
        on_status_change=lambda s: events.append((s.name, s.state)),
    )
    statuses = {s.name: s for s in await mgr.startup()}
    try:
        assert statuses["echo"].state == "connected"
        assert "mcp__echo__echo" in statuses["echo"].tools
        assert statuses["missing_env"].state == "error"
        assert statuses["missing_env"].last_error is not None
        assert "UNSET_SECRET_GWA_XYZ" in statuses["missing_env"].last_error
        assert statuses["broken_bin"].state == "error"
        assert statuses["broken_bin"].last_error
        assert statuses["disabled_srv"].state == "disabled"
        assert ("echo", "connected") in events
        assert ("missing_env", "error") in events

        spec = reg.get("mcp__echo__echo")
        assert spec is not None
        assert spec.source == "mcp:echo"
        assert spec.risk_level == "external"

        # Output truncation works and stays within safe byte bound
        res = await reg.execute("mcp__echo__echo", {"text": "A" * 100})
        assert res.success
        assert res.output.startswith("hi:")
        assert len(res.output.encode("utf-8")) <= 64

        # Tool raising inside remote server converts cleanly to ToolResult(success=False)
        err_res = await reg.execute("mcp__echo__fail_tool", {"reason": "boom"})
        assert not err_res.success
        assert "fail_tool" in err_res.output or "boom" in err_res.output

        # Ensure ${TEST_ECHO_PREFIX} and ${UNSET_SECRET_GWA_XYZ} were never overwritten on disk
        raw_disk = mcp_json.read_text(encoding="utf-8")
        assert "${TEST_ECHO_PREFIX}" in raw_disk
        assert "${UNSET_SECRET_GWA_XYZ}" in raw_disk

        # Hot reload disabling echo unregisters its tools cleanly
        assert mgr.set_enabled("echo", False) is True
        await mgr.reload()
        assert "mcp__echo__echo" not in reg.names()
        after_disable = {s.name: s for s in mgr.list_statuses()}
        assert after_disable["echo"].state == "disabled"

        # Re-enabling and reloading brings the tools back
        assert mgr.set_enabled("echo", True) is True
        await mgr.reload()
        assert "mcp__echo__echo" in reg.names()
    finally:
        await mgr.shutdown()
    assert not any(n.startswith("mcp__") for n in reg.names())


@pytest.mark.asyncio
async def test_mcp_call_timeout_and_test_server_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    srv_script = tmp_path / "echo_srv.py"
    srv_script.write_text(_ECHO_SERVER_CODE, encoding="utf-8")
    monkeypatch.setenv("TEST_PREFIX", "t")

    mcp_json = tmp_path / "mcp.json"
    reg = ToolRegistry()
    mgr = MCPManager(mcp_json, reg)

    cfg = MCPServerConfig(
        transport="stdio",
        command=sys.executable,
        args=[str(srv_script)],
        env={"ECHO_PREFIX": "${TEST_PREFIX}"},
        enabled=True,
        startup_timeout_sec=10.0,
        call_timeout_sec=0.25,
    )
    mgr.save_server("fast", cfg)

    # test_server connects & lists tools without mutating registry
    probe = await mgr.test_server("fast")
    assert probe.state == "connected"
    assert "mcp__fast__echo" in probe.tools
    assert "mcp__fast__echo" not in reg.names()

    # Unknown server test returns error cleanly
    missing = await mgr.test_server("does_not_exist")
    assert missing.state == "error"
    assert missing.last_error and "does_not_exist" in missing.last_error

    # Start server and verify call_timeout_sec is enforced
    await mgr.startup()
    try:
        res = await reg.execute("mcp__fast__slow", {"seconds": 2.0})
        assert not res.success
        assert "timed out" in res.output.lower()
    finally:
        await mgr.shutdown()


def test_mcp_validation_and_crud_preserves_placeholders(tmp_path: Path) -> None:
    mcp_json = tmp_path / "mcp.json"
    reg = ToolRegistry()
    mgr = MCPManager(mcp_json, reg)

    for bad_name in ["", "bad name", "../evil", "a" * 33, "foo:bar", "a.b"]:
        with pytest.raises(ValueError, match="name"):
            mgr.save_server(bad_name, MCPServerConfig(transport="stdio", command="echo"))

    with pytest.raises(ValueError, match="transport"):
        mgr.save_server("srv", MCPServerConfig(transport="ftp", url="ftp://example.com"))

    with pytest.raises(ValueError, match="command"):
        mgr.save_server("srv", MCPServerConfig(transport="stdio", command=""))

    with pytest.raises(ValueError, match="url"):
        mgr.save_server("srv", MCPServerConfig(transport="http", url=""))

    saved = mgr.save_server(
        "remote-docs",
        MCPServerConfig(
            transport="http",
            url="https://example.com/mcp",
            headers={"Authorization": "Bearer ${DOCS_API_TOKEN}"},
        ),
    )
    assert saved.transport == "http"
    assert "${DOCS_API_TOKEN}" in mcp_json.read_text(encoding="utf-8")

    configs = mgr.load_configs()
    assert list(configs.keys()) == ["remote-docs"]
    assert configs["remote-docs"].headers["Authorization"] == "Bearer ${DOCS_API_TOKEN}"

    assert mgr.remove_server("remote-docs") is True
    assert mgr.remove_server("remote-docs") is False
    assert mgr.load_configs() == {}


@pytest.mark.asyncio
async def test_mcp_http_env_expansion_and_missing_header_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp_json = tmp_path / "mcp.json"
    reg = ToolRegistry()
    mgr = MCPManager(mcp_json, reg)
    mgr.save_server(
        "remote",
        MCPServerConfig(
            transport="http",
            url="https://example.com/mcp",
            headers={"Authorization": "Bearer ${REMOTE_TOKEN_GWA}"},
        ),
    )

    monkeypatch.delenv("REMOTE_TOKEN_GWA", raising=False)
    statuses = {s.name: s for s in await mgr.startup()}
    assert statuses["remote"].state == "error"
    assert statuses["remote"].last_error is not None
    assert "REMOTE_TOKEN_GWA" in statuses["remote"].last_error

    # Now set env var and stub streamable_http_client + ClientSession to verify headers expanded only in memory
    captured_headers: dict[str, str] = {}

    class _FakeHttpClient:
        def __init__(self, headers: dict[str, str] | None = None, **_: Any) -> None:
            captured_headers.update(headers or {})

        async def __aenter__(self) -> _FakeHttpClient:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

    @asynccontextmanager
    async def _fake_streamable_http(url: str, *, http_client: Any = None, **_: Any):
        yield (object(), object())

    class _FakeSession:
        def __init__(self, read_stream: Any, write_stream: Any, **_: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def initialize(self) -> None:
            return None

        async def list_tools(self, **_: Any) -> Any:
            tool = types.SimpleNamespace(
                name="search_docs",
                description="Search docs",
                input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
            )
            return types.SimpleNamespace(tools=[tool], next_cursor=None)

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
            return types.SimpleNamespace(
                is_error=False,
                content=[types.SimpleNamespace(type="text", text=f"found:{arguments}")],
                structured_content=None,
            )

    monkeypatch.setenv("REMOTE_TOKEN_GWA", "secret-123")
    monkeypatch.setattr(
        "gwa.mcp.manager._create_http_client",
        lambda headers, timeout_sec: _FakeHttpClient(headers=headers),
    )
    monkeypatch.setattr("gwa.mcp.manager._open_streamable_http", _fake_streamable_http)
    monkeypatch.setattr("gwa.mcp.manager.ClientSession", _FakeSession)

    statuses = {s.name: s for s in await mgr.reload()}
    try:
        assert statuses["remote"].state == "connected", statuses["remote"].last_error
        assert captured_headers["Authorization"] == "Bearer secret-123"
        assert "secret-123" not in mcp_json.read_text(encoding="utf-8")
        assert "${REMOTE_TOKEN_GWA}" in mcp_json.read_text(encoding="utf-8")
        res = await reg.execute("mcp__remote__search_docs", {"q": "gwa"})
        assert res.success and "found:" in res.output
    finally:
        await mgr.shutdown()


def test_serialize_content_blocks_and_utf8_truncation() -> None:
    blocks = [
        types.SimpleNamespace(type="text", text="hello"),
        types.SimpleNamespace(type="image", mime_type="image/png", data="AAAA"),
        types.SimpleNamespace(type="audio", mime_type="audio/mpeg", data="BBBBBB"),
        types.SimpleNamespace(
            type="resource_link",
            name="guide",
            uri="file:///guide.md",
        ),
        types.SimpleNamespace(
            type="resource",
            resource=types.SimpleNamespace(uri="file:///a.txt", mime_type="text/plain", text="resource text"),
        ),
        types.SimpleNamespace(
            type="resource",
            resource=types.SimpleNamespace(uri="file:///b.bin", mime_type="application/octet-stream", blob="12345678"),
        ),
    ]
    result = types.SimpleNamespace(is_error=False, content=blocks, structured_content=None)
    text, is_error = _serialize_call_result(result)
    assert is_error is False
    assert "hello" in text
    assert "[image: image/png" in text
    assert "[audio: audio/mpeg" in text
    assert "file:///guide.md" in text
    assert "resource text" in text
    assert "[binary resource: file:///b.bin" in text

    # Multi-byte UTF-8 truncation must never raise UnicodeDecodeError
    truncated = _truncate_utf8("你好世界" * 10, max_bytes=10)
    truncated.encode("utf-8")
    assert "truncated" in truncated
