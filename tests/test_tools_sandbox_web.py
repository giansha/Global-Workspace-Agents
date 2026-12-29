"""Tests for ToolRegistry, sandbox safety, web tools, and cognitive tools."""

from __future__ import annotations

import asyncio
import os
import shlex
import signal
import subprocess
import sys
import time

import httpx
import pytest

from gwa.config import GWAConfig
from gwa.runtime.lock import is_pid_alive
from gwa.storage.db import StateStore
from gwa.tools import (
    ToolRegistry,
    ToolResult,
    ToolSpec,
    build_cognitive_tools,
    build_sandbox_tools,
    build_web_tools,
    extract_readable_text,
)
import gwa.tools.web as web_module


@pytest.mark.asyncio
async def test_registry_schemas_filtering_and_error_handling():
    reg = ToolRegistry()

    async def echo(text: str) -> ToolResult:
        return ToolResult(success=True, output=text, summary=f"echoed {len(text)}")

    def sync_mutator(name: str) -> ToolResult:
        return ToolResult(success=True, output=name, summary="mutated")

    reg.register(
        ToolSpec(
            name="echo",
            description="Echo text",
            parameters={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
            handler=echo,
            mutates_workspace=False,
        )
    )
    reg.register(
        ToolSpec(
            name="mutate",
            description="Mutate workspace",
            parameters={"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
            handler=sync_mutator,
            mutates_workspace=True,
        )
    )

    assert len(reg.openai_schemas()) == 2
    filtered = reg.openai_schemas(allowed_names={"echo"})
    assert [s["function"]["name"] for s in filtered] == ["echo"]
    assert reg.is_workspace_mutating("echo") is False
    assert reg.is_workspace_mutating("mutate") is True
    assert reg.is_workspace_mutating("missing") is False

    ok = await reg.execute("echo", {"text": "hi"})
    assert ok.success is True and ok.output == "hi"

    mut = await reg.execute("mutate", {"name": "a.txt"})
    assert mut.success is True and mut.mutates_workspace is True

    unknown = await reg.execute("nope", {})
    assert unknown.success is False and "unknown" in unknown.output.lower()

    bad_args = await reg.execute("echo", {"wrong": 1})
    assert bad_args.success is False and "invalid arguments" in bad_args.output.lower()


@pytest.mark.asyncio
async def test_sandbox_blocks_traversal_and_symlink_escape(tmp_path):
    """Covers Review Focus #1 (part 1): symlink escape blocked via Path.resolve()."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")
    os.symlink(outside, ws / "escape_link.txt")
    os.symlink(outside_dir, ws / "escape_dir")

    reg = ToolRegistry()
    for t in build_sandbox_tools(ws, GWAConfig(agent_home=tmp_path)):
        reg.register(t)

    r1 = await reg.execute("read_file", {"path": "../secret.txt"})
    assert r1.success is False
    r2 = await reg.execute("read_file", {"path": "escape_link.txt"})
    assert r2.success is False
    r_abs = await reg.execute("read_file", {"path": str(outside)})
    assert r_abs.success is False
    r_write_esc = await reg.execute("write_file", {"path": "escape_dir/pwn.txt", "content": "x"})
    assert r_write_esc.success is False
    assert not (outside_dir / "pwn.txt").exists()

    r3 = await reg.execute("write_file", {"path": "notes/hi.md", "content": "hello"})
    assert r3.success is True
    r4 = await reg.execute("read_file", {"path": "notes/hi.md"})
    assert r4.success is True and r4.output == "hello"

    r_list = await reg.execute("list_files", {})
    assert r_list.success is True
    assert "notes/hi.md" in r_list.output
    assert "escape_link.txt" not in r_list.output
    assert "escape_dir" not in r_list.output


@pytest.mark.asyncio
async def test_run_shell_kills_process_group_on_timeout_and_blocks_denylist(tmp_path, monkeypatch):
    """Covers Review Focus #1 (part 2): timeout kills child process tree cleanly."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.setenv("GWA_API_KEY", "sk-super-secret-do-not-leak")
    monkeypatch.setenv("NO_PROXY", "*")
    cfg = GWAConfig(agent_home=tmp_path, shell_timeout_sec=4, shell_max_output_bytes=200)
    reg = ToolRegistry()
    for t in build_sandbox_tools(ws, cfg):
        reg.register(t)

    for cmd in ("rm -rf /", "sudo ls", "mkfs.ext4 /dev/sda", "dd if=/dev/zero of=/tmp/x", ":(){ :|:& };:"):
        blocked = await reg.execute("run_shell", {"command": cmd})
        assert blocked.success is False and "blocked" in blocked.output.lower()

    def shell_command(*args):
        return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)

    # Each process writes its own PID before sleeping, so the test proves that
    # the runner actually started and killed a child and grandchild.
    sleeper = ws / "sleeper.py"
    sleeper.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        "depth = int(sys.argv[1])\n"
        "pathlib.Path(f'pid-{depth}').write_text(str(os.getpid()))\n"
        "if depth: subprocess.Popen([sys.executable, __file__, str(depth - 1)])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    timed_out = await reg.execute(
        "run_shell",
        {
            "command": shell_command(sys.executable, str(sleeper), "2"),
            "timeout_sec": 4,
        },
    )
    assert timed_out.success is False and "timeout" in timed_out.output.lower()
    pid_files = [ws / f"pid-{depth}" for depth in range(3)]
    all_started = all(path.exists() for path in pid_files)
    pids = [int(path.read_text(encoding="utf-8")) for path in pid_files if path.exists()]
    deadline = time.monotonic() + 3.0
    while any(is_pid_alive(pid) for pid in pids) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    alive = [pid for pid in pids if is_pid_alive(pid)]
    for pid in alive:
        os.kill(pid, signal.SIGTERM)
    assert all_started, "process tree did not fully start"
    assert not alive, f"processes survived timeout: {alive}"

    # Output truncation respects shell_max_output_bytes.
    noisy = await reg.execute("run_shell", {"command": shell_command(sys.executable, "-c", "print('A' * 1000)")})
    assert noisy.success is True
    assert len(noisy.output.encode("utf-8")) <= 200
    assert "truncated" in noisy.output

    # Minimal environment does not leak API keys.
    env_check = await reg.execute("run_shell", {"command": shell_command(sys.executable, "-c", "import os; print(os.environ.get('GWA_API_KEY', 'MISSING'))")})
    assert env_check.success is True and "MISSING" in env_check.output
    proxy_check = await reg.execute("run_shell", {"command": shell_command(sys.executable, "-c", "import os; print(os.environ.get('NO_PROXY', 'MISSING'))")})
    assert proxy_check.success is True and proxy_check.output.strip() == "*"

    ok = await reg.execute("run_shell", {"command": shell_command(sys.executable, "-c", "print(2+2)")})
    assert ok.success is True and "4" in ok.output


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="Windows job object behavior")
async def test_windows_shell_cancellation_kills_descendants(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    script = ws / "tree.py"
    script.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        "depth = int(sys.argv[1])\n"
        "pathlib.Path(f'pid-{depth}').write_text(str(os.getpid()))\n"
        "if depth: subprocess.Popen([sys.executable, __file__, str(depth - 1)])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    reg = ToolRegistry()
    for tool in build_sandbox_tools(ws, GWAConfig(agent_home=tmp_path, shell_timeout_sec=20)):
        reg.register(tool)
    task = asyncio.create_task(reg.execute(
        "run_shell", {"command": subprocess.list2cmdline([sys.executable, str(script), "2"])}
    ))
    pid_files = [ws / f"pid-{depth}" for depth in range(3)]
    pids = []
    try:
        deadline = time.monotonic() + 10
        while not all(path.exists() for path in pid_files) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert all(path.exists() for path in pid_files), "process tree did not fully start"
        pids = [int(path.read_text(encoding="utf-8")) for path in pid_files]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        deadline = time.monotonic() + 3
        while any(is_pid_alive(pid) for pid in pids) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert not [pid for pid in pids if is_pid_alive(pid)]
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for pid in pids:
            if is_pid_alive(pid):
                os.kill(pid, signal.SIGTERM)


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="Windows job object behavior")
async def test_windows_shell_exit_kills_remaining_descendant(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    script = ws / "background.py"
    script.write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "pathlib.Path('child.pid').write_text(str(child.pid))\n",
        encoding="utf-8",
    )
    reg = ToolRegistry()
    for tool in build_sandbox_tools(ws, GWAConfig(agent_home=tmp_path, shell_timeout_sec=10)):
        reg.register(tool)
    result = await reg.execute(
        "run_shell", {"command": subprocess.list2cmdline([sys.executable, str(script)])}
    )
    assert result.success, result.output
    child = int((ws / "child.pid").read_text(encoding="utf-8"))
    deadline = time.monotonic() + 3
    while is_pid_alive(child) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    alive = is_pid_alive(child)
    if alive:
        os.kill(child, signal.SIGTERM)
    assert not alive


