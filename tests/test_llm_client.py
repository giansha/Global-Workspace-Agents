from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError, BadRequestError

from gwa.config import GWAConfig
from gwa.llm.client import (
    LLMClient,
    ThinkStreamSplitter,
    TraceLogger,
    parse_tool_arguments,
)


def _make_bad_request(message: str) -> BadRequestError:
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx.Response(400, request=req, json={"error": {"message": message}})
    return BadRequestError(message, response=resp, body=None)


def test_think_stream_splitter_handles_split_and_unclosed_tags():
    """Covers Review Focus #2: split/unclosed <think> across chunks never leaks."""
    splitter = ThinkStreamSplitter()
    chunks = ["Hello ", "<thi", "nk>secret ", "plan</th", "ink>World", "<think>dangling"]
    vis_parts, think_parts = [], []
    for c in chunks:
        v, t = splitter.feed(c)
        vis_parts.append(v)
        think_parts.append(t)
    v_end, t_end = splitter.flush()
    vis_parts.append(v_end)
    think_parts.append(t_end)
    assert "".join(vis_parts) == "Hello World"
    assert "secret plan" in "".join(think_parts)
    assert "dangling" in "".join(think_parts)


def test_think_stream_splitter_char_by_char_and_false_tag_prefixes():
    splitter = ThinkStreamSplitter()
    text = "a < b and <thick>ok</thick> <think>r1</think><think>r2</think>done <thin"
    vis, think = [], []
    for ch in text:
        v, t = splitter.feed(ch)
        vis.append(v)
        think.append(t)
    ve, te = splitter.flush()
    vis.append(ve)
    think.append(te)
    assert "".join(vis) == "a < b and <thick>ok</thick> done <thin"
    assert "".join(think) == "r1r2"


def test_think_stream_splitter_false_close_prefix_inside_think():
    splitter = ThinkStreamSplitter()
    v1, t1 = splitter.feed("<think>3 < 5 and </th")
    v2, t2 = splitter.feed("is is not close</think>after")
    v3, t3 = splitter.flush()
    assert v1 + v2 + v3 == "after"
    assert t1 + t2 + t3 == "3 < 5 and </this is not close"


def test_think_stream_splitter_case_insensitive_tags():
    splitter = ThinkStreamSplitter()
    v1, t1 = splitter.feed("pre<THINK>inner</Think>post")
    v2, t2 = splitter.flush()
    assert v1 + v2 == "prepost"
    assert t1 + t2 == "inner"


def test_parse_tool_arguments_repairs_trailing_comma_and_reports_unfixable():
    """Covers Review Focus #5 (part 2): malformed tool-call JSON repair."""
    parsed, err = parse_tool_arguments('{"query": "test",}')
    assert err is None and parsed == {"query": "test"}

    fenced, err_fenced = parse_tool_arguments('```json\n{"items": [1, 2,],}\n```')
    assert err_fenced is None and fenced == {"items": [1, 2]}

    keep_string, err_str = parse_tool_arguments('{"pattern": "a,}",}')
    assert err_str is None and keep_string == {"pattern": "a,}"}

    empty, err_empty = parse_tool_arguments("   ")
    assert err_empty is None and empty == {}

    non_obj, err_non_obj = parse_tool_arguments("[1, 2, 3]")
    assert non_obj == {} and err_non_obj is not None

    parsed2, err2 = parse_tool_arguments("not json at all")
    assert parsed2 == {} and err2 is not None


def test_trace_logger_writes_jsonl(tmp_path):
    log_path = tmp_path / "logs" / "traces.jsonl"
    logger = TraceLogger(log_path)
    logger.write("llm_call", {"tag": "test", "reasoning": "秘密思考", "content": "hi"})
    logger.write("embed_error", {"error": "boom"})

    lines = log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    rec1 = json.loads(lines[0])
    assert rec1["event_type"] == "llm_call"
    assert rec1["payload"]["reasoning"] == "秘密思考"
    assert "timestamp" in rec1
    rec2 = json.loads(lines[1])
    assert rec2["event_type"] == "embed_error"


@pytest.mark.asyncio
async def test_dashscope_kimi_omits_temperature_but_other_models_keep_it(tmp_path, monkeypatch):
    cfg = GWAConfig(
        agent_home=tmp_path, api_key="sk-test",
        api_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        main_model="kimi-k3.1-pro", fast_model="deepseek-v4.1-flash-1214",
    )
    client = LLMClient(cfg)
    seen = []

    async def fake_create(**kwargs):
        seen.append(kwargs)
        msg = SimpleNamespace(content="ok", reasoning_content=None, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None)

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    await client.chat([{"role": "user", "content": "hi"}], tier="main")
    await client.chat([{"role": "user", "content": "hi"}], tier="fast")
    assert "temperature" not in seen[0]
    assert seen[1]["temperature"] == 0.7
    await client._client.close()


