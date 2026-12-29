"""Dual-Process Cognitive Engine: non-blocking System 1 and epoch-fenced System 2."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from gwa import __version__
from gwa.assets.manager import AssetManager, UIConfig
from gwa.bootstrap import bootstrap_agent_home, get_cold_start_pack
from gwa.cognition.activity import ActivityJournal
from gwa.cognition.consolidation import MemoryConsolidator
from gwa.cognition.context import build_system1_messages, build_system2_snapshot
from gwa.cognition.drives import DriveEngine, ProactiveGateStatus
from gwa.cognition.impulses import Impulse, ImpulseCompetition
from gwa.config import GWAConfig
from gwa.llm.client import LLMClient, LLMResponse, ToolCallRequest, TraceLogger
from gwa.mcp.manager import MCPManager, MCPServerStatus
from gwa.media.store import MediaStore
from gwa.media.voice import STTProvider, TTSProvider, build_voice_providers
from gwa.permissions.policy import PermissionEngine
from gwa.skills.manager import SkillManager, build_skill_tools
from gwa.storage.db import StateStore
from gwa.storage.models import DialogueEntry, Episode, PermissionApproval
from gwa.storage.vector import MemoryRetriever
from gwa.tools.cognitive import build_cognitive_tools
from gwa.tools.registry import ToolContext, ToolRegistry, ToolResult
from gwa.tools.sandbox import build_sandbox_tools
from gwa.tools.web import build_web_tools

_MAX_SYSTEM1_STEPS = 5
_MAX_SYSTEM2_STEPS = 4
_SUBSCRIBER_QUEUE_MAXSIZE = 256
_PROACTIVE_TOOL_NAME = "message_user"
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_SECRET_CONFIG_FIELDS = (
    "api_key",
    "tavily_api_key",
    "brave_api_key",
    "serper_api_key",
    "voice_stt_api_key",
    "voice_tts_api_key",
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _detect_language(text: str, default: str) -> str:
    if _CJK_RE.search(text):
        return "zh-CN"
    if _LATIN_RE.search(text):
        return "en"
    return default


def _format_assistant_tool_call_message(resp: LLMResponse) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": resp.content or None,
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": tc.raw_arguments or json.dumps(tc.arguments, ensure_ascii=False),
                },
            }
            for tc in resp.tool_calls
        ],
    }


async def _invoke_token_callback(
    cb: Callable[[str], Awaitable[None] | None] | None,
    token: str,
) -> None:
    if cb is None or not token:
        return
    outcome = cb(token)
    if inspect.isawaitable(outcome):
        await outcome


async def _invoke_event_callback(
    cb: Callable[[dict[str, Any]], Awaitable[None] | None] | None,
    payload: dict[str, Any],
) -> None:
    if cb is None:
        return
    outcome = cb(payload)
    if inspect.isawaitable(outcome):
        await outcome


class _MeteredLLM:
    """Thin internal proxy recording token usage for helper cognitive modules."""

    def __init__(self, inner: Any, store: StateStore) -> None:
        self._inner = inner
        self._store = store

    async def chat(self, *args: Any, **kwargs: Any) -> LLMResponse:
        resp: LLMResponse = await self._inner.chat(*args, **kwargs)
        if resp.prompt_tokens or resp.completion_tokens:
            self._store.record_token_usage(resp.prompt_tokens, resp.completion_tokens)
        return resp

    async def embed(self, texts: list[str]) -> list[list[float]] | None:
        return await self._inner.embed(texts)


@dataclass(frozen=True)
class EngineEvent:
    """Live observability event broadcast to CLI/SSE subscribers."""

    type: str
    payload: dict[str, Any]
    timestamp: str


def _build_executive_system_prompt(
    workspace_snapshot: str,
    impulses: list[Impulse],
    gate: ProactiveGateStatus,
    language: str,
) -> str:
    is_zh = language.lower().startswith("zh")
    if impulses:
        impulse_lines = [
            (
                f"- [{imp.module}] urge={imp.urge_score:.2f}"
                + (f" thread={imp.target_thread_id}" if imp.target_thread_id else "")
                + f": {imp.proposal or '(pass)'}"
                + (f" (ref: {imp.grounding_ref})" if imp.grounding_ref else "")
            )
            for imp in impulses
        ]
    else:
        impulse_lines = ["(none)"]

    social_imp = next((imp for imp in impulses if imp.module == "social"), None)
    strong_social = bool(gate.allowed and social_imp and social_imp.urge_score >= 0.70 and social_imp.proposal)

    if is_zh:
        if strong_social:
            gate_note = (
                "主动搭话门控已开放，且 Social 冲动较强：如果你手里已经有具体的外部发现、实验结果或真心想聊的切入点，"
                "请优先在本轮调用一次 message_user，用自然、简短、像真人随口搭话的语气主动开口"
                "（不要写成正式工作汇报，也不要堆砌要点）；可以在发完消息前后顺手更新笔记或线索。"
            )
        elif gate.allowed:
            gate_note = (
                "主动搭话门控已开放：若确实有具体发现或值得交流的问题，可调用 message_user；否则不要打扰。"
            )
        else:
            gate_note = f"主动搭话门控已关闭（{gate.reason}）：本轮无法向用户发送消息。"
        header = (
            "你是后台自主循环的 Executive 模块。下面提供的是结构化内部状态快照，"
            "不是用户发来的新聊天消息。你的普通文本输出只会写入私有 inner_stream（决策记录），"
            "用户完全看不到；只有显式调用 message_user 才会发给用户。\n"
            f"{gate_note}\n"
            "请选择最值得推进的一个具体方向，调用真实工具（检索、读网页、运行脚本、读写笔记、"
            "更新线索、记录观点或主动搭话），或若当前无需行动则直接简短说明休眠原因。"
        )
    else:
        if strong_social:
            gate_note = (
                "Proactive gate is OPEN with a strong Social impulse: since you already have a concrete "
                "external discovery, experiment result, or genuine question worth sharing, prioritize calling "
                "message_user once this cycle with a brief, natural, human opener (casual and specific—not a "
                "formal status report or bullet list). You may also update notes/threads alongside it."
            )
        elif gate.allowed:
            gate_note = (
                "Proactive gate is OPEN: call message_user only if you have a concrete discovery or "
                "meaningful question worth sharing; otherwise stay silent."
            )
        else:
            gate_note = f"Proactive gate is CLOSED ({gate.reason}): you cannot message the user this cycle."
        header = (
            "You are the Executive module of the background autonomous cycle. The content below is "
            "a structured internal workspace snapshot, NOT a new user chat message. Ordinary text "
            "goes ONLY to your private inner_stream (decision log) and is invisible to the user; "
            "only an explicit message_user tool call reaches the user.\n"
            f"{gate_note}\n"
            "Pick the single most worthwhile concrete direction and execute real tool calls "
            "(web search/fetch, shell, notes, thread/belief updates, or message_user), or briefly explain "
            "resting if no action is warranted."
        )

    if is_zh:
        activity_note = (
            '在本轮第一次响应中，请附上一段可以给用户看的简短活动说明：'
            '<activity>{"direction":"所选方向","reason":"选择该方向的一条可说明的依据"}</activity>。'
            '这段说明只在活动页可见，不是聊天消息。不要包含私有推理、敏感数据或凭空假设的依据。'
            '在提供说明的同时照常发出工具调用。'
        )
    else:
        activity_note = (
            'In the first response, include a brief user-facing activity note: '
            '<activity>{"direction":"chosen direction","reason":"one concrete reason for this choice"}</activity>. '
            'This appears in the Activity view, separate from chat. Omit private reasoning, sensitive data, '
            'and unsupported assumptions. Include any tool calls in the same response as usual.'
        )
    return "\n\n".join(
        [
            header,
            activity_note,
            "<competing_impulses>\n" + "\n".join(impulse_lines) + "\n</competing_impulses>",
            workspace_snapshot,
        ]
    )


class CognitiveEngine:
    """Dual-Process GWT engine coordinating non-blocking System 1 and epoch-fenced System 2."""

    def __init__(self, config: GWAConfig, llm: LLMClient | None = None) -> None:
        self.config = config
        self.agent_home: Path = bootstrap_agent_home(config)
        self.workspace_dir: Path = self.agent_home / "workspace"
        self.trace_logger = TraceLogger(self.agent_home / "logs" / "traces.jsonl")

        self.store = StateStore(self.agent_home / "state.db")
        pack = get_cold_start_pack(config.default_language)
        self.store.initialize(seed_threads=pack.seed_threads)

        self.retriever = MemoryRetriever(self.store)
        self.drives = DriveEngine(config)
        self.llm: Any = llm if llm is not None else LLMClient(config, trace_logger=self.trace_logger)

        self.registry = ToolRegistry()
        for spec in build_sandbox_tools(self.workspace_dir, config):
            self.registry.register(spec)
        for spec in build_web_tools(config):
            self.registry.register(spec)
        for spec in build_cognitive_tools(self.store, on_proactive_message=self._on_proactive_message):
            self.registry.register(spec)

        self.skill_manager = SkillManager(self.agent_home / "skills")
        for spec in build_skill_tools(self.skill_manager):
            self.registry.register(spec)

        self.asset_manager = AssetManager(self.agent_home, self.store, config)
        self.media_store = MediaStore(self.agent_home / "media")
        self.stt_provider: STTProvider
        self.tts_provider: TTSProvider
        self.stt_provider, self.tts_provider = build_voice_providers(config)

        self.permission_engine = PermissionEngine(
            permissions_path=self.agent_home / "permissions.toml",
            store=self.store,
            workspace_dir=self.workspace_dir,
            approval_timeout_sec=config.approval_timeout_sec,
            on_approval_requested=self._on_approval_requested,
        )
        self.registry.set_permission_engine(self.permission_engine)

        self.mcp_manager = MCPManager(
            self.agent_home / "mcp.json",
            self.registry,
            max_output_bytes=config.mcp_max_output_bytes,
            on_status_change=self._on_mcp_status_change,
        )

        self.interaction_epoch: int = 0
        self._pet_state: str = "sleeping" if self.asset_manager.get_ui_config().sleeping else "idle"
        self._workspace_lock = asyncio.Lock()
        self._s2_lock = asyncio.Lock()
        self._subscribers: set[asyncio.Queue[EngineEvent]] = set()
        self.activity = ActivityJournal(self.store, self._emit)
        self._in_flight_autonomous_tool: dict[str, Any] | None = None

        metered_llm = _MeteredLLM(self.llm, self.store)
        self._impulses = ImpulseCompetition(metered_llm)  # type: ignore[arg-type]
        self._consolidator = MemoryConsolidator(metered_llm, self.store)  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # Lifecycle & companion UI controls
    # ------------------------------------------------------------------

    @property
    def is_sleeping(self) -> bool:
        """Return whether companion sleep mode is currently persisted as enabled."""
        return self.asset_manager.get_ui_config().sleeping

    @property
    def pet_state(self) -> str:
        """Return the last emitted normalized companion pet state."""
        return self._pet_state

    async def startup(self) -> None:
        """Expire stale approvals, connect enabled MCP servers, and emit initial pet state."""
        self.store.expire_stale_approvals()
        await self.mcp_manager.startup()
        self._sync_resting_pet_state("startup")

    async def shutdown(self) -> None:
        """Gracefully terminate connected MCP server subprocesses and sessions."""
        await self.mcp_manager.shutdown()

    def set_sleeping(self, sleeping: bool) -> UIConfig:
        """Persist companion sleep mode (orthogonal to scheduler.paused) and broadcast updates."""
        ui = self.asset_manager.update_ui_config(sleeping=sleeping)
        self._emit("ui_config_updated", ui.to_dict())
        if sleeping:
            self._emit_pet_state("sleeping", "user")
        else:
            self._sync_resting_pet_state("wake")
        return ui

    def set_muted(self, muted: bool) -> UIConfig:
        """Persist companion voice mute state and broadcast ui_config_updated."""
        ui = self.asset_manager.update_ui_config(muted=muted)
        self._emit("ui_config_updated", ui.to_dict())
        return ui

    def update_ui_config(
        self,
        *,
        active_pet: str | None = None,
        active_theme: str | None = None,
        muted: bool | None = None,
        sleeping: bool | None = None,
    ) -> UIConfig:
        """Persist runtime UI configuration changes and broadcast live SSE updates."""
        ui = self.asset_manager.update_ui_config(
            active_pet=active_pet,
            active_theme=active_theme,
            muted=muted,
            sleeping=sleeping,
        )
        self._emit("ui_config_updated", ui.to_dict())
        if sleeping is not None:
            if sleeping:
                self._emit_pet_state("sleeping", "ui_config")
            else:
                self._sync_resting_pet_state("ui_config")
        return ui

    def _emit_pet_state(self, state: str, detail: str = "") -> None:
        self._pet_state = state
        self._emit("pet_state", {"state": state, "detail": detail})

    def _sync_resting_pet_state(self, detail: str = "") -> None:
        if self.is_sleeping:
            self._emit_pet_state("sleeping", detail)
        elif self.store.list_approvals(status="pending", limit=1):
            self._emit_pet_state("approval", detail)
        else:
            self._emit_pet_state("idle", detail)

    def _on_approval_requested(self, approval: PermissionApproval) -> None:
        try:
            args = json.loads(approval.args_json or "{}")
        except json.JSONDecodeError:
            args = {}
        self._emit(
            "permission_requested",
            {
                "id": approval.id,
                "channel": approval.channel,
                "tool_name": approval.tool_name,
                "args": args,
                "reason": approval.reason,
                "created_at": approval.created_at,
            },
        )
        if not self.is_sleeping:
            self._emit_pet_state("approval", approval.tool_name)

    def _on_mcp_status_change(self, status: MCPServerStatus) -> None:
        self._emit("mcp_status", status.to_dict())

    # ------------------------------------------------------------------
    # Event subscription & broadcast
    # ------------------------------------------------------------------

    def subscribe(self) -> asyncio.Queue[EngineEvent]:
        """Register a bounded queue to receive live observability events."""
        q: asyncio.Queue[EngineEvent] = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_MAXSIZE)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[EngineEvent]) -> None:
        """Remove a previously registered subscriber queue."""
        self._subscribers.discard(q)

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        event = EngineEvent(type=event_type, payload=payload, timestamp=_iso_now())
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def _on_proactive_message(self, entry: DialogueEntry) -> None:
        payload = asdict(entry)
        ui = self.asset_manager.get_ui_config()
        if (
            self.config.voice_auto_speak_proactive
            and not ui.muted
            and not ui.sleeping
            and entry.content.strip()
        ):
            try:
                audio = await self.tts_provider.synthesize(
                    entry.content,
                    voice=None,
                    output_format="mp3",
                )
                meta = self.media_store.save_bytes(audio.data, audio.mime_type)
                entry = self.store.append_dialogue_attachment(entry.id, meta)
                payload = asdict(entry)
                payload["audio_url"] = f"/api/media/{meta['id']}"
            except Exception as exc:
                self.trace_logger.write(
                    "voice_error",
                    {"channel": "autonomous", "dialogue_id": entry.id, "error": str(exc)},
                )
        self._emit("proactive_message", payload)
        if not ui.sleeping:
            self._emit_pet_state("proactive", f"dialogue:{entry.id}")

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    def _read_self_md(self) -> str:
        self_path = self.agent_home / "SELF.md"
        if self_path.is_file():
            return self_path.read_text(encoding="utf-8")
        return get_cold_start_pack(self.config.default_language).self_md

    def _active_language(self, latest_user_text: str | None = None) -> str:
        if latest_user_text is not None:
            return _detect_language(latest_user_text, self.config.default_language)
        recent = self.store.get_recent_dialogue(limit=20)
        for entry in reversed(recent):
            if entry.role == "user":
                return _detect_language(entry.content, self.config.default_language)
        return self.config.default_language

    def _allowed_tool_names(self, *, include_proactive: bool) -> set[str]:
        names = set(self.registry.names())
        if not include_proactive:
            names.discard(_PROACTIVE_TOOL_NAME)
        return names

    def _has_grounded_discovery(self) -> bool:
        recent_actions = self.store.get_recent_actions(limit=10)
        if any(a.success and a.novelty_score >= 0.4 for a in recent_actions):
            return True
        recent_beliefs = self.store.list_beliefs(limit=10)
        if any(b.provenance == "external_observed" for b in recent_beliefs):
            return True
        active_threads = self.store.list_threads("active")
        return any(t.origin == "user" for t in active_threads)

    async def _recall_episodes(self, query: str, top_k: int = 5) -> list[Episode]:
        if not query.strip() or not self.store.list_episodes(limit=1):
            return []
        query_embedding: list[float] | None = None
        if self.config.embedding_model and self.store.fetch_episodes_with_embeddings():
            try:
                vecs = await self.llm.embed([query])
                if vecs and len(vecs) == 1:
                    query_embedding = vecs[0]
            except Exception:
                query_embedding = None
        return self.retriever.search(query, query_embedding=query_embedding, top_k=top_k)

    def _list_workspace_files(self, max_entries: int = 200) -> list[str]:
        if not self.workspace_dir.exists():
            return []
        ws_root = self.workspace_dir.resolve()
        ignored_dirs = {"__pycache__", "node_modules"}
        files: list[str] = []
        for root_str, dirnames, filenames in os.walk(ws_root, followlinks=False):
            dirnames.sort()
            filenames.sort()
            cur_dir = Path(root_str)
            safe_dirs: list[str] = []
            for d in dirnames:
                if d.startswith(".") or d in ignored_dirs:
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
                files.append(fp.relative_to(ws_root).as_posix())
                if len(files) >= max_entries:
                    return files
        return files

    async def _call_registry_execute(
        self,
        name: str,
        arguments: dict[str, Any],
        ctx: ToolContext,
    ) -> ToolResult:
        execute_fn = self.registry.execute
        try:
            sig = inspect.signature(execute_fn)
        except (TypeError, ValueError):
            return await execute_fn(name, arguments, ctx=ctx)
        params = sig.parameters
        if "ctx" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            return await execute_fn(name, arguments, ctx=ctx)
        return await execute_fn(name, arguments)

    async def _execute_and_log_tool(
        self,
        *,
        channel: str,
        tc: ToolCallRequest,
    ) -> ToolResult:
        t0 = time.monotonic()
        if tc.parse_error:
            result = ToolResult(
                success=False,
                output=tc.parse_error,
                summary=f"{tc.name} parse error",
            )
            duration_ms = int((time.monotonic() - t0) * 1000)
            self.store.append_action(
                channel=channel,
                tool_name=tc.name,
                args_json=tc.raw_arguments or "{}",
                result_summary=result.summary,
                result_raw=result.output,
                success=False,
                novelty_score=0.0,
                duration_ms=duration_ms,
            )
            self._emit(
                "tool_result",
                {
                    "channel": channel,
                    "tool_name": tc.name,
                    "success": False,
                    "summary": result.summary,
                    "novelty_score": 0.0,
                    "duration_ms": duration_ms,
                },
            )
            return result

        self._emit(
            "tool_call",
            {
                "channel": channel,
                "tool_name": tc.name,
                "arguments": tc.arguments,
            },
        )

        thread_id = tc.arguments.get("thread_id") if isinstance(tc.arguments, dict) else None
        if not isinstance(thread_id, str):
            thread_id = None
        ctx_channel: Literal["chat", "autonomous"] = (
            "chat" if channel == "chat" else "autonomous"
        )
        tool_intent = ""
        if isinstance(tc.arguments, dict):
            for key in ("purpose", "intent"):
                raw_intent = tc.arguments.get(key)
                if isinstance(raw_intent, str) and raw_intent.strip():
                    tool_intent = raw_intent.strip()
                    break
        if not tool_intent and ctx_channel == "autonomous":
            active_round = self.activity.active
            if active_round is not None:
                tool_intent = (active_round.direction or active_round.reason or "").strip()
        ctx = ToolContext(channel=ctx_channel, thread_id=thread_id, intent=tool_intent)

        if self.registry.is_workspace_mutating(tc.name):
            async with self._workspace_lock:
                result = await self._call_registry_execute(tc.name, tc.arguments, ctx)
        else:
            result = await self._call_registry_execute(tc.name, tc.arguments, ctx)

        duration_ms = int((time.monotonic() - t0) * 1000)
        args_json = json.dumps(tc.arguments, ensure_ascii=False)

        self.store.append_action(
            channel=channel,
            tool_name=tc.name,
            args_json=args_json,
            result_summary=result.summary,
            result_raw=result.output,
            success=result.success,
            novelty_score=result.novelty_score if result.success else 0.0,
            duration_ms=duration_ms,
            thread_id=thread_id,
        )
        self._emit(
            "tool_result",
            {
                "channel": channel,
                "tool_name": tc.name,
                "success": result.success,
                "summary": result.summary,
                "novelty_score": result.novelty_score if result.success else 0.0,
                "duration_ms": duration_ms,
            },
        )
        return result

    def _record_reasoning(self, *, channel: str, trace_tag: str, reasoning: str) -> None:
        cleaned = reasoning.strip()
        if not cleaned:
            return
        payload = {"channel": channel, "trace_tag": trace_tag, "reasoning": cleaned}
        self.trace_logger.write("thinking", payload)
        self._emit("thinking", payload)

    # ------------------------------------------------------------------
    # System 1: Non-blocking streaming chat path
    # ------------------------------------------------------------------

    async def handle_user_message(
        self,
        content: str,
        on_token: Callable[[str], Awaitable[None] | None] | None = None,
        *,
        attachment_ids: list[str] | None = None,
        speak: bool = False,
        on_audio_ready: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        on_voice_error: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> DialogueEntry:
        """Process a user message on the fast System 1 path without waiting on System 2."""
        self.interaction_epoch += 1
        if self.is_sleeping:
            self.set_sleeping(False)

        now = _utc_now()
        self.drives.on_user_message(self.store, now=now)

        user_attachments: list[dict[str, Any]] = []
        for media_id in attachment_ids or []:
            meta = self.media_store.get_metadata(media_id)
            if meta is not None:
                user_attachments.append(meta)

        self.store.append_dialogue(
            "user",
            "user_input",
            content,
            delivered=True,
            attachments=user_attachments,
        )

        self._emit_pet_state("thinking", "system1")
        language = self._active_language(content)
        recalled = await self._recall_episodes(content, top_k=5)
        skill_catalog = self.skill_manager.format_catalog()
        messages = build_system1_messages(
            self_md=self._read_self_md(),
            store=self.store,
            recalled=recalled,
            language=language,
            now=now,
            dialogue_limit=self.config.dialogue_window_messages,
            skill_catalog=skill_catalog,
            media_store=self.media_store,
            vision_enabled=self.config.vision_enabled,
            max_vision_images=self.config.max_vision_images_in_context,
            live_activity=self.activity.recent(2),
            in_flight_tool=self._in_flight_autonomous_tool,
        )

        # System 1 NEVER exposes message_user (replies go directly into dialogue).
        s1_tools = self.registry.openai_schemas(self._allowed_tool_names(include_proactive=False))
        final_content = ""
        emitted_talking = False

        async def _on_content(tok: str) -> None:
            nonlocal emitted_talking
            if tok and not emitted_talking:
                emitted_talking = True
                self._emit_pet_state("talking", "system1")
            await _invoke_token_callback(on_token, tok)

        s1_tool_summaries: list[str] = []

        for _step in range(_MAX_SYSTEM1_STEPS):
            resp: LLMResponse = await self.llm.chat(
                messages,
                tier="main",
                thinking_mode=self.config.chat_thinking_mode,
                tools=s1_tools,
                max_tokens=2048,
                on_content=_on_content if on_token is not None else None,
                trace_tag="system1_chat",
            )
            if resp.prompt_tokens or resp.completion_tokens:
                self.store.record_token_usage(resp.prompt_tokens, resp.completion_tokens, now=now)
            self._record_reasoning(
                channel="chat",
                trace_tag="system1_chat",
                reasoning=resp.reasoning,
            )

            if resp.content:
                final_content = resp.content

            if not resp.tool_calls:
                break

            messages.append(_format_assistant_tool_call_message(resp))
            for tc in resp.tool_calls:
                if tc.name == _PROACTIVE_TOOL_NAME:
                    result = ToolResult(
                        success=False,
                        output="message_user is not allowed during System 1 chat.",
                        summary="message_user blocked in System 1",
                    )
                else:
                    result = await self._execute_and_log_tool(channel="chat", tc=tc)
                    s1_tool_summaries.append(f"{tc.name}: {result.summary}\n{result.output[:400]}")
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": result.output,
                    }
                )

        # If the bounded tool loop finished with tool calls and produced no visible reply,
        # force a no-tool synthesis call so the user never receives an empty message.
        if not final_content.strip():
            wrap_notice = (
                "本轮工具调用已结束。请不要再调用任何工具，直接用自然、简洁的口语回答用户刚才的话。"
                if language.lower().startswith("zh")
                else "Tool execution for this turn is finished. Do NOT call any more tools; reply directly to the user in plain, natural language."
            )
            wrap_messages = list(messages) + [{"role": "system", "content": wrap_notice}]
            wrap_resp: LLMResponse = await self.llm.chat(
                wrap_messages,
                tier="main",
                thinking_mode=self.config.chat_thinking_mode,
                tools=None,
                max_tokens=2048,
                on_content=_on_content if on_token is not None else None,
                trace_tag="system1_chat_wrapup",
            )
            if wrap_resp.prompt_tokens or wrap_resp.completion_tokens:
                self.store.record_token_usage(
                    wrap_resp.prompt_tokens, wrap_resp.completion_tokens, now=now
                )
            self._record_reasoning(
                channel="chat",
                trace_tag="system1_chat_wrapup",
                reasoning=wrap_resp.reasoning,
            )
            final_content = wrap_resp.content

            # Some providers still hallucinate tool_calls with empty content when prior
            # role="tool" messages are present; retry with a clean tool-free summary.
            if not final_content.strip():
                base_messages = build_system1_messages(
                    self_md=self._read_self_md(),
                    store=self.store,
                    recalled=recalled,
                    language=language,
                    now=now,
                    dialogue_limit=self.config.dialogue_window_messages,
                    skill_catalog=skill_catalog,
                    media_store=self.media_store,
                    vision_enabled=self.config.vision_enabled,
                    max_vision_images=self.config.max_vision_images_in_context,
                    live_activity=self.activity.recent(2),
                    in_flight_tool=self._in_flight_autonomous_tool,
                )
                tool_digest = "\n---\n".join(s1_tool_summaries[-5:]) or "(none)"
                base_messages[0]["content"] += (
                    f"\n\n<turn_tool_results>\n{tool_digest}\n</turn_tool_results>\n{wrap_notice}"
                )
                fallback_resp: LLMResponse = await self.llm.chat(
                    base_messages,
                    tier="main",
                    thinking_mode="off",
                    tools=None,
                    max_tokens=2048,
                    on_content=_on_content if on_token is not None else None,
                    trace_tag="system1_chat_wrapup_clean",
                )
                if fallback_resp.prompt_tokens or fallback_resp.completion_tokens:
                    self.store.record_token_usage(
                        fallback_resp.prompt_tokens, fallback_resp.completion_tokens, now=now
                    )
                final_content = fallback_resp.content

        reply = self.store.append_dialogue(
            "assistant",
            "reactive_reply",
            final_content,
            delivered=True,
        )

        # Synthesize TTS strictly BEFORE returning so callers emit audio_ready/voice_error before terminal done.
        if speak and final_content.strip():
            if not emitted_talking:
                emitted_talking = True
                self._emit_pet_state("talking", "tts")
            try:
                audio = await self.tts_provider.synthesize(
                    final_content,
                    voice=None,
                    output_format="mp3",
                )
                audio_meta = self.media_store.save_bytes(audio.data, audio.mime_type)
                reply = self.store.append_dialogue_attachment(reply.id, audio_meta)
                await _invoke_event_callback(
                    on_audio_ready,
                    {
                        "audio_url": f"/api/media/{audio_meta['id']}",
                        "attachment_id": audio_meta["id"],
                        "mime_type": audio_meta["mime_type"],
                    },
                )
            except Exception as exc:
                self.trace_logger.write(
                    "voice_error",
                    {"channel": "chat", "dialogue_id": reply.id, "error": str(exc)},
                )
                await _invoke_event_callback(on_voice_error, {"error": str(exc)})

        self._sync_resting_pet_state("system1_done")
        return reply

    # ------------------------------------------------------------------
    # System 2: Epoch-fenced autonomous cognitive cycle
    # ------------------------------------------------------------------

    async def _execute_autonomous_tool(self, tc: ToolCallRequest) -> ToolResult:
        self.activity.tool_started(tc.name)
        self._in_flight_autonomous_tool = {
            "name": tc.name,
            "arguments": dict(tc.arguments) if isinstance(tc.arguments, dict) else {},
        }
        try:
            result = await self._execute_and_log_tool(channel="autonomous", tc=tc)
        finally:
            self._in_flight_autonomous_tool = None
        self.activity.tool_finished(success=result.success, summary=result.summary)
        return result

    async def run_autonomous_cycle(self, force: bool = False) -> dict[str, Any]:
        """Run one System 2 autonomous cycle with budget guardrails and epoch fencing."""
        async with self._s2_lock, self.activity.scope():
            start_epoch = self.interaction_epoch
            now = _utc_now()

            if not force:
                if self.store.get_cycles_last_hour(now=now) >= self.config.max_autonomous_cycles_per_hour:
                    return {
                        "status": "skipped",
                        "reason": "hourly_cycle_budget",
                        "suppressed_proactive": False,
                        "interrupted": False,
                        "spoke_to_user": False,
                        "took_action": False,
                        "max_novelty": 0.0,
                        "next_interval_sec": float(self.config.max_idle_interval_sec),
                    }
                if self.store.get_daily_tokens(now=now) >= self.config.max_daily_tokens:
                    return {
                        "status": "skipped",
                        "reason": "daily_token_budget",
                        "suppressed_proactive": False,
                        "interrupted": False,
                        "spoke_to_user": False,
                        "took_action": False,
                        "max_novelty": 0.0,
                        "next_interval_sec": float(self.config.max_idle_interval_sec),
                    }

            drives = self.drives.update_before_cycle(self.store, now=now)
            self._emit("drive_update", asdict(drives))
            self.store.record_autonomous_cycle(now=now)
            self.activity.start(now)

            language = self._active_language()
            has_grounded = self._has_grounded_discovery()
            gate = self.drives.check_proactive_gate(
                drives,
                has_grounded_discovery=has_grounded,
                now=now,
                sleeping=self.is_sleeping,
            )

            # Run Sleep consolidation when pressure is full, unless an urgent proactive
            # sharing window is currently open (let the agent act on it first).
            if drives.consolidation_pressure >= 1.0 and not gate.allowed:
                self.activity.set_phase("consolidating")
                cons_res = await self._consolidator.run(language)
                drives = self.store.get_drives()
                cons_payload = asdict(cons_res)
                self._emit("consolidation", cons_payload)
                self._emit("drive_update", asdict(drives))
                keep_active = (
                    drives.curiosity >= 0.6
                    or drives.social_urge >= self.config.proactive_threshold
                )
                self.activity.finish("consolidated")
                return {
                    "status": "consolidated",
                    "consolidation": cons_payload,
                    "suppressed_proactive": False,
                    "interrupted": False,
                    "spoke_to_user": False,
                    "took_action": False,
                    "max_novelty": 0.0,
                    "next_interval_sec": self.drives.compute_next_interval_sec(
                        drives, took_action=keep_active
                    ),
                }

            active_threads = self.store.list_threads("active")
            recall_query = " ".join(t.title for t in active_threads[:3]).strip()
            recalled = await self._recall_episodes(recall_query, top_k=5)

            workspace_snapshot = build_system2_snapshot(
                self_md=self._read_self_md(),
                store=self.store,
                recalled=recalled,
                drives=drives,
                language=language,
                now=now,
                skill_catalog=self.skill_manager.format_catalog(),
            )

            if not self.is_sleeping:
                self._emit_pet_state("thinking", "system2")
            impulses = await self._impulses.gather(workspace_snapshot, drives, gate, language)
            for imp in impulses:
                self._emit("impulse", asdict(imp))
            self.activity.set_phase("planning")

            # Expose message_user ONLY when Proactive Gate passes.
            s2_tools = self.registry.openai_schemas(
                self._allowed_tool_names(include_proactive=gate.allowed)
            )
            exec_messages: list[dict[str, Any]] = [
                {
                    "role": "system",
                    "content": _build_executive_system_prompt(
                        workspace_snapshot=workspace_snapshot,
                        impulses=impulses,
                        gate=gate,
                        language=language,
                    ),
                }
            ]

            suppressed_proactive = False
            interrupted = False
            spoke_to_user = False
            took_action = False
            max_novelty = 0.0
            wrote_inner = False
            executed_summaries: list[str] = []

            for step in range(_MAX_SYSTEM2_STEPS):
                if self.interaction_epoch != start_epoch:
                    interrupted = True
                    break

                resp: LLMResponse = await self.llm.chat(
                    exec_messages,
                    tier="main",
                    thinking_mode=self.config.executive_thinking_mode,
                    tools=s2_tools,
                    max_tokens=4096,
                    trace_tag="system2_executive",
                )
                if resp.prompt_tokens or resp.completion_tokens:
                    self.store.record_token_usage(resp.prompt_tokens, resp.completion_tokens)
                self._record_reasoning(
                    channel="autonomous",
                    trace_tag="system2_executive",
                    reasoning=resp.reasoning,
                )

                decision_text = resp.content.strip()
                self.activity.record_direction(decision_text)
                if decision_text:
                    kind = "decision" if step == 0 else "reflection"
                    self.store.append_inner(kind, decision_text)
                    wrote_inner = True
                elif step == 0 and resp.tool_calls:
                    top_imp = max(impulses, key=lambda i: i.urge_score, default=None)
                    early_parts: list[str] = []
                    if top_imp and top_imp.proposal:
                        early_parts.append(f"[{top_imp.module}] {top_imp.proposal}")
                    planned_names = ", ".join(tc.name for tc in resp.tool_calls[:4])
                    if planned_names:
                        early_parts.append(f"calling: {planned_names}")
                    early_decision = " | ".join(early_parts)
                    if early_decision:
                        self.store.append_inner(
                            "decision",
                            early_decision,
                            thread_id=top_imp.target_thread_id if top_imp else None,
                        )
                        wrote_inner = True
                        decision_text = early_decision

                if step == 0 and decision_text:
                    self._emit(
                        "ignition",
                        {
                            "decision": decision_text,
                            "impulses": [asdict(i) for i in impulses],
                            "gate_allowed": gate.allowed,
                            "gate_reason": gate.reason,
                        },
                    )

                if not resp.tool_calls:
                    break

                exec_messages.append(_format_assistant_tool_call_message(resp))
                for tc in resp.tool_calls:
                    epoch_changed = self.interaction_epoch != start_epoch
                    if tc.name == _PROACTIVE_TOOL_NAME:
                        if not gate.allowed or self.is_sleeping:
                            block_reason = "sleeping" if self.is_sleeping else gate.reason
                            result = ToolResult(
                                success=False,
                                output=f"Blocked by Proactive Gate: {block_reason}",
                                summary="message_user blocked by gate",
                            )
                        elif epoch_changed:
                            suppressed_proactive = True
                            interrupted = True
                            self.trace_logger.write(
                                "suppressed_proactive",
                                {
                                    "start_epoch": start_epoch,
                                    "current_epoch": self.interaction_epoch,
                                    "arguments": tc.arguments,
                                },
                            )
                            result = ToolResult(
                                success=False,
                                output="Suppressed: user intervened (interaction_epoch changed).",
                                summary="message_user suppressed (epoch changed)",
                            )
                        elif spoke_to_user:
                            result = ToolResult(
                                success=False,
                                output="Blocked: already sent a proactive message in this cycle.",
                                summary="message_user blocked (already spoke)",
                            )
                        else:
                            result = await self._execute_autonomous_tool(tc)
                            if result.success:
                                spoke_to_user = True
                                took_action = True
                                executed_summaries.append(result.summary)
                    elif epoch_changed:
                        # Yield immediately without launching new side effects; earlier
                        # completed action_log entries remain safely persisted.
                        interrupted = True
                        break
                    else:
                        if not self.is_sleeping:
                            self._emit_pet_state("exploring", tc.name)
                        result = await self._execute_autonomous_tool(tc)
                        took_action = True
                        executed_summaries.append(result.summary)
                        if result.success:
                            max_novelty = max(max_novelty, result.novelty_score)
                        if self.interaction_epoch != start_epoch:
                            interrupted = True

                    exec_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": result.output,
                        }
                    )

                if interrupted or self.interaction_epoch != start_epoch:
                    interrupted = True
                    break

            # Ensure inner_stream & ignition always record a grounded trace when
            # Executive acted purely via tool_calls with empty visible content.
            if not wrote_inner:
                top_imp = max(impulses, key=lambda i: i.urge_score, default=None)
                parts: list[str] = []
                if top_imp and top_imp.proposal:
                    parts.append(f"[{top_imp.module}] {top_imp.proposal}")
                if executed_summaries:
                    parts.append("executed: " + "; ".join(executed_summaries[:4]))
                fallback_decision = " | ".join(parts) or "quiet cycle (no action)"
                self.store.append_inner(
                    "decision",
                    fallback_decision,
                    thread_id=top_imp.target_thread_id if top_imp else None,
                )
                self._emit(
                    "ignition",
                    {
                        "decision": fallback_decision,
                        "impulses": [asdict(i) for i in impulses],
                        "gate_allowed": gate.allowed,
                        "gate_reason": gate.reason,
                    },
                )

            if not interrupted or took_action:
                drives = self.drives.recalibrate_after_cycle(
                    self.store,
                    max_novelty=max_novelty,
                    spoke_to_user=spoke_to_user,
                    took_action=took_action,
                    now=_utc_now(),
                )
            else:
                drives = self.store.get_drives()
            self._emit("drive_update", asdict(drives))

            if not spoke_to_user:
                self._sync_resting_pet_state("system2_done")

            next_interval = self.drives.compute_next_interval_sec(drives, took_action=took_action)
            if interrupted:
                self.activity.finish("interrupted", "user_intervened")
            else:
                outcome = "shared_message" if spoke_to_user else "acted" if took_action else "no_action"
                self.activity.finish("completed", outcome)
            return {
                "status": "interrupted" if interrupted else "completed",
                "suppressed_proactive": suppressed_proactive,
                "interrupted": interrupted,
                "spoke_to_user": spoke_to_user,
                "took_action": took_action,
                "max_novelty": max_novelty,
                "gate_allowed": gate.allowed,
                "gate_reason": gate.reason,
                "impulses": [asdict(i) for i in impulses],
                "next_interval_sec": next_interval,
            }

    # ------------------------------------------------------------------
    # State snapshot & external-agent introspection
    # ------------------------------------------------------------------

    def get_state_snapshot(self) -> dict[str, Any]:
        """Return a serializable snapshot of drives, memory, budgets, and workspace files."""
        return {
            "drives": asdict(self.store.get_drives()),
            "active_threads": [asdict(t) for t in self.store.list_threads("active")],
            "beliefs": [asdict(b) for b in self.store.list_beliefs(limit=30)],
            "user_facts": [asdict(f) for f in self.store.list_user_facts(limit=30)],
            "daily_tokens": self.store.get_daily_tokens(),
            "hourly_cycles": self.store.get_cycles_last_hour(),
            "interaction_epoch": self.interaction_epoch,
            "workspace_files": self._list_workspace_files(),
        }

    def get_inspect_snapshot(self) -> dict[str, Any]:
        """Return a structured harness introspection snapshot with secrets redacted."""
        redacted_config = self.config.model_dump(mode="json")
        for field_name in _SECRET_CONFIG_FIELDS:
            raw_val = redacted_config.get(field_name)
            redacted_config[field_name] = "***" if raw_val else ""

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
            for s in self.skill_manager.list_skills(enabled_only=False)
        ]

        from gwa.tools.web import get_search_status

        return {
            "version": __version__,
            "agent_home": str(self.agent_home),
            "config": redacted_config,
            "mcp": {
                "servers": [s.to_dict() for s in self.mcp_manager.list_statuses()],
                "tools": [n for n in self.registry.names() if n.startswith("mcp__")],
            },
            "skills": skills_payload,
            "permissions": self.permission_engine.to_dict(),
            "pending_approvals": [
                asdict(a) for a in self.store.list_approvals(status="pending")
            ],
            "ui": self.asset_manager.get_ui_config().to_dict(),
            "pets": [p.to_dict() for p in self.asset_manager.list_pets()],
            "themes": [t.to_dict() for t in self.asset_manager.list_themes()],
            "voice": {
                "stt_provider": self.config.voice_stt_provider,
                "stt_model": self.config.voice_stt_model,
                "tts_provider": self.config.voice_tts_provider,
                "tts_model": self.config.voice_tts_model,
                "tts_voice": self.config.voice_tts_voice,
                "auto_speak_proactive": self.config.voice_auto_speak_proactive,
            },
            "search": get_search_status(self.config),
            "workspace": {
                "path": str(self.workspace_dir),
                "files": self._list_workspace_files(),
            },
        }
