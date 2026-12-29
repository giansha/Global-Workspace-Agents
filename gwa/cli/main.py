"""Click CLI (`gwa daemon`, `gwa chat`, `gwa run`) and live cognitive observability."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import click
import httpx
from prompt_toolkit import PromptSession
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from gwa.config import load_config

_WATCH_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "impulse",
        "ignition",
        "tool_call",
        "tool_result",
        "drive_update",
        "consolidation",
    }
)

_TRUE_WORDS: frozenset[str] = frozenset({"on", "1", "true", "yes"})
_FALSE_WORDS: frozenset[str] = frozenset({"off", "0", "false", "no"})

_HELP_TEXT = "\n".join(
    [
        "Available commands:",
        "  /watch [on|off]     Toggle live impulses, decisions, drives, and tool logs",
        "  /thinking [on|off]  Toggle stripped LLM native CoT reasoning stream",
        "  /state              Show drives, active threads, beliefs, user facts, usage",
        "  /files              List files created inside workspace/",
        "  /tick               Trigger one System 2 autonomous cycle immediately",
        "  /pause              Pause background autonomous scheduler",
        "  /resume             Resume background autonomous scheduler",
        "  /sleep              Put companion into sleep mode (suspends ticks & outreach)",
        "  /wake               Wake companion from sleep mode",
        "  /mute               Mute proactive voice synthesis",
        "  /unmute             Unmute proactive voice synthesis",
        "  /approvals          List pending tool permission approvals",
        "  /help               Show this help message",
        "  /quit               Exit the CLI (daemon keeps running in background)",
    ]
)


def _format_bar(value: float, width: int = 18) -> str:
    clamped = max(0.0, min(1.0, float(value)))
    filled = int(round(clamped * width))
    return f"[{'#' * filled}{'-' * (width - filled)}] {clamped:.2f}"


def _short_ts(raw: str | None) -> str:
    if not raw:
        return ""
    text = str(raw)
    if "T" in text:
        text = text.split("T", 1)[1]
    for sep in ("+", "Z", "."):
        if sep in text:
            text = text.split(sep, 1)[0]
    return text


def _truncate(text: str, limit: int = 160) -> str:
    cleaned = " ".join(str(text).split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 3)] + "..."


def parse_slash_command(text: str) -> tuple[str, str] | None:
    """Parse a `/command [arg]` line, returning `None` for normal chat input."""
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    body = stripped[1:].strip()
    if not body:
        return None
    parts = body.split(None, 1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    return (cmd, arg)


def render_event_line(
    event_type: str,
    payload: dict[str, Any],
    show_watch: bool,
    show_thinking: bool,
) -> str | None:
    """Format a live observability event according to visibility toggles.

    - ``proactive_message`` ALWAYS renders regardless of toggles.
    - Background cognitive events render ONLY when ``show_watch=True``.
    - Stripped CoT ``thinking`` events render ONLY when ``show_thinking=True``.
    """
    if event_type == "proactive_message":
        content = str(payload.get("content", "")).strip()
        ts = _short_ts(payload.get("created_at") or payload.get("timestamp"))
        prefix = f"[PROACTIVE {ts}]" if ts else "[PROACTIVE]"
        return f"{prefix} {content}"

    if event_type == "permission_requested":
        apr_id = str(payload.get("id", "?"))
        channel = str(payload.get("channel", "?"))
        tool_name = str(payload.get("tool_name", "?"))
        reason = _truncate(str(payload.get("reason", "")), limit=120)
        suffix = f" ({reason})" if reason else ""
        return (
            f"[APPROVAL {apr_id}] {channel}:{tool_name}{suffix} "
            f"— use /approvals or `gwa perm approve {apr_id}`"
        )

    if event_type == "thinking":
        if not show_thinking:
            return None
        reasoning = str(payload.get("reasoning", "")).strip()
        if not reasoning:
            return None
        channel = payload.get("channel")
        tag = f"[thinking:{channel}]" if channel else "[thinking]"
        return f"{tag} {_truncate(reasoning, limit=300)}"

    if event_type not in _WATCH_EVENT_TYPES or not show_watch:
        return None

    if event_type == "impulse":
        module = payload.get("module", "?")
        urge = payload.get("urge_score")
        urge_s = f"{float(urge):.2f}" if isinstance(urge, (int, float)) else "-"
        proposal = _truncate(str(payload.get("proposal", "") or "(pass)"), limit=140)
        return f"[watch:impulse] {module} (urge={urge_s}): {proposal}"

    if event_type == "ignition":
        decision = _truncate(str(payload.get("decision", "") or "(no text)"), limit=160)
        gate_allowed = payload.get("gate_allowed")
        gate_tag = "open" if gate_allowed else "closed"
        return f"[watch:ignition gate={gate_tag}] {decision}"

    if event_type == "tool_call":
        tool_name = payload.get("tool_name", "?")
        channel = payload.get("channel", "")
        args = payload.get("arguments", {})
        args_s = _truncate(json.dumps(args, ensure_ascii=False), limit=120)
        ch_prefix = f"{channel}:" if channel else ""
        return f"[watch:tool_call] {ch_prefix}{tool_name}({args_s})"

    if event_type == "tool_result":
        tool_name = payload.get("tool_name", "?")
        ok = "ok" if payload.get("success") else "err"
        summary = _truncate(str(payload.get("summary", "")), limit=140)
        duration = payload.get("duration_ms")
        dur_s = f" {duration}ms" if isinstance(duration, (int, float)) else ""
        return f"[watch:tool_result] {tool_name} [{ok}{dur_s}] {summary}"

    if event_type == "drive_update":
        cur = float(payload.get("curiosity", 0.0))
        bor = float(payload.get("boredom", 0.0))
        soc = float(payload.get("social_urge", 0.0))
        con = float(payload.get("consolidation_pressure", 0.0))
        return (
            f"[watch:drives] curiosity={cur:.2f} boredom={bor:.2f} "
            f"social_urge={soc:.2f} consolidation_pressure={con:.2f}"
        )

    if event_type == "consolidation":
        ep = payload.get("episodes_created", 0)
        bl = payload.get("beliefs_updated", 0)
        uf = payload.get("user_facts_updated", 0)
        return (
            f"[watch:consolidation] episodes={ep} beliefs={bl} user_facts={uf}"
        )

    return None


def _event_style(event_type: str) -> str:
    if event_type == "proactive_message":
        return "bold yellow"
    if event_type == "permission_requested":
        return "bold magenta"
    if event_type == "thinking":
        return "dim magenta"
    return "dim cyan"


def render_state_panel(state: dict[str, Any]) -> Panel:
    """Build a Rich Panel summarizing drives, threads, beliefs, user facts, and usage."""
    drives = state.get("drives") or {}
    drive_table = Table.grid(padding=(0, 2))
    drive_table.add_column(style="bold")
    drive_table.add_column()
    for name in ("curiosity", "boredom", "social_urge", "consolidation_pressure"):
        drive_table.add_row(name, _format_bar(float(drives.get(name, 0.0))))

    paused = bool(state.get("paused", False))
    status_label = "paused" if paused else "active"
    next_wakeup = state.get("next_wakeup_at") or "-"
    daily_tokens = state.get("daily_tokens", 0)
    hourly_cycles = state.get("hourly_cycles", 0)
    unanswered = drives.get("unanswered_proactive", 0)

    meta = Text(
        f"scheduler: {status_label}  |  next_wakeup: {next_wakeup}  |  "
        f"daily_tokens: {daily_tokens}  |  hourly_cycles: {hourly_cycles}  |  "
        f"unanswered_proactive: {unanswered}",
        style="dim",
    )

    sections: list[Any] = [drive_table, Text(""), meta]

    threads = state.get("active_threads") or []
    t_table = Table(title="Active Threads", show_header=True, expand=True)
    t_table.add_column("ID", style="cyan", no_wrap=True)
    t_table.add_column("Title")
    t_table.add_column("Salience", justify="right", no_wrap=True)
    t_table.add_column("Steps", justify="right", no_wrap=True)
    if threads:
        for t in threads:
            t_table.add_row(
                str(t.get("id", "")),
                str(t.get("title", "")),
                f"{float(t.get('salience', 0.0)):.2f}",
                f"{t.get('steps_taken', 0)}/{t.get('max_steps', 6)}",
            )
    else:
        t_table.add_row("-", "(none)", "-", "-")
    sections.extend([Text(""), t_table])

    beliefs = state.get("beliefs") or []
    b_table = Table(title="Beliefs", show_header=True, expand=True)
    b_table.add_column("Topic", style="green", no_wrap=True)
    b_table.add_column("Provenance", no_wrap=True)
    b_table.add_column("Conf", justify="right", no_wrap=True)
    b_table.add_column("Statement")
    if beliefs:
        for b in beliefs[:10]:
            b_table.add_row(
                str(b.get("topic", "")),
                str(b.get("provenance", "")),
                f"{float(b.get('confidence', 0.0)):.2f}",
                _truncate(str(b.get("statement", "")), limit=80),
            )
    else:
        b_table.add_row("-", "-", "-", "(none)")
    sections.extend([Text(""), b_table])

    facts = state.get("user_facts") or []
    f_table = Table(title="User Model", show_header=True, expand=True)
    f_table.add_column("Key", style="yellow", no_wrap=True)
    f_table.add_column("Value")
    f_table.add_column("Provenance", no_wrap=True)
    f_table.add_column("Conf", justify="right", no_wrap=True)
    if facts:
        for f in facts[:10]:
            f_table.add_row(
                str(f.get("key", "")),
                _truncate(str(f.get("value", "")), limit=60),
                str(f.get("provenance", "")),
                f"{float(f.get('confidence', 0.0)):.2f}",
            )
    else:
        f_table.add_row("-", "(none)", "-", "-")
    sections.extend([Text(""), f_table])

    return Panel(Group(*sections), title="GWA v2 State", border_style="blue")


@dataclass
class CommandResult:
    """Result returned by `SlashCommandHandler.handle()`."""

    should_quit: bool = False
    message: str = ""
    renderable: Any = None


class SlashCommandHandler:
    """Pure, testable handler for interactive CLI slash commands."""

    def __init__(
        self,
        *,
        show_watch: bool = False,
        show_thinking: bool = False,
        get_state: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        list_files: Callable[[], Awaitable[list[str]]] | None = None,
        trigger_tick: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        pause_scheduler: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        resume_scheduler: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        sleep_agent: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        wake_agent: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        mute_agent: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        unmute_agent: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        list_approvals: Callable[[], Awaitable[list[dict[str, Any]]]] | None = None,
    ) -> None:
        self.show_watch = show_watch
        self.show_thinking = show_thinking
        self._get_state = get_state
        self._list_files = list_files
        self._trigger_tick = trigger_tick
        self._pause_scheduler = pause_scheduler
        self._resume_scheduler = resume_scheduler
        self._sleep_agent = sleep_agent
        self._wake_agent = wake_agent
        self._mute_agent = mute_agent
        self._unmute_agent = unmute_agent
        self._list_approvals = list_approvals

    def _apply_toggle(self, name: str, current: bool, arg: str) -> tuple[bool, str]:
        normalized = arg.strip().lower()
        if not normalized:
            new_val = not current
        elif normalized in _TRUE_WORDS:
            new_val = True
        elif normalized in _FALSE_WORDS:
            new_val = False
        else:
            return current, f"Usage: /{name} [on|off]"
        label = "on" if new_val else "off"
        return new_val, f"/{name} is now {label}."

    async def handle(self, command: str, arg: str = "") -> CommandResult:
        cmd = command.strip().lower()

        if cmd == "watch":
            self.show_watch, msg = self._apply_toggle("watch", self.show_watch, arg)
            return CommandResult(message=msg)

        if cmd == "thinking":
            self.show_thinking, msg = self._apply_toggle("thinking", self.show_thinking, arg)
            return CommandResult(message=msg)

        if cmd == "state":
            if self._get_state is None:
                return CommandResult(message="State inspection is unavailable.")
            state = await self._get_state()
            return CommandResult(renderable=render_state_panel(state))

        if cmd == "files":
            if self._list_files is None:
                return CommandResult(message="Workspace listing is unavailable.")
            files = await self._list_files()
            if not files:
                return CommandResult(message="Workspace is empty.")
            body = "\n".join(f"  - {p}" for p in files)
            return CommandResult(message=f"Workspace files ({len(files)}):\n{body}")

        if cmd == "tick":
            if self._trigger_tick is None:
                return CommandResult(message="Manual tick is unavailable.")
            res = await self._trigger_tick()
            status = res.get("status", "unknown")
            reason = res.get("reason")
            extra_parts: list[str] = []
            if reason:
                extra_parts.append(f"reason={reason}")
            if "took_action" in res:
                extra_parts.append(f"took_action={res['took_action']}")
            if "spoke_to_user" in res:
                extra_parts.append(f"spoke={res['spoke_to_user']}")
            if "max_novelty" in res:
                extra_parts.append(f"max_novelty={float(res['max_novelty']):.2f}")
            if res.get("suppressed_proactive"):
                extra_parts.append("suppressed_proactive=True")
            suffix = f" ({', '.join(extra_parts)})" if extra_parts else ""
            return CommandResult(message=f"Tick result: {status}{suffix}")

        if cmd == "pause":
            if self._pause_scheduler is None:
                return CommandResult(message="Pause control is unavailable.")
            await self._pause_scheduler()
            return CommandResult(message="Background scheduler paused.")

        if cmd == "resume":
            if self._resume_scheduler is None:
                return CommandResult(message="Resume control is unavailable.")
            await self._resume_scheduler()
            return CommandResult(message="Background scheduler resumed.")

        if cmd == "sleep":
            if self._sleep_agent is None:
                return CommandResult(message="Sleep control is unavailable.")
            await self._sleep_agent()
            return CommandResult(message="Companion is now sleeping (autonomous ticks & outreach paused).")

        if cmd == "wake":
            if self._wake_agent is None:
                return CommandResult(message="Wake control is unavailable.")
            await self._wake_agent()
            return CommandResult(message="Companion is awake.")

        if cmd == "mute":
            if self._mute_agent is None:
                return CommandResult(message="Mute control is unavailable.")
            await self._mute_agent()
            return CommandResult(message="Proactive voice muted.")

        if cmd == "unmute":
            if self._unmute_agent is None:
                return CommandResult(message="Unmute control is unavailable.")
            await self._unmute_agent()
            return CommandResult(message="Proactive voice unmuted.")

        if cmd == "approvals":
            if self._list_approvals is None:
                return CommandResult(message="Approvals listing is unavailable.")
            items = await self._list_approvals()
            if not items:
                return CommandResult(message="No pending approvals.")
            lines = [f"Pending approvals ({len(items)}):"]
            for a in items:
                aid = a.get("id", "?")
                ch = a.get("channel", "?")
                tool = a.get("tool_name", "?")
                args_s = _truncate(str(a.get("args_json", "{}")), limit=100)
                reason = _truncate(str(a.get("reason", "")), limit=100)
                reason_suffix = f" ({reason})" if reason else ""
                lines.append(f"  - {aid} [{ch}] {tool} args={args_s}{reason_suffix}")
            return CommandResult(message="\n".join(lines))

        if cmd == "help":
            return CommandResult(message=_HELP_TEXT)

        if cmd == "quit":
            return CommandResult(should_quit=True, message="Bye. Daemon continues running if started separately.")

        return CommandResult(message=f"Unknown command: /{cmd}. Type /help for available commands.")


async def iter_sse_events(response: httpx.Response) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Parse an SSE HTTP response stream into ``(event_name, json_payload)`` tuples."""
    event_name = "message"
    data_lines: list[str] = []

    async for raw_line in response.aiter_lines():
        line = raw_line.rstrip("\r")
        if line == "":
            if data_lines:
                raw_data = "\n".join(data_lines)
                try:
                    payload = json.loads(raw_data)
                    if not isinstance(payload, dict):
                        payload = {"data": payload}
                except json.JSONDecodeError:
                    payload = {"raw": raw_data}
                yield (event_name, payload)
            event_name = "message"
            data_lines = []
            continue

        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[len("event:") :].strip() or "message"
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].lstrip())

    if data_lines:
        raw_data = "\n".join(data_lines)
        try:
            payload = json.loads(raw_data)
            if not isinstance(payload, dict):
                payload = {"data": payload}
        except json.JSONDecodeError:
            payload = {"raw": raw_data}
        yield (event_name, payload)


