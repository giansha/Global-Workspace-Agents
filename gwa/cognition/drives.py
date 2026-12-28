"""Deterministic homeostatic drives, Proactive Gate, and adaptive wakeup pacing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from gwa.config import GWAConfig
from gwa.storage.db import StateStore
from gwa.storage.models import DriveState


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _in_quiet_hours(quiet_hours: str, now: datetime) -> bool:
    """Return True if ``now`` falls inside an optional ``HH:MM-HH:MM`` window."""
    raw = quiet_hours.strip()
    if not raw or "-" not in raw:
        return False
    parts = raw.split("-", 1)
    try:
        start_h, start_m = (int(x) for x in parts[0].strip().split(":", 1))
        end_h, end_m = (int(x) for x in parts[1].strip().split(":", 1))
    except ValueError:
        return False
    if not (0 <= start_h <= 23 and 0 <= start_m <= 59 and 0 <= end_h <= 23 and 0 <= end_m <= 59):
        return False

    start_min = start_h * 60 + start_m
    end_min = end_h * 60 + end_m
    if start_min == end_min:
        return False

    current_min = now.hour * 60 + now.minute
    if start_min < end_min:
        return start_min <= current_min < end_min
    # Overnight window wrapping past midnight (e.g., 23:00-07:30)
    return current_min >= start_min or current_min < end_min


@dataclass(frozen=True)
class ProactiveGateStatus:
    """Result of the architectural hard gate controlling ``message_user`` exposure."""

    allowed: bool
    reason: str


class DriveEngine:
    """Zero-LLM deterministic homeostatic drive controller for System 2 pacing."""

    def __init__(self, config: GWAConfig) -> None:
        self.config = config

    def _compute_consolidation_pressure(self, store: StateStore) -> float:
        uncons = store.get_unconsolidated_events()
        count = len(uncons["inner"]) + len(uncons["actions"])
        threshold = max(1, self.config.consolidation_event_threshold)
        return _clamp01(count / threshold)

    def update_before_cycle(
        self,
        store: StateStore,
        now: datetime | None = None,
    ) -> DriveState:
        """Apply thread decay and recompute drives prior to a System 2 cycle."""
        current = _utc_now(now)
        store.decay_threads(now=current)

        drives = store.get_drives()
        active_threads = store.list_threads("active")

        if active_threads:
            max_salience = max(t.salience for t in active_threads)
            has_unfinished = any(t.steps_taken < t.max_steps for t in active_threads)
            step_factor = 0.15 if has_unfinished else -0.10
            last_obs = _parse_iso(drives.last_observation_at)
            if last_obs is None:
                time_boost = 0.10
            else:
                elapsed_hours = max(0.0, (current - last_obs).total_seconds() / 3600.0)
                time_boost = min(0.20, elapsed_hours * 0.10)
            drives.curiosity = _clamp01(0.75 * max_salience + step_factor + time_boost)
        else:
            drives.curiosity = 0.15

        # Gentle upward drift in social_urge with silence, capped below proactive_threshold
        # so silence alone never causes ungrounded proactive outreach.
        last_update = _parse_iso(drives.updated_at)
        if last_update is not None and current > last_update and drives.social_urge < 0.45:
            dt_hours = (current - last_update).total_seconds() / 3600.0
            drift = min(0.15, dt_hours * 0.02)
            drives.social_urge = _clamp01(min(0.45, drives.social_urge + drift))

        drives.consolidation_pressure = self._compute_consolidation_pressure(store)
        store.save_drives(drives)
        return drives

    def recalibrate_after_cycle(
        self,
        store: StateStore,
        *,
        max_novelty: float,
        spoke_to_user: bool,
        took_action: bool,
        now: datetime | None = None,
    ) -> DriveState:
        """Update drives after a System 2 cycle finishes based on real outcomes."""
        current = _utc_now(now)
        novelty = _clamp01(max_novelty)
        drives = store.get_drives()

        if not took_action or novelty < 0.25:
            drives.boredom = _clamp01(drives.boredom + 0.18)
            drives.consecutive_low_novelty_cycles += 1
        else:
            drives.boredom = _clamp01(drives.boredom - 0.45 * novelty)
            drives.consecutive_low_novelty_cycles = 0
            drives.last_observation_at = current.isoformat()

        if spoke_to_user:
            drives.social_urge = 0.05
            drives.unanswered_proactive += 1
            drives.last_proactive_at = current.isoformat()
        elif novelty >= 0.5:
            drives.social_urge = _clamp01(drives.social_urge + 0.35 * novelty)

        drives.consolidation_pressure = self._compute_consolidation_pressure(store)
        store.save_drives(drives)
        return drives

    def on_user_message(
        self,
        store: StateStore,
        now: datetime | None = None,
    ) -> DriveState:
        """Reset proactive pacing state immediately when a real user sends a message."""
        current = _utc_now(now)
        drives = store.get_drives()
        drives.unanswered_proactive = 0
        drives.last_user_interaction_at = current.isoformat()
        drives.social_urge = 0.1
        store.save_drives(drives)
        return drives

    def check_proactive_gate(
        self,
        drives: DriveState,
        has_grounded_discovery: bool,
        now: datetime | None = None,
        *,
        sleeping: bool = False,
    ) -> ProactiveGateStatus:
        """Evaluate all code-level guardrails required to expose ``message_user``."""
        if sleeping:
            return ProactiveGateStatus(False, "sleeping")

        raw_now = now if now is not None else datetime.now().astimezone()
        if raw_now.tzinfo is None:
            raw_now = raw_now.replace(tzinfo=timezone.utc)

        if _in_quiet_hours(self.config.quiet_hours, raw_now):
            return ProactiveGateStatus(False, "quiet_hours")

        if drives.unanswered_proactive >= self.config.max_unanswered_proactive:
            return ProactiveGateStatus(
                False,
                f"unanswered_cap ({drives.unanswered_proactive}/{self.config.max_unanswered_proactive})",
            )

        current_utc = raw_now.astimezone(timezone.utc)
        last_proactive = _parse_iso(drives.last_proactive_at)
        if last_proactive is not None:
            elapsed = (current_utc - last_proactive).total_seconds()
            if elapsed < self.config.social_cooldown_sec:
                return ProactiveGateStatus(
                    False,
                    f"cooldown ({int(max(0.0, elapsed))}s/{self.config.social_cooldown_sec}s)",
                )

        if drives.social_urge < self.config.proactive_threshold:
            return ProactiveGateStatus(
                False,
                f"below_threshold ({drives.social_urge:.2f}<{self.config.proactive_threshold:.2f})",
            )

        if not has_grounded_discovery:
            return ProactiveGateStatus(False, "no_grounded_discovery")

        return ProactiveGateStatus(True, "open")

    def compute_next_interval_sec(
        self,
        drives: DriveState,
        took_action: bool,
    ) -> float:
        """Compute adaptive wakeup delay between ``min_idle_interval_sec`` and ``max_idle_interval_sec``."""
        lo = float(self.config.min_idle_interval_sec)
        hi = float(max(self.config.min_idle_interval_sec, self.config.max_idle_interval_sec))

        if drives.curiosity >= 0.6 and took_action:
            return lo

        curiosity_backoff = _clamp01((0.7 - drives.curiosity) / 0.7)
        streak_backoff = _clamp01(drives.consecutive_low_novelty_cycles / 4.0)
        ratio = max(curiosity_backoff, streak_backoff)
        if not took_action:
            ratio = max(ratio, 0.5)
        return round(lo + (hi - lo) * _clamp01(ratio), 2)