@pytest.mark.asyncio
async def test_run_shell_allow_unsafe_bypasses_denylist(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    cfg = GWAConfig(agent_home=tmp_path, shell_allow_unsafe=True)
    reg = ToolRegistry()
    for t in build_sandbox_tools(ws, cfg):
        reg.register(t)
    # Safe echo containing a denylisted pattern runs when shell_allow_unsafe=True.
    res = await reg.execute("run_shell", {"command": "echo 'sudo test'"})
    assert res.success is True and "sudo test" in res.output


def test_web_fetch_extract_readable_text_strips_scripts_and_truncates():
    html = (
        "<html><head><style>body{}</style><script>alert(1)</script></head>"
        "<body><nav>Menu</nav><main><h1>Title</h1><p>Real article text.</p></main>"
        "<footer>Copyright</footer></body></html>"
    )
    text = extract_readable_text(html, max_chars=100)
    assert "Real article text." in text
    assert "alert(1)" not in text
    assert "Menu" not in text
    assert "Copyright" not in text

    long_html = "<main><p>" + ("word " * 200) + "</p></main>"
    truncated = extract_readable_text(long_html, max_chars=80)
    assert len(truncated) <= 80
    assert "truncated" in truncated


@pytest.mark.asyncio
async def test_web_search_tavily_and_ddgs_fallback(tmp_path, monkeypatch):
    tavily_calls = []
    ddgs_calls = []

    def fake_tavily(api_key, query, max_results):
        tavily_calls.append((api_key, query, max_results))
        return [{"title": "T1", "url": "https://example.com/t1", "snippet": "from tavily"}]

    def fake_ddgs(query, max_results):
        ddgs_calls.append((query, max_results))
        return [{"title": "D1", "url": "https://example.com/d1", "snippet": "from ddgs"}]

    monkeypatch.setattr(web_module, "_search_tavily_sync", fake_tavily)
    monkeypatch.setattr(web_module, "_search_ddgs_sync", fake_ddgs)

    # 1. With Tavily key -> prefers Tavily
    reg_tavily = ToolRegistry()
    for t in build_web_tools(GWAConfig(agent_home=tmp_path, tavily_api_key="tvly-test")):
        reg_tavily.register(t)
    r1 = await reg_tavily.execute("web_search", {"query": "gwt", "max_results": 3})
    assert r1.success is True
    assert r1.data["provider"] == "tavily"
    assert "from tavily" in r1.output
    assert len(tavily_calls) == 1 and len(ddgs_calls) == 0

    # 2. Without Tavily key -> uses ddgs
    reg_ddgs = ToolRegistry()
    for t in build_web_tools(GWAConfig(agent_home=tmp_path, tavily_api_key="")):
        reg_ddgs.register(t)
    r2 = await reg_ddgs.execute("web_search", {"query": "rust", "max_results": 2})
    assert r2.success is True
    assert r2.data["provider"] == "ddgs"
    assert "from ddgs" in r2.output
    assert len(ddgs_calls) == 1

    # 3. Tavily raises -> falls back cleanly to ddgs
    def broken_tavily(api_key, query, max_results):
        raise RuntimeError("quota exceeded")

    monkeypatch.setattr(web_module, "_search_tavily_sync", broken_tavily)
    r3 = await reg_tavily.execute("web_search", {"query": "python"})
    assert r3.success is True
    assert r3.data["provider"] == "ddgs"

    # 4. Both fail -> graceful error ToolResult
    def broken_ddgs(query, max_results):
        raise RuntimeError("network offline")

    monkeypatch.setattr(web_module, "_search_ddgs_sync", broken_ddgs)
    r4 = await reg_tavily.execute("web_search", {"query": "offline"})
    assert r4.success is False
    assert "tavily" in r4.output and "ddgs" in r4.output


@pytest.mark.asyncio
async def test_web_fetch_async_client_and_scheme_validation(tmp_path, monkeypatch):
    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url):
            req = httpx.Request("GET", url)
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="<html><script>bad()</script><article><p>Fetched body.</p></article></html>",
                request=req,
            )

    monkeypatch.setattr(web_module.httpx, "AsyncClient", FakeAsyncClient)
    reg = ToolRegistry()
    for t in build_web_tools(GWAConfig(agent_home=tmp_path)):
        reg.register(t)

    bad = await reg.execute("web_fetch", {"url": "file:///etc/passwd"})
    assert bad.success is False

    ok = await reg.execute("web_fetch", {"url": "https://example.com/article", "max_chars": 500})
    assert ok.success is True
    assert "Fetched body." in ok.output
    assert "bad()" not in ok.output