def _render_dialogue_history(messages: list[dict[str, Any]], console: Console) -> list[int]:
    """Print recent dialogue turns and highlight unread proactive messages.

    Returns the IDs of undelivered proactive messages that should be acknowledged.
    """
    undelivered_ids: list[int] = []
    if not messages:
        console.print("No prior dialogue yet. Say hi or type /help.", style="dim")
        return undelivered_ids

    for msg in messages:
        role = msg.get("role", "?")
        origin = msg.get("origin", "")
        content = str(msg.get("content", ""))
        delivered = bool(msg.get("delivered", True))
        ts = _short_ts(msg.get("created_at"))
        msg_id = msg.get("id")

        if role == "user":
            prefix = f"[you {ts}] " if ts else "[you] "
            console.print(f"{prefix}{content}", style="bold green", markup=False)
        elif origin == "proactive_outreach" and not delivered:
            prefix = f"[PROACTIVE UNREAD {ts}] " if ts else "[PROACTIVE UNREAD] "
            console.print(f"{prefix}{content}", style="bold yellow", markup=False)
            if isinstance(msg_id, int):
                undelivered_ids.append(msg_id)
        elif origin == "proactive_outreach":
            prefix = f"[agent proactive {ts}] " if ts else "[agent proactive] "
            console.print(f"{prefix}{content}", style="yellow", markup=False)
        else:
            prefix = f"[agent {ts}] " if ts else "[agent] "
            console.print(f"{prefix}{content}", style="cyan", markup=False)

    return undelivered_ids


