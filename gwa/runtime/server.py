"""FastAPI daemon control plane and SSE event streaming endpoints."""

from __future__ import annotations

import asyncio
import contextlib
import json
import mimetypes
import os
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from gwa import __version__
from gwa.assets.presets import PresetFetchError, install_pet_preset
from gwa.cognition.engine import CognitiveEngine, EngineEvent
from gwa.config import GWAConfig, load_config
from gwa.mcp.manager import MCPServerConfig
from gwa.media.store import ALLOWED_MIME_TYPES, MAX_AUDIO_BYTES, MediaValidationError
from gwa.media.voice import VoiceUnavailableError
from gwa.permissions.policy import PermissionRule
from gwa.runtime.lock import (
    acquire_runtime_lock,
    release_runtime_lock,
    remove_daemon_port,
    write_daemon_port,
)
from gwa.runtime.scheduler import AdaptiveScheduler

_EXTRA_MIME_TYPES: dict[str, str] = {
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".webm": "video/webm",
    ".gif": "image/gif",
    ".png": "image/png",
}


class ChatRequest(BaseModel):
    """Request payload for POST /api/chat."""

    message: str
    attachment_ids: list[str] = Field(default_factory=list)
    speak: bool = False


class AckRequest(BaseModel):
    """Request payload for POST /api/dialogue/ack."""

    ids: list[int] = Field(default_factory=list)


class SpeakRequest(BaseModel):
    """Request payload for POST /api/voice/speak."""

    text: str
    voice: str | None = None
    output_format: str = "mp3"


class PermissionDefaultsRequest(BaseModel):
    """Request payload for PUT /api/permissions/defaults."""

    chat: str | None = None
    autonomous: str | None = None


class PermissionRuleRequest(BaseModel):
    """Request payload for POST /api/permissions/rules."""

    id: str
    channel: str = "*"
    tool: str | list[str]
    effect: str
    reason: str = ""
    path_prefix: str | None = None
    domain_allowlist: list[str] | None = None
    domain_denylist: list[str] | None = None
    command_prefix: list[str] | None = None
    command_regex: str | None = None


class ApprovalResolveRequest(BaseModel):
    """Request payload for POST /api/approvals/{approval_id}/resolve."""

    decision: Literal["approve", "deny"]
    remember: Literal["once", "session", "rule"] = "once"
    resolved_by: str = "api"


class MCPServerUpsertRequest(BaseModel):
    """Request payload for POST /api/mcp/servers."""

    name: str
    config: dict[str, Any] | None = None
    transport: str = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    startup_timeout_sec: float = 15.0
    call_timeout_sec: float = 30.0


class UIConfigUpdateRequest(BaseModel):
    """Request payload for PUT /api/ui/config."""

    active_pet: str | None = None
    active_theme: str | None = None
    muted: bool | None = None
    sleeping: bool | None = None


class PetPresetInstallRequest(BaseModel):
    """Request payload for POST /api/pets/install-preset."""

    preset: str
    activate: bool = True


def _resolve_upload_mime(upload: UploadFile) -> str:
    content_type = (upload.content_type or "").split(";", 1)[0].strip().lower()
    if content_type and content_type != "application/octet-stream":
        return content_type
    guessed, _ = mimetypes.guess_type(upload.filename or "")
    return (guessed or content_type or "application/octet-stream").lower()


def _validate_audio_upload(data: bytes, mime_type: str) -> tuple[str, str]:
    normalized = mime_type.split(";", 1)[0].strip().lower()
    spec = ALLOWED_MIME_TYPES.get(normalized)
    if spec is None or spec[0] != "audio":
        allowed = sorted(k for k, v in ALLOWED_MIME_TYPES.items() if v[0] == "audio")
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported audio type: {mime_type!r}. Allowed: {', '.join(allowed)}",
        )
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Audio payload ({len(data)} bytes) exceeds max ({MAX_AUDIO_BYTES} bytes).",
        )
    return normalized, spec[1]