@pytest.mark.asyncio
async def test_client_auto_downgrades_on_400_unknown_thinking_param(tmp_path, monkeypatch):
    """Covers Review Focus #5 (part 1): HTTP 400 on enable_thinking caches fallback to none."""
    cfg = GWAConfig(agent_home=tmp_path, api_key="sk-test", thinking_param_style="auto")
    trace = TraceLogger(tmp_path / "traces.jsonl")
    client = LLMClient(cfg, trace_logger=trace)
    seen_calls = []

    class FakeMsg:
        content = "<think>hidden</think>Visible reply"
        reasoning_content = "extra reason"
        tool_calls = None

    class FakeUsage:
        prompt_tokens = 10
        completion_tokens = 5

    class FakeResp:
        choices = [SimpleNamespace(message=FakeMsg())]
        usage = FakeUsage()

    async def fake_create(**kwargs):
        seen_calls.append(kwargs)
        if "extra_body" in kwargs:
            raise _make_bad_request("unknown parameter enable_thinking")
        return FakeResp()

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    resp = await client.chat([{"role": "user", "content": "hi"}], thinking_mode="off", trace_tag="test")
    assert resp.content == "Visible reply"
    assert "hidden" in resp.reasoning and "extra reason" in resp.reasoning
    assert resp.prompt_tokens == 10 and resp.completion_tokens == 5
    assert client.effective_thinking_style == "none"
    assert len(seen_calls) == 2

    # Trace log must capture stripped reasoning
    trace_rec = json.loads((tmp_path / "traces.jsonl").read_text(encoding="utf-8").strip())
    assert trace_rec["payload"]["trace_tag"] == "test"
    assert "hidden" in trace_rec["payload"]["reasoning"]
    assert trace_rec["payload"]["content"] == "Visible reply"

    # Subsequent call should not pass extra_body
    await client.chat([{"role": "user", "content": "hi2"}], thinking_mode="off")
    assert "extra_body" not in seen_calls[-1]


@pytest.mark.asyncio
async def test_client_reasoning_effort_and_non_streaming_tool_calls(tmp_path, monkeypatch):
    cfg = GWAConfig(
        agent_home=tmp_path,
        api_key="sk-test",
        main_model="main-m",
        fast_model="fast-m",
        thinking_param_style="reasoning_effort",
    )
    client = LLMClient(cfg)
    seen = []

    tc_good = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name="web_search", arguments='{"q": "gwt",}'),
    )
    tc_bad = SimpleNamespace(
        id="call_2",
        function=SimpleNamespace(name="run_shell", arguments="{broken"),
    )

    async def fake_create(**kwargs):
        seen.append(kwargs)
        msg = SimpleNamespace(content="", reasoning_content=None, tool_calls=[tc_good, tc_bad])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg)],
            usage=SimpleNamespace(prompt_tokens=20, completion_tokens=8),
        )

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    resp = await client.chat(
        [{"role": "user", "content": "search"}],
        tier="fast",
        thinking_mode="medium",
        tools=[{"type": "function", "function": {"name": "web_search"}}],
    )
    assert seen[0]["model"] == "fast-m"
    assert seen[0]["reasoning_effort"] == "medium"
    assert resp.model == "fast-m"
    assert len(resp.tool_calls) == 2
    assert resp.tool_calls[0].arguments == {"q": "gwt"}
    assert resp.tool_calls[0].parse_error is None
    assert resp.tool_calls[1].arguments == {}
    assert resp.tool_calls[1].parse_error is not None