async def sync_initial_dialogue(
    client: httpx.AsyncClient,
    console: Console,
    *,
    limit: int = 50,
) -> int:
    """Fetch recent dialogue from the daemon, highlight unread proactive messages, and ack them."""
    resp = await client.get("/api/dialogue", params={"limit": limit})
    resp.raise_for_status()
    data = resp.json()
    messages = data.get("messages") or []
    undelivered_ids = _render_dialogue_history(messages, console)
    if not undelivered_ids:
        return 0
    ack_resp = await client.post("/api/dialogue/ack", json={"ids": undelivered_ids})
    ack_resp.raise_for_status()
    return int(ack_resp.json().get("acked", len(undelivered_ids)))


def _print_event(
    console: Console,
    event_type: str,
    payload: dict[str, Any],
    *,
    show_watch: bool,
    show_thinking: bool,
) -> None:
    line = render_event_line(event_type, payload, show_watch=show_watch, show_thinking=show_thinking)
    if line is not None:
        console.print(line, style=_event_style(event_type), markup=False)


async def _run_prompt_loop(
    *,
    console: Console,
    handler: SlashCommandHandler,
    send_message: Callable[[str], Awaitable[None]],
) -> None:
    session: PromptSession[str] = PromptSession()
    with patch_stdout():
        while True:
            try:
                user_input = await session.prompt_async("> ")
            except (EOFError, KeyboardInterrupt):
                console.print("Exiting CLI.", style="dim")
                break

            line = user_input.strip()
            if not line:
                continue

            parsed = parse_slash_command(line)
            if parsed is not None:
                cmd, arg = parsed
                try:
                    result = await handler.handle(cmd, arg)
                except Exception as exc:
                    console.print(f"Command /{cmd} failed: {exc}", style="bold red", markup=False)
                    continue
                if result.renderable is not None:
                    console.print(result.renderable)
                if result.message:
                    console.print(result.message, style="dim", markup=False)
                if result.should_quit:
                    break
                continue

            try:
                await send_message(line)
            except Exception as exc:
                console.print(f"Error: {exc}", style="bold red", markup=False)