@pytest.mark.asyncio
async def test_cognitive_tools_manage_threads_and_proactive_message(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    delivered = []

    async def on_msg(entry):
        delivered.append(entry)

    reg = ToolRegistry()
    for t in build_cognitive_tools(store, on_proactive_message=on_msg):
        reg.register(t)

    res = await reg.execute("manage_thread", {"action": "create", "title": "Rust", "question": "Why borrow checker?"})
    assert res.success is True and len(store.list_threads("active")) == 1
    tid = res.data["thread_id"]

    step_res = await reg.execute("manage_thread", {"action": "step", "thread_id": tid})
    assert step_res.success is True and step_res.data["steps_taken"] == 1

    upd_res = await reg.execute("manage_thread", {"action": "update", "thread_id": tid, "salience": 0.9})
    assert upd_res.success is True and store.list_threads("active")[0].salience == pytest.approx(0.9)

    park_res = await reg.execute("manage_thread", {"action": "park", "thread_id": tid})
    assert park_res.success is True and len(store.list_threads("active")) == 0

    resolve_res = await reg.execute("manage_thread", {"action": "resolve", "thread_id": tid})
    assert resolve_res.success is True and store.list_threads("resolved")[0].id == tid

    b1 = await reg.execute(
        "update_belief",
        {"topic": "rust", "statement": "User likes Rust", "provenance": "user_stated", "confidence": 0.95},
    )
    assert b1.success is True
    b2 = await reg.execute(
        "update_belief",
        {"topic": "rust", "statement": "Maybe user hates Rust", "provenance": "self_inferred", "confidence": 0.9},
    )
    assert b2.success is False and "provenance guard" in b2.output.lower()
    assert store.list_beliefs()[0].statement == "User likes Rust"

    u1 = await reg.execute(
        "update_user_model",
        {"key": "city", "value": "Tokyo", "provenance": "user_stated", "confidence": 1.0},
    )
    assert u1.success is True
    u2 = await reg.execute(
        "update_user_model",
        {"key": "city", "value": "Osaka", "provenance": "self_inferred", "confidence": 0.8},
    )
    assert u2.success is False and "provenance guard" in u2.output.lower()
    assert store.list_user_facts()[0].value == "Tokyo"

    msg_res = await reg.execute("message_user", {"content": "刚看到个有意思的对比，想听听你怎么看", "thread_id": tid})
    assert msg_res.success is True and len(delivered) == 1
    assert store.get_undelivered_proactive()[0].origin == "proactive_outreach"


@pytest.mark.asyncio
async def test_web_search_ddgs_no_results_retries_and_returns_empty_not_error(tmp_path, monkeypatch):
    backends_seen: list[str] = []

    class FakeDDGS:
        def __init__(self, proxy=None, timeout=None):
            self.proxy = proxy
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def text(self, query, max_results=5, backend="auto"):
            backends_seen.append(backend)
            if backend == "auto":
                raise RuntimeError("No results found.")
            return [{"title": "考古进展", "href": "https://example.com/bone", "body": "14万年前骨骼研究"}]

    import types

    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=FakeDDGS))
    reg = ToolRegistry()
    for t in build_web_tools(GWAConfig(agent_home=tmp_path)):
        reg.register(t)

    res = await reg.execute("web_search", {"query": "14万年前 骨头 考古", "max_results": 3})
    assert res.success is True
    assert res.data["provider"] == "ddgs"
    assert len(res.data["results"]) == 1
    assert backends_seen == ["auto", web_module._DDGS_FALLBACK_BACKEND]

    # When fallback backend also reports "No results found.", return success=True with 0 results (not hard error)
    class EmptyDDGS(FakeDDGS):
        def text(self, query, max_results=5, backend="auto"):
            raise RuntimeError("No results found.")

    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=EmptyDDGS))
    empty_res = await reg.execute("web_search", {"query": "zzzyyyxxx-no-hits"})
    assert empty_res.success is True
    assert empty_res.data["results"] == []
    assert "No web results found" in empty_res.output


