import asyncio
import os
import pytest

from gwa.config import GWAConfig
from gwa.llm.client import LLMResponse, ToolCallRequest
from gwa.cognition.engine import CognitiveEngine, EngineEvent


class ScriptedLLM:
    def __init__(self, handler):
        self._handler = handler

    async def chat(self, messages, **kwargs):
        return await self._handler(messages, kwargs)

    async def embed(self, texts):
        return None


@pytest.mark.asyncio
async def test_system1_streams_immediately_without_leaking_cot(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")
    streamed = []

    async def handler(messages, kwargs):
        assert kwargs["thinking_mode"] == "off"
        tool_names = {t["function"]["name"] for t in (kwargs.get("tools") or [])}
        assert "message_user" not in tool_names
        if kwargs.get("on_content"):
            await kwargs["on_content"]("你好呀！")
        if kwargs.get("on_reasoning"):
            await kwargs["on_reasoning"]("SECRET_COT")
        return LLMResponse(
            content="你好呀！",
            reasoning="SECRET_COT",
            tool_calls=[],
            prompt_tokens=20,
            completion_tokens=5,
            model="main",
        )

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    sub = engine.subscribe()
    reply = await engine.handle_user_message(
        "嗨",
        on_token=lambda tok: streamed.append(tok) or asyncio.sleep(0),
    )
    assert reply.content == "你好呀！"
    assert reply.origin == "reactive_reply"
    assert "".join(streamed) == "你好呀！"

    dialogue = engine.store.get_recent_dialogue()
    assert len(dialogue) == 2
    assert all("SECRET_COT" not in d.content for d in dialogue)
    assert all("SECRET_COT" not in i.content for i in engine.store.get_recent_inner())

    # Subconscious CoT should appear only as a thinking debug event.
    events = []
    while not sub.empty():
        events.append(sub.get_nowait())
    thinking_events = [e for e in events if e.type == "thinking"]
    assert any("SECRET_COT" in e.payload.get("reasoning", "") for e in thinking_events)
    assert engine.store.get_daily_tokens() == 25
    assert engine.interaction_epoch == 1


@pytest.mark.asyncio
async def test_epoch_fencing_suppresses_stale_proactive_message_when_user_interrupts(tmp_path):
    """Covers Review Focus #3: concurrent System 1 arrival suppresses System 2 message_user
    while preserving already-completed action_log observations."""
    cfg = GWAConfig(agent_home=tmp_path / "home", social_cooldown_sec=0, proactive_threshold=0.1)
    exec_step2_started = asyncio.Event()
    allow_exec_finish = asyncio.Event()
    exec_calls = 0

    async def handler(messages, kwargs):
        nonlocal exec_calls
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(
                content='{"urge_score": 0.9, "proposal": "Share finding", "target_thread_id": null, "grounding_ref": "obs"}',
                reasoning="",
                tool_calls=[],
                prompt_tokens=5,
                completion_tokens=5,
                model="fast",
            )
        if tag == "system2_executive":
            # Verify System 2 never fabricates a fake role="user" chat turn.
            assert all(m["role"] != "user" for m in messages)
            exec_calls += 1
            if exec_calls == 1:
                return LLMResponse(
                    content="Inspect workspace before reaching out",
                    reasoning="",
                    tool_calls=[
                        ToolCallRequest(
                            id="tc0",
                            name="list_files",
                            arguments={},
                            raw_arguments="{}",
                        )
                    ],
                    prompt_tokens=10,
                    completion_tokens=5,
                    model="main",
                )
            exec_step2_started.set()
            await allow_exec_finish.wait()
            return LLMResponse(
                content="Decided to talk to user",
                reasoning="thinking...",
                tool_calls=[
                    ToolCallRequest(
                        id="tc1",
                        name="message_user",
                        arguments={"content": "Stale opener"},
                        raw_arguments='{"content":"Stale opener"}',
                    )
                ],
                prompt_tokens=10,
                completion_tokens=10,
                model="main",
            )
        return LLMResponse(
            content="即时回复用户",
            reasoning="",
            tool_calls=[],
            prompt_tokens=10,
            completion_tokens=5,
            model="main",
        )

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    sub = engine.subscribe()
    # Seed a grounded observation + high social urge so Proactive Gate opens
    engine.store.append_action("autonomous", "web_search", "{}", "Found cool result", "raw", True, 0.9, 50)
    d = engine.store.get_drives()
    d.social_urge = 0.8
    engine.store.save_drives(d)

    s2_task = asyncio.create_task(engine.run_autonomous_cycle(force=True))
    await asyncio.wait_for(exec_step2_started.wait(), timeout=2.0)

    # System 1 MUST finish immediately without waiting for System 2!
    reply = await asyncio.wait_for(engine.handle_user_message("在吗？"), timeout=1.0)
    assert reply.content == "即时回复用户"

    # Now let System 2 finish; its stale message_user MUST be suppressed
    allow_exec_finish.set()
    result = await s2_task
    assert result["suppressed_proactive"] is True
    assert result["spoke_to_user"] is False
    assert all(m.content != "Stale opener" for m in engine.store.get_recent_dialogue())
    assert len(engine.store.get_undelivered_proactive()) == 0

    # Completed step-1 observation MUST persist safely in action_log
    actions = engine.store.get_recent_actions(limit=10)
    assert any(a.tool_name == "list_files" and a.channel == "autonomous" for a in actions)

    # No proactive_message event should have been broadcast for the suppressed call
    events = []
    while not sub.empty():
        events.append(sub.get_nowait())
    assert not any(e.type == "proactive_message" for e in events)


@pytest.mark.asyncio
async def test_system1_bounded_tool_loop_and_workspace_lock_scope(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")
    s1_calls = 0

    async def handler(messages, kwargs):
        nonlocal s1_calls
        s1_calls += 1
        tool_names = {t["function"]["name"] for t in (kwargs.get("tools") or [])}
        assert "message_user" not in tool_names

        if s1_calls == 1:
            # First step: try mutating tool (must acquire workspace_lock) + hallucinated message_user (must be blocked)
            return LLMResponse(
                content="",
                reasoning="",
                tool_calls=[
                    ToolCallRequest(
                        id="t1",
                        name="write_file",
                        arguments={"path": "notes/test.md", "content": "ok"},
                        raw_arguments='{"path":"notes/test.md","content":"ok"}',
                    ),
                    ToolCallRequest(
                        id="t2",
                        name="message_user",
                        arguments={"content": "should not send"},
                        raw_arguments='{"content":"should not send"}',
                    ),
                ],
                prompt_tokens=10,
                completion_tokens=10,
                model="main",
            )
        # Keep requesting read-only tool calls forever to test the max=5 step bound
        return LLMResponse(
            content=f"step-{s1_calls}",
            reasoning="",
            tool_calls=[
                ToolCallRequest(
                    id=f"r{s1_calls}",
                    name="list_files",
                    arguments={},
                    raw_arguments="{}",
                )
            ],
            prompt_tokens=5,
            completion_tokens=5,
            model="main",
        )

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))

    # Track whether _workspace_lock is held during each tool execution
    lock_states = {}
    orig_execute = engine.registry.execute

    async def spy_execute(name, arguments=None):
        lock_states.setdefault(name, []).append(engine._workspace_lock.locked())
        return await orig_execute(name, arguments)

    engine.registry.execute = spy_execute

    reply = await engine.handle_user_message("写个笔记")
    # Bounded to 5 LLM turns max
    assert s1_calls == 5
    assert reply.content == "step-5"
    assert lock_states["write_file"] == [True]
    assert all(state is False for state in lock_states["list_files"])
    assert "message_user" not in lock_states
    assert (engine.workspace_dir / "notes" / "test.md").read_text(encoding="utf-8") == "ok"
    assert all(m.content != "should not send" for m in engine.store.get_recent_dialogue())


