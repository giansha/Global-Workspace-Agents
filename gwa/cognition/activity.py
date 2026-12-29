"""Publish and persist the user-facing record of an autonomous round."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from gwa.storage.db import StateStore

logger = logging.getLogger(__name__)
_SUMMARY_BLOCK = re.compile(r"<activity>\s*(.{1,4096}?)\s*</activity>", re.DOTALL)
_MAX_TOOLS = 32


def _brief(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    normalized = " ".join(value.split())
    return normalized if len(normalized) <= limit else normalized[: limit - 1] + "…"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ActivityTool:
    id: int
    name: str
    started_at: str
    status: str = "running"
    summary: str = ""


@dataclass
class ActivityRound:
    id: str
    started_at: str
    status: str = "running"
    phase: str = "choosing"
    direction: str = ""
    reason: str = ""
    outcome: str = ""
    ended_at: str | None = None
    revision: int = 0
    tools: list[ActivityTool] = field(default_factory=list)


class ActivityJournal:
    def __init__(self, store: StateStore, emit: Callable[[str, dict[str, Any]], None]) -> None:
        self.store = store
        self.emit = emit
        self.active: ActivityRound | None = None

    @asynccontextmanager
    async def scope(self) -> AsyncIterator[None]:
        """Close any recorded round if the engine stops or raises."""
        try:
            yield
        except asyncio.CancelledError:
            self.finish("interrupted", "cancelled")
            raise
        except Exception:
            self.finish("failed", "engine_error")
            raise

    def start(self, now: datetime) -> None:
        self.active = ActivityRound(id=uuid.uuid4().hex, started_at=now.isoformat())
        self._publish()

    def set_phase(self, phase: str) -> None:
        if self.active is not None and self.active.phase != phase:
            self.active.phase = phase
            self._publish()

    def record_direction(self, public_output: str) -> None:
        """Read only a summary explicitly marked for display, never the reasoning stream."""
        if self.active is None:
            return
        block = _SUMMARY_BLOCK.search(public_output)
        if block is None:
            return
        try:
            fields = json.loads(block.group(1))
        except json.JSONDecodeError:
            return
        if not isinstance(fields, dict):
            return
        direction = _brief(fields.get("direction"), 100)
        reason = _brief(fields.get("reason"), 260)
        if direction and (direction, reason) != (self.active.direction, self.active.reason):
            self.active.direction = direction
            self.active.reason = reason
            self._publish()

    def tool_started(self, name: str) -> None:
        if self.active is None:
            return
        tools = self.active.tools
        next_id = tools[-1].id + 1 if tools else 1
        tools.append(ActivityTool(id=next_id, name=_brief(name, 120), started_at=_now()))
        del tools[:-_MAX_TOOLS]
        self.active.phase = "tool"
        self._publish()

    def tool_finished(self, *, success: bool, summary: str) -> None:
        if self.active is None or not self.active.tools:
            return
        tool = self.active.tools[-1]
        tool.status = "completed" if success else "failed"
        tool.summary = _brief(summary, 320)
        self.active.phase = "planning"
        self._publish()

    def finish(self, status: str, outcome: str = "") -> None:
        if self.active is None:
            return
        self.active.status = status
        self.active.phase = "finished"
        self.active.outcome = outcome
        self.active.ended_at = _now()
        for tool in self.active.tools:
            if tool.status == "running":
                tool.status = "interrupted"
        self._publish()
        self.active = None

    def recent(self, limit: int) -> list[dict[str, Any]]:
        rounds = self.store.recent_activity_rounds(limit + 1)
        active_id = self.active.id if self.active else None
        recent = []
        for report in rounds:
            if report["id"] == active_id:
                continue
            if report["status"] == "running":
                # A previous daemon may have been killed before it could write an ending.
                report.update(status="interrupted", phase="finished", outcome="daemon_stopped")
                for tool in report["tools"]:
                    if tool["status"] == "running":
                        tool["status"] = "interrupted"
            recent.append(report)
        ongoing = [asdict(self.active)] if self.active else []
        return ongoing + recent[:limit]

    def _publish(self) -> None:
        if self.active is None:
            return
        self.active.revision += 1
        report = asdict(self.active)
        try:
            self.store.save_activity_round(report)
        except sqlite3.Error:
            logger.exception("Could not save activity round %s", self.active.id)
        self.emit("activity_updated", report)
