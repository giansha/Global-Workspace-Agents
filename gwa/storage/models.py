"""Dataclasses and type aliases for persisted Global Workspace Agents v2 entities."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Provenance = Literal["user_stated", "external_observed", "self_inferred"]
DialogueRole = Literal["user", "assistant"]
DialogueOrigin = Literal["user_input", "reactive_reply", "proactive_outreach"]
InnerKind = Literal["impulse_summary", "decision", "reflection", "consolidation"]
ActionChannel = Literal["chat", "autonomous"]
ThreadOrigin = Literal["seed", "user", "exploration"]
ThreadStatus = Literal["active", "parked", "resolved"]
ApprovalStatus = Literal["pending", "approved", "denied", "expired"]
RememberScope = Literal["once", "session", "rule"]

VALID_PROVENANCES: frozenset[str] = frozenset(
    {"user_stated", "external_observed", "self_inferred"}
)
VALID_DIALOGUE_ROLES: frozenset[str] = frozenset({"user", "assistant"})
VALID_DIALOGUE_ORIGINS: frozenset[str] = frozenset(
    {"user_input", "reactive_reply", "proactive_outreach"}
)
VALID_INNER_KINDS: frozenset[str] = frozenset(
    {"impulse_summary", "decision", "reflection", "consolidation"}
)
VALID_ACTION_CHANNELS: frozenset[str] = frozenset({"chat", "autonomous"})
VALID_THREAD_ORIGINS: frozenset[str] = frozenset({"seed", "user", "exploration"})
VALID_THREAD_STATUSES: frozenset[str] = frozenset({"active", "parked", "resolved"})
VALID_APPROVAL_STATUSES: frozenset[str] = frozenset(
    {"pending", "approved", "denied", "expired"}
)
VALID_REMEMBER_SCOPES: frozenset[str] = frozenset({"once", "session", "rule"})


@dataclass
class DialogueEntry:
    """External conversation event visible to both user and agent."""

    id: int
    seq_id: int
    role: str
    origin: str
    content: str
    delivered: bool
    thread_id: str | None
    created_at: str
    attachments: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PermissionApproval:
    """Persisted tool permission approval request for chat or autonomous calls."""

    id: str
    channel: str
    tool_name: str
    args_json: str
    reason: str
    status: str
    remember_scope: str | None
    created_at: str
    resolved_at: str | None
    resolved_by: str | None


@dataclass
class InnerEntry:
    """Private agent thought event never sent directly to the user."""

    id: int
    seq_id: int
    kind: str
    thread_id: str | None
    content: str
    consolidated: bool
    created_at: str


@dataclass
class ActionEntry:
    """Objective tool execution observation from sandbox or web."""

    id: int
    seq_id: int
    channel: str
    thread_id: str | None
    tool_name: str
    args_json: str
    result_summary: str
    result_raw: str
    success: bool
    novelty_score: float
    duration_ms: int
    consolidated: bool
    created_at: str


@dataclass
class OpenThread:
    """Tracked exploration or conversation thread with bounded steps and decay."""

    id: str
    title: str
    question: str
    origin: str
    status: str
    salience: float
    steps_taken: int
    max_steps: int
    last_touched_at: str
    created_at: str


@dataclass
class Belief:
    """Agent belief with explicit provenance and source event lineage."""

    id: int
    topic: str
    statement: str
    provenance: Provenance
    confidence: float
    source_seq_ids: list[int] = field(default_factory=list)
    updated_at: str = ""
    created_at: str = ""


@dataclass
class UserFact:
    """Fact about the user protected by provenance overwrite rules."""

    id: int
    key: str
    value: str
    provenance: Provenance
    confidence: float
    source_seq_ids: list[int] = field(default_factory=list)
    updated_at: str = ""
    created_at: str = ""


@dataclass
class Episode:
    """Consolidated episodic memory entry retrieved by vector or FTS5/LIKE search."""

    id: int
    summary: str
    provenance: Provenance
    confidence: float
    source_seq_ids: list[int] = field(default_factory=list)
    created_at: str = ""
    score: float | None = None


@dataclass
class DriveState:
    """Deterministic homeostatic drive values and proactive pacing metadata."""

    curiosity: float = 0.5
    boredom: float = 0.1
    social_urge: float = 0.2
    consolidation_pressure: float = 0.0
    unanswered_proactive: int = 0
    last_user_interaction_at: str | None = None
    last_proactive_at: str | None = None
    last_observation_at: str | None = None
    consecutive_low_novelty_cycles: int = 0
    updated_at: str = ""