def _parse_attachment_ids(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return []
    text = raw.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid attachment_ids JSON: {exc}") from exc
        if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
            raise HTTPException(status_code=400, detail="attachment_ids must be a list of strings")
        return [x.strip() for x in parsed if x.strip()]
    return [part.strip() for part in text.split(",") if part.strip()]


def _serialize_skill(info: Any) -> dict[str, Any]:
    return {
        "name": info.name,
        "description": info.description,
        "enabled": info.enabled,
        "path": str(info.path),
        "resources": list(info.resources),
        "tags": list(info.tags),
        "version": info.version,
    }


def _list_workspace_files_safe(workspace_dir: Path, max_entries: int = 200) -> list[str]:
    """Walk workspace_dir safely without following symlinks outside the sandbox root."""
    if not workspace_dir.exists():
        return []
    ws_root = workspace_dir.resolve()
    files: list[str] = []
    for root_str, dirnames, filenames in os.walk(ws_root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_dir = Path(root_str)
        safe_dirs: list[str] = []
        for d in dirnames:
            dp = cur_dir / d
            if dp.is_symlink() and not dp.resolve().is_relative_to(ws_root):
                continue
            safe_dirs.append(d)
        dirnames[:] = safe_dirs

        for name in filenames:
            fp = cur_dir / name
            if fp.is_symlink() and not fp.resolve().is_relative_to(ws_root):
                continue
            files.append(str(fp.relative_to(ws_root)))
            if len(files) >= max_entries:
                return files
    return files


def create_app(
    config: GWAConfig | None = None,
    engine: CognitiveEngine | None = None,
    *,
    bind_host: str | None = None,
    bind_port: int | None = None,
) -> FastAPI:
    """Build the FastAPI daemon control plane bound to a CognitiveEngine and AdaptiveScheduler."""
    resolved_config = config if config is not None else (engine.config if engine is not None else load_config())
    resolved_engine = engine if engine is not None else CognitiveEngine(resolved_config)
    effective_host = bind_host if bind_host is not None else resolved_config.daemon_host
    effective_port = bind_port if bind_port is not None else resolved_config.daemon_port
    scheduler = AdaptiveScheduler(
        resolved_engine,
        is_sleeping=lambda: resolved_engine.is_sleeping,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        acquire_runtime_lock(
            resolved_config.agent_home,
            "daemon",
            host=effective_host,
            port=effective_port,
        )
        try:
            write_daemon_port(resolved_config.agent_home, effective_host, effective_port)
            await resolved_engine.startup()
            scheduler.start()
            try:
                yield
            finally:
                await scheduler.stop()
                await resolved_engine.shutdown()
        finally:
            remove_daemon_port(resolved_config.agent_home)
            release_runtime_lock(resolved_config.agent_home)

    app = FastAPI(
        title="Global Workspace Agents v2 Daemon",
        version=__version__,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["gwa-desktop://app"],
        allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "Last-Event-ID"],
        allow_credentials=False,
    )
    app.state.config = resolved_config
    app.state.engine = resolved_engine
    app.state.scheduler = scheduler

    def _make_chat_sse_stream(
        *,
        message: str | None,
        attachment_ids: list[str],
        speak: bool,
        audio_bytes: bytes | None = None,
        audio_mime: str | None = None,
        audio_ext: str | None = None,
        language: str | None = None,
    ) -> EventSourceResponse:
        event_q = resolved_engine.subscribe()
        out_q: asyncio.Queue[dict[str, str] | None] = asyncio.Queue()

        def _is_chat_stream_event(ev: EngineEvent) -> bool:
            return (
                ev.type in {"tool_call", "tool_result", "permission_requested"}
                and ev.payload.get("channel") == "chat"
            )

        def _drain_pending_events() -> None:
            while not event_q.empty():
                try:
                    ev = event_q.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if _is_chat_stream_event(ev):
                    out_q.put_nowait(
                        {
                            "event": ev.type,
                            "data": json.dumps(ev.payload, ensure_ascii=False),
                        }
                    )

        async def _forward_events() -> None:
            while True:
                ev = await event_q.get()
                if _is_chat_stream_event(ev):
                    await out_q.put(
                        {
                            "event": ev.type,
                            "data": json.dumps(ev.payload, ensure_ascii=False),
                        }
                    )

        async def _on_token(tok: str) -> None:
            if tok:
                _drain_pending_events()
                await out_q.put(
                    {
                        "event": "token",
                        "data": json.dumps({"token": tok}, ensure_ascii=False),
                    }
                )

        async def _on_audio_ready(payload: dict[str, Any]) -> None:
            _drain_pending_events()
            await out_q.put(
                {
                    "event": "audio_ready",
                    "data": json.dumps(payload, ensure_ascii=False),
                }
            )

        async def _on_voice_error(payload: dict[str, Any]) -> None:
            _drain_pending_events()
            await out_q.put(
                {
                    "event": "voice_error",
                    "data": json.dumps(payload, ensure_ascii=False),
                }
            )

        async def _run_turn() -> None:
            forward_task = asyncio.create_task(_forward_events())
            try:
                user_text = message or ""
                all_attachments = list(attachment_ids)
                if audio_bytes is not None and audio_mime is not None and audio_ext is not None:
                    with tempfile.NamedTemporaryFile(suffix=audio_ext, delete=False) as tmp:
                        tmp.write(audio_bytes)
                        tmp_path = Path(tmp.name)
                    try:
                        tr = await resolved_engine.stt_provider.transcribe(
                            tmp_path, audio_mime, language=language
                        )
                    finally:
                        with contextlib.suppress(OSError):
                            tmp_path.unlink()
                    audio_meta = resolved_engine.media_store.save_bytes(
                        audio_bytes, audio_mime, transcript=tr.text
                    )
                    all_attachments.append(audio_meta["id"])
                    user_text = tr.text
                    await out_q.put(
                        {
                            "event": "transcript",
                            "data": json.dumps(
                                {
                                    "text": tr.text,
                                    "attachment_id": audio_meta["id"],
                                    "language": tr.language,
                                    "duration_ms": tr.duration_ms,
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )

                was_sleeping = resolved_engine.is_sleeping
                reply = await resolved_engine.handle_user_message(
                    user_text,
                    on_token=_on_token,
                    attachment_ids=all_attachments,
                    speak=speak,
                    on_audio_ready=_on_audio_ready,
                    on_voice_error=_on_voice_error,
                )
                if was_sleeping and not resolved_engine.is_sleeping:
                    scheduler.notify()
                await asyncio.sleep(0)
                forward_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await forward_task
                _drain_pending_events()
                await out_q.put(
                    {
                        "event": "done",
                        "data": json.dumps(asdict(reply), ensure_ascii=False),
                    }
                )
            except Exception as exc:
                forward_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await forward_task
                await out_q.put(
                    {
                        "event": "error",
                        "data": json.dumps({"error": str(exc)}, ensure_ascii=False),
                    }
                )
            finally:
                resolved_engine.unsubscribe(event_q)
                await out_q.put(None)

        async def event_generator() -> AsyncIterator[dict[str, str]]:
            chat_task = asyncio.create_task(_run_turn())
            try:
                while True:
                    item = await out_q.get()
                    if item is None:
                        break
                    yield item
            finally:
                if not chat_task.done():
                    chat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await chat_task
                resolved_engine.unsubscribe(event_q)

        return EventSourceResponse(event_generator())

    # ------------------------------------------------------------------
    # Core v2.0.0 endpoints (100% backwards compatible)
    # ------------------------------------------------------------------

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/state")
    async def state() -> dict[str, Any]:
        snapshot = resolved_engine.get_state_snapshot()
        ui_cfg = resolved_engine.asset_manager.get_ui_config()
        snapshot["paused"] = scheduler.paused
        snapshot["sleeping"] = ui_cfg.sleeping
        snapshot["muted"] = ui_cfg.muted
        snapshot["pet_state"] = resolved_engine.pet_state
        snapshot["next_wakeup_at"] = scheduler.next_wakeup_at
        return snapshot

    @app.get("/api/dialogue")
    async def dialogue(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
        entries = resolved_engine.store.get_recent_dialogue(limit=limit)
        return {"messages": [asdict(entry) for entry in entries]}

    @app.get("/api/activity")
    async def activity(limit: int = Query(default=10, ge=1, le=50)) -> dict[str, Any]:
        return {
            "rounds": resolved_engine.activity.recent(limit),
            "paused": scheduler.paused,
            "sleeping": resolved_engine.is_sleeping,
            "next_wakeup_at": scheduler.next_wakeup_at,
        }

    @app.post("/api/dialogue/ack")
    async def dialogue_ack(body: AckRequest) -> dict[str, int]:
        acked = resolved_engine.store.ack_dialogue(body.ids)
        resolved_engine._sync_resting_pet_state("dialogue_acked")
        return {"acked": acked}

    @app.post("/api/chat")
    async def chat(body: ChatRequest) -> EventSourceResponse:
        return _make_chat_sse_stream(
            message=body.message,
            attachment_ids=body.attachment_ids,
            speak=body.speak,
        )

    @app.get("/api/events")
    async def events(request: Request) -> EventSourceResponse:
        q = resolved_engine.subscribe()

        async def event_generator() -> AsyncIterator[dict[str, str]]:
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    yield {
                        "event": ev.type,
                        "data": json.dumps(ev.payload, ensure_ascii=False),
                    }
            except asyncio.CancelledError:
                raise
            finally:
                resolved_engine.unsubscribe(q)

        return EventSourceResponse(event_generator())

    @app.post("/api/control/tick")
    async def control_tick() -> dict[str, Any]:
        return await scheduler.trigger_now()

    @app.post("/api/control/pause")
    async def control_pause() -> dict[str, bool]:
        scheduler.pause()
        return {"paused": scheduler.paused}

    @app.post("/api/control/resume")
    async def control_resume() -> dict[str, bool]:
        scheduler.resume()
        return {"paused": scheduler.paused}

    @app.get("/api/workspace/files")
    async def workspace_files() -> dict[str, list[str]]:
        return {"files": _list_workspace_files_safe(resolved_engine.workspace_dir)}

    # ------------------------------------------------------------------
    # Companion sleep / mute controls
    # ------------------------------------------------------------------

    @app.post("/api/control/sleep")
    async def control_sleep() -> dict[str, Any]:
        ui = resolved_engine.set_sleeping(True)
        scheduler.notify()
        return ui.to_dict()

    @app.post("/api/control/wake")
    async def control_wake() -> dict[str, Any]:
        ui = resolved_engine.set_sleeping(False)
        scheduler.notify()
        return ui.to_dict()

    @app.post("/api/control/mute")
    async def control_mute() -> dict[str, Any]:
        ui = resolved_engine.set_muted(True)
        return ui.to_dict()

    @app.post("/api/control/unmute")
    async def control_unmute() -> dict[str, Any]:
        ui = resolved_engine.set_muted(False)
        return ui.to_dict()

    # ------------------------------------------------------------------
    # Multimodal media & voice endpoints
    # ------------------------------------------------------------------

    @app.post("/api/media/upload")
    async def media_upload(file: UploadFile = File(...)) -> dict[str, Any]:
        data = await file.read()
        mime_type = _resolve_upload_mime(file)
        try:
            meta = resolved_engine.media_store.save_bytes(data, mime_type)
        except MediaValidationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        meta["url"] = f"/api/media/{meta['id']}"
        return meta

    @app.get("/api/media/{media_id}")
    async def media_get(media_id: str) -> FileResponse:
        resolved = resolved_engine.media_store.resolve_path(media_id)
        if resolved is None:
            raise HTTPException(status_code=404, detail=f"Media not found: {media_id}")
        file_path, mime_type = resolved
        return FileResponse(path=file_path, media_type=mime_type)

    @app.post("/api/voice/transcribe")
    async def voice_transcribe(
        file: UploadFile = File(...),
        language: str | None = Form(default=None),
    ) -> dict[str, Any]:
        data = await file.read()
        mime_type, ext = _validate_audio_upload(data, _resolve_upload_mime(file))
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(data)
            tmp_path = Path(tmp.name)
        try:
            tr = await resolved_engine.stt_provider.transcribe(
                tmp_path, mime_type, language=language
            )
        except VoiceUnavailableError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        finally:
            with contextlib.suppress(OSError):
                tmp_path.unlink()

        try:
            meta = resolved_engine.media_store.save_bytes(data, mime_type, transcript=tr.text)
        except MediaValidationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        return {
            "text": tr.text,
            "attachment_id": meta["id"],
            "language": tr.language,
            "duration_ms": tr.duration_ms,
        }

    @app.post("/api/voice/speak")
    async def voice_speak(body: SpeakRequest) -> Response:
        try:
            audio = await resolved_engine.tts_provider.synthesize(
                body.text,
                voice=body.voice,
                output_format=body.output_format,
            )
        except VoiceUnavailableError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        return Response(content=audio.data, media_type=audio.mime_type)

    @app.post("/api/voice/chat")
    async def voice_chat(
        file: UploadFile = File(...),
        attachment_ids: str | None = Form(default=None),
        speak: bool = Form(default=True),
        language: str | None = Form(default=None),
    ) -> EventSourceResponse:
        from gwa.media.voice import DisabledVoiceProvider

        if isinstance(resolved_engine.stt_provider, DisabledVoiceProvider):
            raise HTTPException(
                status_code=501,
                detail=(
                    "STT provider is disabled. Configure [voice] stt_provider = 'openai_compat' "
                    "or 'dashscope' in config.toml (or GWA_VOICE_STT_PROVIDER) and check `gwa voice status --json`."
                ),
            )
        data = await file.read()
        mime_type, ext = _validate_audio_upload(data, _resolve_upload_mime(file))
        extra_ids = _parse_attachment_ids(attachment_ids)
        return _make_chat_sse_stream(
            message=None,
            attachment_ids=extra_ids,
            speak=speak,
            audio_bytes=data,
            audio_mime=mime_type,
            audio_ext=ext,
            language=language,
        )

    # ------------------------------------------------------------------
    # Permissions & approvals endpoints
    # ------------------------------------------------------------------

    @app.get("/api/permissions")
    async def permissions_get() -> dict[str, Any]:
        return resolved_engine.permission_engine.to_dict()

    @app.put("/api/permissions/defaults")
    async def permissions_set_defaults(body: PermissionDefaultsRequest) -> dict[str, str]:
        try:
            return resolved_engine.permission_engine.set_defaults(
                chat=body.chat,
                autonomous=body.autonomous,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/permissions/rules")
    async def permissions_add_rule(body: PermissionRuleRequest) -> dict[str, Any]:
        try:
            rule = PermissionRule(
                id=body.id,
                channel=body.channel,
                tool=body.tool,
                effect=body.effect,
                reason=body.reason,
                path_prefix=body.path_prefix,
                domain_allowlist=body.domain_allowlist,
                domain_denylist=body.domain_denylist,
                command_prefix=body.command_prefix,
                command_regex=body.command_regex,
            )
            saved = resolved_engine.permission_engine.add_rule(rule)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return saved.to_dict()

    @app.delete("/api/permissions/rules/{rule_id}")
    async def permissions_delete_rule(rule_id: str) -> dict[str, Any]:
        removed = resolved_engine.permission_engine.remove_rule(rule_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Permission rule not found: {rule_id}")
        return {"removed": True, "id": rule_id}

    @app.post("/api/permissions/reload")
    async def permissions_reload() -> dict[str, Any]:
        try:
            resolved_engine.permission_engine.reload()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return resolved_engine.permission_engine.to_dict()

    @app.get("/api/approvals")
    async def approvals_list(
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        try:
            items = resolved_engine.store.list_approvals(status=status, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"approvals": [asdict(a) for a in items]}

    @app.post("/api/approvals/{approval_id}/resolve")
    async def approvals_resolve(
        approval_id: str,
        body: ApprovalResolveRequest,
    ) -> dict[str, Any]:
        try:
            updated = resolved_engine.permission_engine.resolve_approval(
                approval_id,
                decision=body.decision,
                remember=body.remember,
                resolved_by=body.resolved_by,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Approval not found: {approval_id}")
        resolved_engine._emit(
            "permission_resolved",
            {
                "approval_id": approval_id,
                "decision": body.decision,
                "status": updated.status,
                "resolved_by": body.resolved_by,
            },
        )
        resolved_engine._sync_resting_pet_state("approval_resolved")
        return asdict(updated)

    # ------------------------------------------------------------------
    # MCP & skills endpoints
    # ------------------------------------------------------------------

    @app.get("/api/mcp/servers")
    async def mcp_list_servers() -> dict[str, Any]:
        statuses = {s.name: s.to_dict() for s in resolved_engine.mcp_manager.list_statuses()}
        configs: dict[str, Any] = {}
        try:
            raw_configs = resolved_engine.mcp_manager.load_configs()
            for name, cfg in raw_configs.items():
                configs[name] = cfg.to_dict()
                if name not in statuses:
                    statuses[name] = {
                        "name": name,
                        "transport": cfg.transport,
                        "enabled": cfg.enabled,
                        "state": "disabled" if not cfg.enabled else "disconnected",
                        "tools": [],
                        "last_error": None,
                    }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"servers": list(statuses.values()), "configs": configs}

    @app.post("/api/mcp/servers")
    async def mcp_upsert_server(body: MCPServerUpsertRequest) -> dict[str, Any]:
        try:
            if body.config is not None:
                cfg = MCPServerConfig.from_dict(body.config)
            else:
                cfg = MCPServerConfig(
                    transport=body.transport,
                    command=body.command,
                    args=body.args,
                    env=body.env,
                    cwd=body.cwd,
                    url=body.url,
                    headers=body.headers,
                    enabled=body.enabled,
                    startup_timeout_sec=body.startup_timeout_sec,
                    call_timeout_sec=body.call_timeout_sec,
                )
            saved = resolved_engine.mcp_manager.save_server(body.name, cfg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        statuses = await resolved_engine.mcp_manager.reload()
        matched = next((s.to_dict() for s in statuses if s.name == body.name), None)
        return {"name": body.name, "config": saved.to_dict(), "status": matched}

    @app.delete("/api/mcp/servers/{name}")
    async def mcp_delete_server(name: str) -> dict[str, Any]:
        removed = resolved_engine.mcp_manager.remove_server(name)
        if not removed:
            raise HTTPException(status_code=404, detail=f"MCP server not found: {name}")
        await resolved_engine.mcp_manager.reload()
        return {"removed": True, "name": name}

    @app.post("/api/mcp/reload")
    async def mcp_reload() -> dict[str, Any]:
        statuses = await resolved_engine.mcp_manager.reload()
        return {"servers": [s.to_dict() for s in statuses]}

    @app.get("/api/skills")
    async def skills_list(enabled_only: bool = Query(default=False)) -> dict[str, Any]:
        skills = resolved_engine.skill_manager.list_skills(enabled_only=enabled_only)
        return {"skills": [_serialize_skill(s) for s in skills]}

    @app.post("/api/skills/{name}/enable")
    async def skills_enable(name: str) -> dict[str, Any]:
        try:
            info = resolved_engine.skill_manager.set_enabled(name, True)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _serialize_skill(info)

    @app.post("/api/skills/{name}/disable")
    async def skills_disable(name: str) -> dict[str, Any]:
        try:
            info = resolved_engine.skill_manager.set_enabled(name, False)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _serialize_skill(info)

    # ------------------------------------------------------------------
    # Pets, themes & UI configuration endpoints
    # ------------------------------------------------------------------

    @app.get("/api/pets")
    async def pets_list() -> dict[str, Any]:
        return {"pets": [p.to_dict() for p in resolved_engine.asset_manager.list_pets()]}

    @app.post("/api/pets/install-preset")
    async def pets_install_preset(body: PetPresetInstallRequest) -> dict[str, Any]:
        try:
            pet, ui = await asyncio.to_thread(
                install_pet_preset,
                resolved_engine.asset_manager,
                body.preset,
                activate=False,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PresetFetchError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if body.activate:
            ui = resolved_engine.update_ui_config(active_pet=pet.id)
        return {"installed": True, "pet": pet.to_dict(), "ui": ui.to_dict()}

    @app.get("/api/pets/{pet_id}/assets/{asset_path:path}")
    async def pet_asset(pet_id: str, asset_path: str, request: Request) -> FileResponse:
        raw_path = request.scope.get("raw_path", b"")
        if b".." in raw_path:
            raise HTTPException(status_code=403, detail="Path traversal rejected")
        try:
            resolved = resolved_engine.asset_manager.resolve_pet_asset(pet_id, asset_path)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        suffix = resolved.suffix.lower()
        media_type = _EXTRA_MIME_TYPES.get(suffix) or mimetypes.guess_type(str(resolved))[0]
        return FileResponse(path=resolved, media_type=media_type or "application/octet-stream")

    @app.get("/api/themes")
    async def themes_list() -> dict[str, Any]:
        return {"themes": [t.to_dict() for t in resolved_engine.asset_manager.list_themes()]}

    @app.get("/api/themes/{theme_id}/css")
    async def theme_css(theme_id: str) -> Response:
        try:
            css = resolved_engine.asset_manager.get_theme_css(theme_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(content=css, media_type="text/css")

    @app.get("/api/ui/config")
    async def ui_config_get() -> dict[str, Any]:
        return resolved_engine.asset_manager.get_ui_config().to_dict()

    @app.put("/api/ui/config")
    async def ui_config_update(body: UIConfigUpdateRequest) -> dict[str, Any]:
        try:
            ui = resolved_engine.update_ui_config(
                active_pet=body.active_pet,
                active_theme=body.active_theme,
                muted=body.muted,
                sleeping=body.sleeping,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if body.sleeping is not None:
            scheduler.notify()
        return ui.to_dict()

    # ------------------------------------------------------------------
    # External-agent introspection
    # ------------------------------------------------------------------

    @app.get("/api/inspect")
    async def inspect_snapshot() -> dict[str, Any]:
        snapshot = resolved_engine.get_inspect_snapshot()
        snapshot["daemon"] = {
            "paused": scheduler.paused,
            "next_wakeup_at": scheduler.next_wakeup_at,
            "pet_state": resolved_engine.pet_state,
        }
        return snapshot

    return app