async def prompt_approval_inline(
    client: httpx.AsyncClient,
    console: Console,
    payload: dict[str, Any],
    *,
    ask_fn: Callable[[str], Awaitable[str]] | None = None,
) -> tuple[str, str]:
    """Prompt the user inline for a chat tool approval and POST resolution to the daemon."""
    approval_id = str(payload.get("id", ""))
    channel = str(payload.get("channel", "chat"))
    tool_name = str(payload.get("tool_name", "?"))
    args = payload.get("args")
    if args is None and "args_json" in payload:
        args_str = str(payload.get("args_json", "{}"))
    else:
        args_str = json.dumps(args or {}, ensure_ascii=False)
    reason = str(payload.get("reason", "")).strip()

    console.print(
        f"\n[APPROVAL REQUIRED {approval_id}] {channel}:{tool_name}({ _truncate(args_str, limit=180) })",
        style="bold magenta",
        markup=False,
    )
    if reason:
        console.print(f"  Reason: {reason}", style="dim", markup=False)
    console.print("  [1] Allow once  /  [2] Always allow (rule)  /  [3] Deny", style="bold")

    prompt_text = "Choice [1/2/3] (default 3): "
    try:
        if ask_fn is not None:
            raw_choice = await ask_fn(prompt_text)
        else:
            raw_choice = await asyncio.to_thread(input, prompt_text)
    except (EOFError, KeyboardInterrupt):
        raw_choice = "3"

    choice = str(raw_choice).strip()
    if choice == "1":
        decision, remember = "approve", "once"
    elif choice == "2":
        decision, remember = "approve", "rule"
    else:
        decision, remember = "deny", "once"

    if approval_id:
        resp = await client.post(
            f"/api/approvals/{approval_id}/resolve",
            json={"decision": decision, "remember": remember, "resolved_by": "cli"},
        )
        resp.raise_for_status()
        label = "approved (once)" if (decision == "approve" and remember == "once") else (
            "approved (saved rule)" if decision == "approve" else "denied"
        )
        console.print(f"  -> {approval_id} {label}.", style="dim", markup=False)

    return decision, remember


