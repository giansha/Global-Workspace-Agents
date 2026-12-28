"""Adaptive background scheduler driving System 2 autonomous cognitive cycles."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from gwa.cognition.engine import CognitiveEngine

logger = logging.getLogger(__name__)


class AdaptiveScheduler:
    """Schedules autonomous System 2 cycles with adaptive backoff, pause/resume, and manual trigger."""

    def __init__(
        self,
        engine: CognitiveEngine,
        is_sleeping: Callable[[], bool] | None = None,
    ) -> None:
        self.engine = engine
        self._is_sleeping = is_sleeping
        self._paused: bool = False
        self._stopping: bool = False
        self._task: asyncio.Task[None] | None = None
        self._wakeup_event: asyncio.Event = asyncio.Event()
        self._next_delay_sec: float = float(max(1, engine.config.min_idle_interval_sec))
        self.next_wakeup_at: str | None = None

    def _sleeping(self) -> bool:
        return bool(self._is_sleeping is not None and self._is_sleeping())

    def _should_suspend(self) -> bool:
        return self._paused or self._sleeping()

    @property
    def paused(self) -> bool:
        """Return whether autonomous background scheduling is currently paused."""
        return self._paused

    def notify(self) -> None:
        """Wake the scheduler loop to re-evaluate pause/sleep state immediately."""
        if self._should_suspend():
            self.next_wakeup_at = None
        self._wakeup_event.set()

    def start(self) -> None:
        """Start the background scheduler loop if not already running."""
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._wakeup_event = asyncio.Event()
        self._next_delay_sec = float(max(1, self.engine.config.min_idle_interval_sec))
        self._task = asyncio.create_task(self._run_loop(), name="gwa-adaptive-scheduler")

    async def stop(self) -> None:
        """Stop the background scheduler loop cleanly."""
        self._stopping = True
        self.next_wakeup_at = None
        self._wakeup_event.set()
        if self._task is not None:
            task = self._task
            self._task = None
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def pause(self) -> None:
        """Pause scheduled autonomous ticks (manual trigger_now remains allowed)."""
        self._paused = True
        self.next_wakeup_at = None
        self._wakeup_event.set()

    def resume(self) -> None:
        """Resume scheduled autonomous ticks."""
        self._paused = False
        self._wakeup_event.set()

    async def trigger_now(self) -> dict[str, Any]:
        """Run one forced System 2 autonomous cycle immediately."""
        result = await self.engine.run_autonomous_cycle(force=True)
        self._next_delay_sec = self._clamp_interval(result.get("next_interval_sec"))
        if not self._should_suspend() and self._task is not None and not self._task.done():
            self._wakeup_event.set()
        return result

    def _clamp_interval(self, raw: Any) -> float:
        min_sec = float(max(1, self.engine.config.min_idle_interval_sec))
        max_sec = float(max(min_sec, self.engine.config.max_idle_interval_sec))
        if raw is None:
            return min_sec
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return min_sec
        return max(1.0, min(max_sec, value))

    async def _run_loop(self) -> None:
        try:
            while not self._stopping:
                if self._should_suspend():
                    self.next_wakeup_at = None
                    self._wakeup_event.clear()
                    if self._should_suspend() and not self._stopping:
                        await self._wakeup_event.wait()
                    continue

                delay = self._next_delay_sec
                self.next_wakeup_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=delay)
                ).isoformat()
                self._wakeup_event.clear()
                if self._should_suspend() or self._stopping:
                    self.next_wakeup_at = None
                    continue

                try:
                    await asyncio.wait_for(self._wakeup_event.wait(), timeout=delay)
                    # Woken early by pause/resume/sleep/wake/stop/trigger_now; re-evaluate state.
                    continue
                except asyncio.TimeoutError:
                    pass

                if self._stopping or self._should_suspend():
                    self.next_wakeup_at = None
                    continue

                self.next_wakeup_at = None
                try:
                    result = await self.engine.run_autonomous_cycle(force=False)
                    self._next_delay_sec = self._clamp_interval(result.get("next_interval_sec"))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Autonomous cycle failed; backing off")
                    self._next_delay_sec = self._clamp_interval(self._next_delay_sec * 2.0)
        finally:
            self.next_wakeup_at = None
