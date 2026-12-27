"""FastAPI daemon control plane and SSE event streaming endpoints."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from gwa import __version__
from gwa.cognition.engine import CognitiveEngine, EngineEvent
from gwa.config import GWAConfig, load_config
from gwa.runtime.scheduler import AdaptiveScheduler


class ChatRequest(BaseModel):
    """Request payload for POST /api/chat."""

    message: str


class AckRequest(BaseModel):
    """Request payload for POST /api/dialogue/ack."""

    ids: list[int] = Field(default_factory=list)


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
) -> FastAPI:
    """Build the FastAPI daemon control plane bound to a CognitiveEngine and AdaptiveScheduler."""
    resolved_config = config if config is not None else (engine.config if engine is not None else load_config())
    resolved_engine = engine if engine is not None else CognitiveEngine(resolved_config)
    scheduler = AdaptiveScheduler(resolved_engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()

    app = FastAPI(
        title="Global Workspace Agents v2 Daemon",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.config = resolved_config
    app.state.engine = resolved_engine
    app.state.scheduler = scheduler

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/state")
    async def state() -> dict[str, Any]:
        snapshot = resolved_engine.get_state_snapshot()
        snapshot["paused"] = scheduler.paused
        snapshot["next_wakeup_at"] = scheduler.next_wakeup_at
        return snapshot

    @app.get("/api/dialogue")
    async def dialogue(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
        entries = resolved_engine.store.get_recent_dialogue(limit=limit)
        return {"messages": [asdict(entry) for entry in entries]}

    @app.post("/api/dialogue/ack")
    async def dialogue_ack(body: AckRequest) -> dict[str, int]:
        acked = resolved_engine.store.ack_dialogue(body.ids)
        return {"acked": acked}

    @app.post("/api/chat")
    async def chat(body: ChatRequest) -> EventSourceResponse:
        event_q = resolved_engine.subscribe()
        out_q: asyncio.Queue[dict[str, str] | None] = asyncio.Queue()

        def _is_chat_tool_event(ev: EngineEvent) -> bool:
            return ev.type in {"tool_call", "tool_result"} and ev.payload.get("channel") == "chat"

        def _drain_pending_tool_events() -> None:
            while not event_q.empty():
                try:
                    ev = event_q.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if _is_chat_tool_event(ev):
                    out_q.put_nowait(
                        {
                            "event": ev.type,
                            "data": json.dumps(ev.payload, ensure_ascii=False),
                        }
                    )

        async def _forward_tool_events() -> None:
            while True:
                ev = await event_q.get()
                if _is_chat_tool_event(ev):
                    await out_q.put(
                        {
                            "event": ev.type,
                            "data": json.dumps(ev.payload, ensure_ascii=False),
                        }
                    )

        async def _on_token(tok: str) -> None:
            if tok:
                _drain_pending_tool_events()
                await out_q.put(
                    {
                        "event": "token",
                        "data": json.dumps({"token": tok}, ensure_ascii=False),
                    }
                )

        async def _run_chat() -> None:
            forward_task = asyncio.create_task(_forward_tool_events())
            try:
                reply = await resolved_engine.handle_user_message(
                    body.message, on_token=_on_token
                )
                await asyncio.sleep(0)
                forward_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await forward_task
                _drain_pending_tool_events()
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
            chat_task = asyncio.create_task(_run_chat())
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

    return app