async def _run_daemon_chat(url: str, *, show_watch: bool, show_thinking: bool) -> None:
    console = Console()
    base_url = url.rstrip("/")

    async with (
        httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(120.0, connect=10.0),
        ) as client,
        httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(None, connect=10.0),
        ) as stream_client,
    ):
        try:
            health = await client.get("/api/health")
            health.raise_for_status()
            version = health.json().get("version", "?")
            console.print(f"Connected to GWA daemon v{version} at {base_url}", style="bold blue")
        except Exception as exc:
            console.print(f"Failed to connect to daemon at {base_url}: {exc}", style="bold red", markup=False)
            raise SystemExit(1) from exc

        await sync_initial_dialogue(client, console, limit=50)

        async def _get_state() -> dict[str, Any]:
            r = await client.get("/api/state")
            r.raise_for_status()
            return r.json()

        async def _list_files() -> list[str]:
            r = await client.get("/api/workspace/files")
            r.raise_for_status()
            return list(r.json().get("files") or [])

        async def _trigger_tick() -> dict[str, Any]:
            r = await client.post("/api/control/tick")
            r.raise_for_status()
            return r.json()

        async def _pause() -> dict[str, Any]:
            r = await client.post("/api/control/pause")
            r.raise_for_status()
            return r.json()

        async def _resume() -> dict[str, Any]:
            r = await client.post("/api/control/resume")
            r.raise_for_status()
            return r.json()

        async def _sleep() -> dict[str, Any]:
            r = await client.post("/api/control/sleep")
            r.raise_for_status()
            return r.json()

        async def _wake() -> dict[str, Any]:
            r = await client.post("/api/control/wake")
            r.raise_for_status()
            return r.json()

        async def _mute() -> dict[str, Any]:
            r = await client.post("/api/control/mute")
            r.raise_for_status()
            return r.json()

        async def _unmute() -> dict[str, Any]:
            r = await client.post("/api/control/unmute")
            r.raise_for_status()
            return r.json()

        async def _list_approvals() -> list[dict[str, Any]]:
            r = await client.get("/api/approvals", params={"status": "pending"})
            r.raise_for_status()
            return list(r.json().get("approvals") or [])

        handler = SlashCommandHandler(
            show_watch=show_watch,
            show_thinking=show_thinking,
            get_state=_get_state,
            list_files=_list_files,
            trigger_tick=_trigger_tick,
            pause_scheduler=_pause,
            resume_scheduler=_resume,
            sleep_agent=_sleep,
            wake_agent=_wake,
            mute_agent=_mute,
            unmute_agent=_unmute,
            list_approvals=_list_approvals,
        )

        stop_events = asyncio.Event()

        async def _listen_events() -> None:
            while not stop_events.is_set():
                try:
                    async with stream_client.stream("GET", "/api/events") as resp:
                        resp.raise_for_status()
                        async for evt_name, payload in iter_sse_events(resp):
                            if stop_events.is_set():
                                break
                            if (
                                evt_name in {"tool_call", "tool_result", "permission_requested"}
                                and payload.get("channel") == "chat"
                            ):
                                continue
                            _print_event(
                                console,
                                evt_name,
                                payload,
                                show_watch=handler.show_watch,
                                show_thinking=handler.show_thinking,
                            )
                            if evt_name == "proactive_message" and isinstance(payload.get("id"), int):
                                try:
                                    await client.post(
                                        "/api/dialogue/ack",
                                        json={"ids": [payload["id"]]},
                                    )
                                except Exception:
                                    pass
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    if stop_events.is_set():
                        break
                    if handler.show_watch:
                        console.print(f"[watch:sse] reconnecting after error: {exc}", style="dim", markup=False)
                    await asyncio.sleep(1.5)

        async def _send_chat(message: str) -> None:
            printed_header = False
            wrote_any = False
            prompted_approvals: set[str] = set()
            async with stream_client.stream("POST", "/api/chat", json={"message": message}) as resp:
                resp.raise_for_status()
                async for evt_name, payload in iter_sse_events(resp):
                    if evt_name == "token":
                        tok = str(payload.get("token", payload.get("content", "")))
                        if not printed_header:
                            console.print("[agent] ", style="cyan", end="", markup=False)
                            printed_header = True
                        console.print(tok, end="", markup=False, soft_wrap=True)
                        wrote_any = True
                    elif evt_name == "permission_requested":
                        apr_id = str(payload.get("id", ""))
                        if apr_id and apr_id in prompted_approvals:
                            continue
                        if apr_id:
                            prompted_approvals.add(apr_id)
                        if wrote_any:
                            console.print()
                            wrote_any = False
                            printed_header = False
                        try:
                            await prompt_approval_inline(client, console, payload)
                        except Exception as exc:
                            console.print(
                                f"[approval error] {exc}",
                                style="bold red",
                                markup=False,
                            )
                    elif evt_name in {"tool_call", "tool_result"}:
                        if wrote_any:
                            console.print()
                            wrote_any = False
                            printed_header = False
                        _print_event(
                            console,
                            evt_name,
                            payload,
                            show_watch=handler.show_watch,
                            show_thinking=handler.show_thinking,
                        )
                    elif evt_name == "audio_ready":
                        if handler.show_watch:
                            console.print(
                                f"[audio] {payload.get('audio_url', '')}",
                                style="dim",
                                markup=False,
                            )
                    elif evt_name == "voice_error":
                        console.print(
                            f"[voice error] {payload.get('error', payload)}",
                            style="dim yellow",
                            markup=False,
                        )
                    elif evt_name == "error":
                        if wrote_any:
                            console.print()
                        console.print(
                            f"[error] {payload.get('error', payload)}",
                            style="bold red",
                            markup=False,
                        )
                        return
                    elif evt_name == "done":
                        content = payload.get("content")
                        if not wrote_any and content:
                            console.print(f"[agent] {content}", style="cyan", markup=False)
                        elif wrote_any:
                            console.print()
                        return
            if wrote_any:
                console.print()

        listener = asyncio.create_task(_listen_events())
        try:
            await _run_prompt_loop(console=console, handler=handler, send_message=_send_chat)
        finally:
            stop_events.set()
            listener.cancel()
            try:
                await listener
            except asyncio.CancelledError:
                pass


