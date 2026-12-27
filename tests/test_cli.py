from __future__ import annotations

import io
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from click.testing import CliRunner
from rich.console import Console

from gwa.cli.main import (
    SlashCommandHandler,
    cli,
    iter_sse_events,
    parse_slash_command,
    render_event_line,
    render_state_panel,
    sync_initial_dialogue,
)


def _render_to_text(renderable) -> str:
    buf = io.StringIO()
    console = Console(file=buf, width=100, force_terminal=False, no_color=True)
    console.print(renderable)
    return buf.getvalue()


def test_cli_help_lists_daemon_chat_and_run():
    runner = CliRunner()
    res = runner.invoke(cli, ["--help"])
    assert res.exit_code == 0
    for cmd in ("daemon", "chat", "run"):
        assert cmd in res.output


def test_event_visibility_respects_watch_and_thinking_toggles():
    # Proactive messages ALWAYS render regardless of watch/thinking toggles
    proactive = render_event_line(
        "proactive_message",
        {"content": "刚看到一篇论文", "created_at": "2026-12-27T12:00:00+00:00"},
        show_watch=False,
        show_thinking=False,
    )
    assert proactive is not None and "刚看到一篇论文" in proactive

    # Background impulses only render when watch=True
    assert (
        render_event_line(
            "impulse",
            {"module": "explorer", "proposal": "search", "urge_score": 0.72},
            show_watch=False,
            show_thinking=False,
        )
        is None
    )
    imp = render_event_line(
        "impulse",
        {"module": "explorer", "proposal": "search", "urge_score": 0.72},
        show_watch=True,
        show_thinking=False,
    )
    assert imp is not None and "explorer" in imp and "search" in imp

    # Other background watch events respect show_watch
    for evt_type, payload, needle in [
        ("ignition", {"decision": "Read docs", "gate_allowed": True}, "Read docs"),
        ("tool_call", {"tool_name": "web_search", "arguments": {"query": "gwt"}}, "web_search"),
        (
            "tool_result",
            {"tool_name": "web_search", "success": True, "summary": "3 hits", "duration_ms": 42},
            "3 hits",
        ),
        (
            "drive_update",
            {"curiosity": 0.8, "boredom": 0.2, "social_urge": 0.4, "consolidation_pressure": 0.1},
            "curiosity",
        ),
        (
            "consolidation",
            {"episodes_created": 2, "beliefs_updated": 1, "user_facts_updated": 0},
            "2",
        ),
    ]:
        assert render_event_line(evt_type, payload, show_watch=False, show_thinking=True) is None
        rendered = render_event_line(evt_type, payload, show_watch=True, show_thinking=False)
        assert rendered is not None and needle in rendered

    # Stripped CoT ONLY renders when thinking=True
    assert (
        render_event_line(
            "thinking",
            {"reasoning": "internal draft"},
            show_watch=True,
            show_thinking=False,
        )
        is None
    )
    cot = render_event_line(
        "thinking",
        {"reasoning": "internal draft"},
        show_watch=False,
        show_thinking=True,
    )
    assert cot is not None and "internal draft" in cot

    # Unknown event returns None even with all toggles enabled
    assert render_event_line("unknown_event", {"x": 1}, show_watch=True, show_thinking=True) is None


def test_parse_slash_commands():
    assert parse_slash_command("/watch on") == ("watch", "on")
    assert parse_slash_command("/thinking off") == ("thinking", "off")
    assert parse_slash_command("/tick") == ("tick", "")
    assert parse_slash_command("  /STATE   ") == ("state", "")
    assert parse_slash_command("/") is None
    assert parse_slash_command("普通消息") is None
    assert parse_slash_command("") is None


def test_render_state_panel_shows_drives_threads_beliefs_facts_and_usage():
    state = {
        "drives": {
            "curiosity": 0.75,
            "boredom": 0.25,
            "social_urge": 0.40,
            "consolidation_pressure": 0.50,
            "unanswered_proactive": 0,
        },
        "active_threads": [
            {
                "id": "seed-world",
                "title": "World News",
                "question": "What happened today?",
                "salience": 0.8,
                "steps_taken": 1,
                "max_steps": 6,
            }
        ],
        "beliefs": [
            {
                "topic": "gwt",
                "statement": "Parallel impulses reduce echo chambers.",
                "provenance": "external_observed",
                "confidence": 0.85,
            }
        ],
        "user_facts": [
            {
                "key": "city",
                "value": "Tokyo",
                "provenance": "user_stated",
                "confidence": 1.0,
            }
        ],
        "daily_tokens": 1234,
        "hourly_cycles": 3,
        "paused": False,
        "next_wakeup_at": "2026-12-27T18:10:00+00:00",
    }

    panel = render_state_panel(state)
    text = _render_to_text(panel)
    for expected in (
        "curiosity",
        "boredom",
        "social_urge",
        "consolidation_pressure",
        "World News",
        "1/6",
        "gwt",
        "Parallel impulses",
        "city",
        "Tokyo",
        "user_stated",
        "1234",
        "3",
        "active",
    ):
        assert expected in text