@pytest.mark.asyncio
async def test_system2_triggers_consolidation_when_pressure_reaches_one(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home", consolidation_event_threshold=2)
    seen_tags = []

    async def handler(messages, kwargs):
        seen_tags.append(kwargs.get("trace_tag", ""))
        return LLMResponse(
            content='{"episodes": [{"summary": "整理了一条沙箱发现", "provenance": "external_observed", "confidence": 0.9}], "beliefs": [], "user_facts": []}',
            reasoning="",
            tool_calls=[],
            prompt_tokens=10,
            completion_tokens=10,
            model="fast",
        )

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    sub = engine.subscribe()
    engine.store.append_inner("decision", "思考 A")
    engine.store.append_action("autonomous", "web_search", "{}", "结果 B", "raw", True, 0.7, 40)

    res = await engine.run_autonomous_cycle(force=False)
    assert res["status"] == "consolidated"
    assert res["consolidation"]["episodes_created"] == 1
    assert seen_tags == ["consolidation"]
    assert engine.store.get_drives().consolidation_pressure == 0.0
    uncons = engine.store.get_unconsolidated_events()
    assert len(uncons["inner"]) == 0 and len(uncons["actions"]) == 0

    events = []
    while not sub.empty():
        events.append(sub.get_nowait())
    assert any(e.type == "consolidation" for e in events)
    assert any(e.type == "drive_update" for e in events)


@pytest.mark.asyncio
async def test_system2_respects_budget_guardrails_unless_forced(tmp_path):
    cfg = GWAConfig(
        agent_home=tmp_path / "home",
        max_autonomous_cycles_per_hour=1,
        max_daily_tokens=100,
    )
    llm_calls = 0

    async def handler(messages, kwargs):
        nonlocal llm_calls
        llm_calls += 1
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(
                content='{"urge_score": 0.2, "proposal": "rest", "target_thread_id": null, "grounding_ref": ""}',
                reasoning="",
                tool_calls=[],
                prompt_tokens=5,
                completion_tokens=5,
                model="fast",
            )
        return LLMResponse(
            content="Resting quietly.",
            reasoning="",
            tool_calls=[],
            prompt_tokens=5,
            completion_tokens=5,
            model="main",
        )

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))

    # Hourly cycle cap blocks non-forced run
    engine.store.record_autonomous_cycle()
    r_hourly = await engine.run_autonomous_cycle(force=False)
    assert r_hourly["status"] == "skipped"
    assert r_hourly["reason"] == "hourly_cycle_budget"
    assert llm_calls == 0

    # Daily token cap blocks non-forced run
    cfg2 = GWAConfig(
        agent_home=tmp_path / "home2",
        max_autonomous_cycles_per_hour=20,
        max_daily_tokens=100,
    )
    engine2 = CognitiveEngine(cfg2, llm=ScriptedLLM(handler))
    engine2.store.record_token_usage(120, 0)
    r_tokens = await engine2.run_autonomous_cycle(force=False)
    assert r_tokens["status"] == "skipped"
    assert r_tokens["reason"] == "daily_token_budget"
    assert llm_calls == 0

    # force=True bypasses budget guardrails
    r_forced = await engine2.run_autonomous_cycle(force=True)
    assert r_forced["status"] == "completed"
    assert llm_calls > 0