@pytest.mark.asyncio
async def test_web_search_multi_provider_routing_and_toml_config(tmp_path, monkeypatch):
    from gwa.config import load_config

    (tmp_path / "config.toml").write_text(
        '[search]\nprovider = "brave"\nbrave_api_key = "bsa-secret"\nproxy = "http://127.0.0.1:7890"\n',
        encoding="utf-8",
    )
    cfg = load_config(agent_home=tmp_path)
    assert cfg.search_provider == "brave"
    assert cfg.brave_api_key == "bsa-secret"
    assert cfg.search_proxy == "http://127.0.0.1:7890"

    seen: list[tuple[str, str, str | None]] = []

    async def fake_brave(api_key, query, max_results, proxy=None):
        seen.append(("brave", api_key, proxy))
        return [{"title": "Brave Hit", "url": "https://brave.test/1", "snippet": "via brave"}]

    async def fake_serper(api_key, query, max_results, proxy=None):
        seen.append(("serper", api_key, proxy))
        return [{"title": "Serper Hit", "url": "https://serper.test/1", "snippet": "via serper"}]

    async def fake_searxng(base_url, query, max_results, proxy=None):
        seen.append(("searxng", base_url, proxy))
        return [{"title": "SearXNG Hit", "url": "https://searx.test/1", "snippet": "via searxng"}]

    monkeypatch.setattr(web_module, "_search_brave_async", fake_brave)
    monkeypatch.setattr(web_module, "_search_serper_async", fake_serper)
    monkeypatch.setattr(web_module, "_search_searxng_async", fake_searxng)

    reg_brave = ToolRegistry()
    for t in build_web_tools(cfg):
        reg_brave.register(t)
    r_b = await reg_brave.execute("web_search", {"query": "archaeology"})
    assert r_b.success and r_b.data["provider"] == "brave" and "via brave" in r_b.output
    assert seen[-1] == ("brave", "bsa-secret", "http://127.0.0.1:7890")

    reg_serper = ToolRegistry()
    for t in build_web_tools(GWAConfig(agent_home=tmp_path, search_provider="auto", serper_api_key="srp-1")):
        reg_serper.register(t)
    r_s = await reg_serper.execute("web_search", {"query": "archaeology"})
    assert r_s.success and r_s.data["provider"] == "serper" and "via serper" in r_s.output

    reg_searx = ToolRegistry()
    for t in build_web_tools(GWAConfig(agent_home=tmp_path, search_provider="searxng", searxng_url="http://127.0.0.1:8080")):
        reg_searx.register(t)
    r_x = await reg_searx.execute("web_search", {"query": "archaeology"})
    assert r_x.success and r_x.data["provider"] == "searxng" and "via searxng" in r_x.output

    # Explicit provider missing key -> actionable config error
    reg_missing = ToolRegistry()
    for t in build_web_tools(GWAConfig(agent_home=tmp_path, search_provider="brave", brave_api_key="")):
        reg_missing.register(t)
    r_err = await reg_missing.execute("web_search", {"query": "archaeology"})
    assert not r_err.success and "GWA_BRAVE_API_KEY" in r_err.output