@pytest.mark.asyncio
async def test_slash_command_handler_covers_all_commands():
    fake_state = {
        "drives": {
            "curiosity": 0.5,
            "boredom": 0.1,
            "social_urge": 0.2,
            "consolidation_pressure": 0.0,
        },
        "active_threads": [],
        "beliefs": [],
        "user_facts": [],
        "daily_tokens": 50,
        "hourly_cycles": 1,
        "paused": False,
        "next_wakeup_at": None,
    }
    get_state = AsyncMock(return_value=fake_state)
    list_files = AsyncMock(return_value=["README.md", "notes/plan.md"])
    trigger_tick = AsyncMock(
        return_value={"status": "completed", "took_action": True, "max_novelty": 0.7}
    )
    pause_scheduler = AsyncMock(return_value={"paused": True})
    resume_scheduler = AsyncMock(return_value={"paused": False})

    handler = SlashCommandHandler(
        show_watch=False,
        show_thinking=False,
        get_state=get_state,
        list_files=list_files,
        trigger_tick=trigger_tick,
        pause_scheduler=pause_scheduler,
        resume_scheduler=resume_scheduler,
    )

    # /watch on / off / toggle / invalid
    r = await handler.handle("watch", "on")
    assert handler.show_watch is True and "on" in r.message.lower()
    r = await handler.handle("watch", "off")
    assert handler.show_watch is False and "off" in r.message.lower()
    await handler.handle("watch", "")
    assert handler.show_watch is True
    r_bad = await handler.handle("watch", "maybe")
    assert handler.show_watch is True and "usage" in r_bad.message.lower()

    # /thinking on / off / toggle
    await handler.handle("thinking", "on")
    assert handler.show_thinking is True
    await handler.handle("thinking", "off")
    assert handler.show_thinking is False
    await handler.handle("thinking", "")
    assert handler.show_thinking is True

    # /state
    r_state = await handler.handle("state", "")
    get_state.assert_awaited_once()
    assert r_state.renderable is not None
    assert "curiosity" in _render_to_text(r_state.renderable)

    # /files
    r_files = await handler.handle("files", "")
    list_files.assert_awaited_once()
    assert "README.md" in r_files.message and "notes/plan.md" in r_files.message

    # /tick
    r_tick = await handler.handle("tick", "")
    trigger_tick.assert_awaited_once()
    assert "completed" in r_tick.message

    # /pause & /resume
    r_pause = await handler.handle("pause", "")
    pause_scheduler.assert_awaited_once()
    assert "paused" in r_pause.message.lower()

    r_resume = await handler.handle("resume", "")
    resume_scheduler.assert_awaited_once()
    assert "resumed" in r_resume.message.lower()

    # /help
    r_help = await handler.handle("help", "")
    for cmd in ("/watch", "/thinking", "/state", "/files", "/tick", "/pause", "/resume", "/quit"):
        assert cmd in r_help.message

    # /quit
    r_quit = await handler.handle("quit", "")
    assert r_quit.should_quit is True

    # Unknown
    r_unknown = await handler.handle("nope", "")
    assert r_unknown.should_quit is False and "/help" in r_unknown.message


@pytest.mark.asyncio
async def test_sync_initial_dialogue_highlights_and_acks_undelivered_proactive():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path, request.content))
        if request.url.path == "/api/dialogue":
            return httpx.Response(
                200,
                json={
                    "messages": [
                        {
                            "id": 1,
                            "role": "user",
                            "origin": "user_input",
                            "content": "Hi",
                            "delivered": True,
                            "created_at": "2026-12-27T10:00:00+00:00",
                        },
                        {
                            "id": 2,
                            "role": "assistant",
                            "origin": "proactive_outreach",
                            "content": "I found an interesting paper!",
                            "delivered": False,
                            "created_at": "2026-12-27T11:00:00+00:00",
                        },
                    ]
                },
            )
        if request.url.path == "/api/dialogue/ack":
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"ids": [2]}
            return httpx.Response(200, json={"acked": 1})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    buf = io.StringIO()
    console = Console(file=buf, width=100, force_terminal=False, no_color=True)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://daemon"
    ) as client:
        acked = await sync_initial_dialogue(client, console)

    assert acked == 1
    out = buf.getvalue()
    assert "Hi" in out
    assert "I found an interesting paper!" in out
    assert "proactive" in out.lower()
    assert any(method == "POST" and path == "/api/dialogue/ack" for method, path, _ in requests)


@pytest.mark.asyncio
async def test_iter_sse_events_handles_crlf_comments_and_json_payloads():
    raw_sse = (
        ": ping - 2026-12-27\r\n\r\n"
        "event: token\r\n"
        'data: {"token": "你"}\r\n\r\n'
        "event: proactive_message\r\n"
        'data: {"id": 7, "content": "hi"}\r\n\r\n'
        "event: done\r\n"
        'data: {"content": "你好"}\r\n\r\n'
    ).encode("utf-8")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=raw_sse)

    parsed = []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://daemon"
    ) as client:
        async with client.stream("GET", "/api/events") as resp:
            async for item in iter_sse_events(resp):
                parsed.append(item)

    assert parsed == [
        ("token", {"token": "你"}),
        ("proactive_message", {"id": 7, "content": "hi"}),
        ("done", {"content": "你好"}),
    ]


def test_cli_subcommand_help_flags():
    runner = CliRunner()
    for sub, expected_flag in [
        ("daemon", "--port"),
        ("chat", "--url"),
        ("run", "--agent-home"),
    ]:
        res = runner.invoke(cli, [sub, "--help"])
        assert res.exit_code == 0
        assert expected_flag in res.output