async def _run_embedded(agent_home: Path | None, *, show_watch: bool, show_thinking: bool) -> None:
    from gwa.runtime.lock import RuntimeLockError, acquire_runtime_lock, release_runtime_lock

    console = Console()
    cfg = load_config(agent_home=agent_home)
    try:
        acquire_runtime_lock(cfg.agent_home, "run")
    except RuntimeLockError as exc:
        console.print(str(exc), style="bold red", markup=False)
        raise SystemExit(1) from None

    try:
        await _run_embedded_locked(cfg, console=console, show_watch=show_watch, show_thinking=show_thinking)
    finally:
        release_runtime_lock(cfg.agent_home)


async def _run_embedded_locked(
    cfg: Any,
    *,
    console: Console,
    show_watch: bool,
    show_thinking: bool,
) -> None:
    from gwa.cognition.engine import CognitiveEngine
    from gwa.runtime.scheduler import AdaptiveScheduler

    engine = CognitiveEngine(cfg)
    scheduler = AdaptiveScheduler(engine, is_sleeping=lambda: engine.is_sleeping)

    await engine.startup()

    console.print(
        f"Started embedded GWA v2.1 engine (agent_home={engine.agent_home}). Type /help for commands.",
        style="bold blue",
        markup=False,
    )

    recent = [asdict(entry) for entry in engine.store.get_recent_dialogue(limit=50)]
    unread_ids = _render_dialogue_history(recent, console)
    if unread_ids:
        engine.store.ack_dialogue(unread_ids)

    def _state_with_scheduler() -> dict[str, Any]:
        snap = engine.get_state_snapshot()
        snap["paused"] = scheduler.paused
        snap["next_wakeup_at"] = scheduler.next_wakeup_at
        return snap

    async def _get_state() -> dict[str, Any]:
        return _state_with_scheduler()

    async def _list_files() -> list[str]:
        return list(engine.get_state_snapshot().get("workspace_files") or [])

    async def _trigger_tick() -> dict[str, Any]:
        return await scheduler.trigger_now()

    async def _pause() -> dict[str, Any]:
        scheduler.pause()
        return {"paused": scheduler.paused}

    async def _resume() -> dict[str, Any]:
        scheduler.resume()
        return {"paused": scheduler.paused}

    async def _sleep() -> dict[str, Any]:
        ui = engine.set_sleeping(True)
        scheduler.notify()
        return ui.to_dict()

    async def _wake() -> dict[str, Any]:
        ui = engine.set_sleeping(False)
        scheduler.notify()
        return ui.to_dict()

    async def _mute() -> dict[str, Any]:
        return engine.set_muted(True).to_dict()

    async def _unmute() -> dict[str, Any]:
        return engine.set_muted(False).to_dict()

    async def _list_approvals() -> list[dict[str, Any]]:
        return [asdict(a) for a in engine.store.list_approvals(status="pending")]

    handler = SlashCommandHandler(
        show_watch=show_watch,
        show_thinking=show_thinking,
        get_state=_get_state,
        list_files=_list_files,
        trigger_tick=_trigger_tick,
        pause_scheduler=_pause,
        resume_scheduler=_resume,
        sleep_agent=_sleep,
        wake_agent=_wake,
        mute_agent=_mute,
        unmute_agent=_unmute,
        list_approvals=_list_approvals,
    )

    sub_queue = engine.subscribe()

    async def _consume_events() -> None:
        while True:
            try:
                evt = await sub_queue.get()
            except asyncio.CancelledError:
                break
            _print_event(
                console,
                evt.type,
                evt.payload,
                show_watch=handler.show_watch,
                show_thinking=handler.show_thinking,
            )
            if evt.type == "proactive_message" and isinstance(evt.payload.get("id"), int):
                engine.store.ack_dialogue([evt.payload["id"]])

    async def _send_chat(message: str) -> None:
        wrote_any = False

        async def _on_token(tok: str) -> None:
            nonlocal wrote_any
            if not wrote_any:
                console.print("[agent] ", style="cyan", end="", markup=False)
                wrote_any = True
            console.print(tok, end="", markup=False, soft_wrap=True)

        reply = await engine.handle_user_message(message, on_token=_on_token)
        if wrote_any:
            console.print()
        elif reply.content:
            console.print(f"[agent] {reply.content}", style="cyan", markup=False)

    event_task = asyncio.create_task(_consume_events())
    scheduler.start()
    try:
        await _run_prompt_loop(console=console, handler=handler, send_message=_send_chat)
    finally:
        await scheduler.stop()
        await engine.shutdown()
        event_task.cancel()
        try:
            await event_task
        except asyncio.CancelledError:
            pass
        engine.unsubscribe(sub_queue)