@pytest.mark.asyncio
async def test_system2_hides_message_user_when_gate_closed_and_sends_when_open(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home", social_cooldown_sec=0, proactive_threshold=0.5)
    seen_s2_tools = []
    send_proactive = False

    async def handler(messages, kwargs):
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(
                content='{"urge_score": 0.8, "proposal": "act", "target_thread_id": null, "grounding_ref": "obs"}',
                reasoning="",
                tool_calls=[],
                prompt_tokens=5,
                completion_tokens=5,
                model="fast",
            )
        if tag == "system2_executive":
            names = {t["function"]["name"] for t in (kwargs.get("tools") or [])}
            seen_s2_tools.append(names)
            if send_proactive and len(seen_s2_tools) == 2:
                return LLMResponse(
                    content="Sharing a concrete discovery",
                    reasoning="",
                    tool_calls=[
                        ToolCallRequest(
                            id="p1",
                            name="message_user",
                            arguments={"content": "刚查到一个有意思的实验结果"},
                            raw_arguments='{"content":"刚查到一个有意思的实验结果"}',
                        )
                    ],
                    prompt_tokens=10,
                    completion_tokens=10,
                    model="main",
                )
            return LLMResponse(
                content="No outreach needed",
                reasoning="",
                tool_calls=[],
                prompt_tokens=5,
                completion_tokens=5,
                model="main",
            )
        return LLMResponse(content="", reasoning="", tool_calls=[], prompt_tokens=0, completion_tokens=0, model="main")

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    sub = engine.subscribe()

    # Gate closed (low social_urge & no grounded discovery)
    await engine.run_autonomous_cycle(force=True)
    assert "message_user" not in seen_s2_tools[0]

    # Gate open (grounded observation + high social_urge)
    send_proactive = True
    engine.store.append_action("autonomous", "web_search", "{}", "Cool finding", "raw", True, 0.9, 25)
    d = engine.store.get_drives()
    d.social_urge = 0.85
    engine.store.save_drives(d)

    res = await engine.run_autonomous_cycle(force=True)
    assert "message_user" in seen_s2_tools[1]
    assert res["spoke_to_user"] is True
    assert res["suppressed_proactive"] is False
    undelivered = engine.store.get_undelivered_proactive()
    assert len(undelivered) == 1
    assert undelivered[0].content == "刚查到一个有意思的实验结果"

    events = []
    while not sub.empty():
        events.append(sub.get_nowait())
    assert any(e.type == "proactive_message" for e in events)
    assert any(e.type == "impulse" for e in events)
    assert any(e.type == "ignition" for e in events)


@pytest.mark.asyncio
async def test_subscribe_unsubscribe_broadcast_and_state_snapshot(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")

    async def handler(messages, kwargs):
        return LLMResponse(content="hi", reasoning="", tool_calls=[], prompt_tokens=5, completion_tokens=5, model="main")

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    q1 = engine.subscribe()
    q2 = engine.subscribe()
    engine.unsubscribe(q2)

    # Create a normal workspace file and an escaping symlink
    (engine.workspace_dir / "notes" / "memo.md").write_text("note", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    os.symlink(outside, engine.workspace_dir / "escape.txt")

    engine._emit("drive_update", {"curiosity": 0.5})
    assert isinstance(q1.get_nowait(), EngineEvent)
    assert q2.empty()

    snap = engine.get_state_snapshot()
    for key in (
        "drives",
        "active_threads",
        "beliefs",
        "user_facts",
        "daily_tokens",
        "hourly_cycles",
        "workspace_files",
    ):
        assert key in snap
    assert "notes/memo.md" in snap["workspace_files"]
    assert "escape.txt" not in snap["workspace_files"]
    assert len(snap["active_threads"]) == 3


@pytest.mark.asyncio
async def test_system1_forces_no_tool_wrapup_when_tool_loop_ends_empty(tmp_path):
    """Regression: exhausting 5 tool steps with empty content must still reply via wrap-up."""
    cfg = GWAConfig(agent_home=tmp_path / "home")
    calls = []

    async def handler(messages, kwargs):
        calls.append((kwargs.get("trace_tag"), kwargs.get("tools")))
        if kwargs.get("tools") is not None:
            return LLMResponse(
                content="",
                reasoning="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"tc-{len(calls)}",
                        name="list_files",
                        arguments={},
                        raw_arguments="{}",
                    )
                ],
                prompt_tokens=5,
                completion_tokens=5,
                model="main",
            )
        return LLMResponse(
            content="我刚整理好沙箱，现在回复你！",
            reasoning="",
            tool_calls=[],
            prompt_tokens=5,
            completion_tokens=5,
            model="main",
        )

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    reply = await engine.handle_user_message("你在干嘛？")
    assert len(calls) == 6
    assert calls[-1] == ("system1_chat_wrapup", None)
    assert reply.content == "我刚整理好沙箱，现在回复你！"


@pytest.mark.asyncio
async def test_system2_populates_inner_stream_on_tool_only_cycle_and_defers_consolidation_for_open_gate(tmp_path):
    """Regression: tool-only Executive still writes inner_stream, open Proactive Gate takes priority over consolidation, and dotdirs are hidden."""
    cfg = GWAConfig(
        agent_home=tmp_path / "home",
        consolidation_event_threshold=2,
        social_cooldown_sec=0,
        proactive_threshold=0.5,
    )
    (tmp_path / "home" / "workspace" / ".cache" / "pip").mkdir(parents=True, exist_ok=True)
    (tmp_path / "home" / "workspace" / ".cache" / "pip" / "junk.bin").write_text("x", encoding="utf-8")

    exec_calls = 0

    async def handler(messages, kwargs):
        nonlocal exec_calls
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(
                content='{"urge_score": 0.9, "proposal": "Share discovery", "target_thread_id": "seed-world", "grounding_ref": "obs"}',
                reasoning="",
                tool_calls=[],
                prompt_tokens=5,
                completion_tokens=5,
                model="fast",
            )
        exec_calls += 1
        if exec_calls == 1:
            return LLMResponse(
                content="",
                reasoning="private scratchpad",
                tool_calls=[
                    ToolCallRequest(
                        id="p1",
                        name="message_user",
                        arguments={"content": "刚看到个超有意思的新研究"},
                        raw_arguments='{"content":"刚看到个超有意思的新研究"}',
                    ),
                    ToolCallRequest(
                        id="p2",
                        name="message_user",
                        arguments={"content": "重复的第二条不该发出"},
                        raw_arguments='{"content":"重复的第二条不该发出"}',
                    ),
                ],
                prompt_tokens=10,
                completion_tokens=10,
                model="main",
            )
        return LLMResponse(
            content="",
            reasoning="",
            tool_calls=[],
            prompt_tokens=5,
            completion_tokens=5,
            model="main",
        )

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    sub = engine.subscribe()
    # Trigger BOTH consolidation_pressure=1.0 AND open Proactive Gate
    engine.store.append_action("autonomous", "web_search", "{}", "Finding 1", "raw", True, 0.9, 20)
    engine.store.append_action("autonomous", "web_fetch", "{}", "Finding 2", "raw", True, 0.85, 20)
    d = engine.store.get_drives()
    d.social_urge = 0.8
    engine.store.save_drives(d)

    res = await engine.run_autonomous_cycle(force=True)
    assert res["status"] == "completed"
    assert res["spoke_to_user"] is True
    # Only ONE proactive message may be sent per cycle
    assert len(engine.store.get_undelivered_proactive()) == 1
    # inner_stream must NOT be empty even though Executive returned content=""
    inner = engine.store.get_recent_inner(limit=5)
    assert len(inner) == 1
    assert "Share discovery" in inner[0].content
    # Dotfiles in .cache/ must be hidden from workspace_files
    snap = engine.get_state_snapshot()
    assert not any(".cache" in f for f in snap["workspace_files"])
    # Aggregated thinking event must include trace_tag
    events = []
    while not sub.empty():
        events.append(sub.get_nowait())
    thinking = [e for e in events if e.type == "thinking"]
    assert len(thinking) == 1
    assert thinking[0].payload["trace_tag"] == "system2_executive"


@pytest.mark.asyncio
async def test_system1_sees_in_flight_system2_activity_and_tool_arguments_immediately(tmp_path):
    """When System 2 is mid-tool execution, concurrent System 1 chat must immediately see
    the live direction, reason, and running tool arguments without waiting for cycle completion."""
    from gwa.tools.registry import ToolResult, ToolSpec

    cfg = GWAConfig(agent_home=tmp_path / "home")
    tool_started = asyncio.Event()
    release_tool = asyncio.Event()
    captured_s1_system_prompt: list[str] = []

    async def handler(messages, kwargs):
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(
                content='{"urge_score": 0.85, "proposal": "Check archaeology news", "target_thread_id": null, "grounding_ref": "seed"}',
                reasoning="",
                tool_calls=[],
                prompt_tokens=5,
                completion_tokens=5,
                model="fast",
            )
        if tag == "system2_executive":
            return LLMResponse(
                content='<activity>{"direction":"核实14万年前骨骼新闻","reason":"刚看到线索，想确认原始论文"}</activity>',
                reasoning="",
                tool_calls=[
                    ToolCallRequest(
                        id="tc-slow",
                        name="web_search",
                        arguments={"query": "14万年前 爪哇岛 古人类骨骼"},
                        raw_arguments='{"query":"14万年前 爪哇岛 古人类骨骼"}',
                    )
                ],
                prompt_tokens=10,
                completion_tokens=10,
                model="main",
            )
        if tag == "system1_chat":
            captured_s1_system_prompt.append(messages[0]["content"])
            return LLMResponse(
                content="我此刻正在后台核实14万年前爪哇岛古人类骨骼的新闻呢。",
                reasoning="",
                tool_calls=[],
                prompt_tokens=10,
                completion_tokens=10,
                model="main",
            )
        return LLMResponse(content="", reasoning="", tool_calls=[], prompt_tokens=1, completion_tokens=1, model="main")

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))

    async def slow_web_search(query: str, max_results: int = 5) -> ToolResult:
        tool_started.set()
        await release_tool.wait()
        return ToolResult(
            success=True,
            output=f"Found paper for {query}",
            summary=f"web_search '{query}' -> 1 result",
            novelty_score=0.8,
        )

    engine.registry.register(
        ToolSpec(
            name="web_search",
            description="slow search",
            parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            handler=slow_web_search,
            source="builtin:web",
            risk_level="network",
        )
    )

    s2_task = asyncio.create_task(engine.run_autonomous_cycle(force=True))
    await asyncio.wait_for(tool_started.wait(), timeout=3.0)

    # Fire System 1 WHILE System 2's web_search is still executing (not in action_log yet!)
    reply = await asyncio.wait_for(engine.handle_user_message("你现在在忙什么？"), timeout=2.0)
    assert "14万年前" in reply.content
    assert len(captured_s1_system_prompt) == 1
    sys_prompt = captured_s1_system_prompt[0]
    assert "核实14万年前骨骼新闻" in sys_prompt
    assert "刚看到线索，想确认原始论文" in sys_prompt
    assert "14万年前 爪哇岛 古人类骨骼" in sys_prompt
    assert "执行中" in sys_prompt

    release_tool.set()
    s2_res = await asyncio.wait_for(s2_task, timeout=3.0)
    assert s2_res["interrupted"] is True