@pytest.mark.asyncio
async def test_client_streaming_splits_think_reasoning_content_and_tool_calls(tmp_path, monkeypatch):
    cfg = GWAConfig(agent_home=tmp_path, api_key="sk-test", thinking_param_style="none")
    client = LLMClient(cfg)

    def _chunk(content=None, reasoning_content=None, tool_calls=None, usage=None):
        choices = []
        if content is not None or reasoning_content is not None or tool_calls is not None:
            delta = SimpleNamespace(
                content=content,
                reasoning_content=reasoning_content,
                tool_calls=tool_calls,
            )
            choices = [SimpleNamespace(delta=delta)]
        return SimpleNamespace(choices=choices, usage=usage)

    async def fake_stream():
        yield _chunk(reasoning_content="native ")
        yield _chunk(reasoning_content="cot")
        yield _chunk(content="Hi ")
        yield _chunk(content="<thi")
        yield _chunk(content="nk>tag ")
        yield _chunk(content="thought</th")
        yield _chunk(content="ink>there")
        yield _chunk(
            tool_calls=[
                SimpleNamespace(
                    index=0,
                    id="tc_1",
                    function=SimpleNamespace(name="read_file", arguments='{"path": '),
                )
            ]
        )
        yield _chunk(
            tool_calls=[
                SimpleNamespace(
                    index=0,
                    id=None,
                    function=SimpleNamespace(name=None, arguments='"a.md",}'),
                )
            ]
        )
        yield _chunk(content="<think>unclosed")
        yield _chunk(usage=SimpleNamespace(prompt_tokens=12, completion_tokens=34))

    async def fake_create(**kwargs):
        assert kwargs.get("stream") is True
        return fake_stream()

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)

    visible_events = []
    reasoning_events = []

    async def on_content(tok: str):
        visible_events.append(tok)

    def on_reasoning(tok: str):
        reasoning_events.append(tok)

    resp = await client.chat(
        [{"role": "user", "content": "hello"}],
        on_content=on_content,
        on_reasoning=on_reasoning,
    )
    assert "".join(visible_events) == "Hi there"
    assert resp.content == "Hi there"
    joined_reasoning = "".join(reasoning_events)
    assert "native cot" in joined_reasoning
    assert "tag thought" in joined_reasoning
    assert "unclosed" in joined_reasoning
    assert resp.reasoning == joined_reasoning
    assert resp.prompt_tokens == 12
    assert resp.completion_tokens == 34
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].id == "tc_1"
    assert resp.tool_calls[0].name == "read_file"
    assert resp.tool_calls[0].arguments == {"path": "a.md"}
    assert resp.tool_calls[0].parse_error is None


@pytest.mark.asyncio
async def test_client_streaming_retries_without_stream_options_on_400(tmp_path, monkeypatch):
    cfg = GWAConfig(agent_home=tmp_path, api_key="sk-test", thinking_param_style="none")
    client = LLMClient(cfg)
    calls = []

    async def fake_stream():
        yield SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="ok", reasoning_content=None, tool_calls=None))],
            usage=None,
        )

    async def fake_create(**kwargs):
        calls.append(kwargs)
        if "stream_options" in kwargs:
            raise _make_bad_request("Unrecognized request argument supplied: stream_options")
        return fake_stream()

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    tokens = []
    resp = await client.chat([{"role": "user", "content": "hi"}], on_content=tokens.append)
    assert resp.content == "ok"
    assert "".join(tokens) == "ok"
    assert len(calls) == 2
    assert "stream_options" not in calls[1]


@pytest.mark.asyncio
async def test_client_retries_transient_connection_error(tmp_path, monkeypatch):
    cfg = GWAConfig(agent_home=tmp_path, api_key="sk-test", thinking_param_style="none")
    client = LLMClient(cfg)
    attempts = 0

    async def fake_create(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="recovered", reasoning_content=None, tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    client._retry_base_delay = 0.0
    resp = await client.chat([{"role": "user", "content": "hi"}])
    assert attempts == 3
    assert resp.content == "recovered"


@pytest.mark.asyncio
async def test_embed_returns_none_when_unconfigured_or_error(tmp_path, monkeypatch):
    cfg_no_emb = GWAConfig(agent_home=tmp_path, embedding_model="")
    client_no_emb = LLMClient(cfg_no_emb)
    assert await client_no_emb.embed(["hello"]) is None

    cfg_emb = GWAConfig(agent_home=tmp_path, api_key="sk-test", embedding_model="text-embedding-3-small")
    trace = TraceLogger(tmp_path / "traces.jsonl")
    client_emb = LLMClient(cfg_emb, trace_logger=trace)

    async def fake_embed_ok(**kwargs):
        assert kwargs["model"] == "text-embedding-3-small"
        return SimpleNamespace(
            data=[
                SimpleNamespace(index=1, embedding=[0.0, 1.0]),
                SimpleNamespace(index=0, embedding=[1.0, 0.0]),
            ]
        )

    monkeypatch.setattr(client_emb._client.embeddings, "create", fake_embed_ok)
    vecs = await client_emb.embed(["a", "b"])
    assert vecs == [[1.0, 0.0], [0.0, 1.0]]

    async def fake_embed_err(**kwargs):
        raise RuntimeError("embedding endpoint down")

    monkeypatch.setattr(client_emb._client.embeddings, "create", fake_embed_err)
    assert await client_emb.embed(["a"]) is None
    rec = json.loads((tmp_path / "traces.jsonl").read_text(encoding="utf-8").strip())
    assert rec["event_type"] == "embed_error"