@click.group()
def cli() -> None:
    """Global Workspace Agents v2.1 — persistent autonomous cognitive engine CLI."""


@cli.command("daemon")
@click.option("--host", default=None, help="Bind host (overrides config daemon_host).")
@click.option("--port", default=None, type=int, help="Bind port (overrides config daemon_port).")
@click.option(
    "--agent-home",
    default=None,
    type=click.Path(path_type=Path),
    help="Path to persistent AGENT_HOME directory.",
)
def daemon_cmd(host: str | None, port: int | None, agent_home: Path | None) -> None:
    """Run the persistent GWA daemon HTTP/SSE control plane."""
    import uvicorn

    from gwa.runtime.server import create_app

    cfg = load_config(agent_home=agent_home)
    bind_host = host or cfg.daemon_host
    bind_port = port if port is not None else cfg.daemon_port
    app = create_app(cfg, bind_host=bind_host, bind_port=bind_port)
    uvicorn.run(app, host=bind_host, port=bind_port)


@cli.command("chat")
@click.option("--url", default=None, help="GWA daemon base URL (defaults to daemon.port or config).")
@click.option(
    "--agent-home",
    default=None,
    type=click.Path(path_type=Path),
    help="Path to persistent AGENT_HOME directory.",
)
@click.option("--watch", is_flag=True, default=False, help="Enable live cognitive watch stream.")
@click.option("--thinking", is_flag=True, default=False, help="Show stripped native CoT reasoning.")
def chat_cmd(url: str | None, agent_home: Path | None, watch: bool, thinking: bool) -> None:
    """Connect to a running GWA daemon for interactive chat and live observability."""
    from gwa.cli.harness_cmds import _daemon_base_url

    target_url = url if url is not None else _daemon_base_url(load_config(agent_home=agent_home))
    asyncio.run(_run_daemon_chat(target_url, show_watch=watch, show_thinking=thinking))


@cli.command("run")
@click.option(
    "--agent-home",
    default=None,
    type=click.Path(path_type=Path),
    help="Path to persistent AGENT_HOME directory.",
)
@click.option("--watch", is_flag=True, default=False, help="Enable live cognitive watch stream.")
@click.option("--thinking", is_flag=True, default=False, help="Show stripped native CoT reasoning.")
def run_cmd(agent_home: Path | None, watch: bool, thinking: bool) -> None:
    """Run embedded CognitiveEngine + AdaptiveScheduler in a single interactive process."""
    asyncio.run(_run_embedded(agent_home, show_watch=watch, show_thinking=thinking))


from gwa.cli.harness_cmds import register_harness_commands as _register_harness_commands  # noqa: E402

_register_harness_commands(cli)
