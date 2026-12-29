"""SQLite WAL three-stream StateStore with monotonic seq_id and provenance guards."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

import numpy as np

from gwa.storage.models import (
    VALID_ACTION_CHANNELS,
    VALID_APPROVAL_STATUSES,
    VALID_DIALOGUE_ORIGINS,
    VALID_DIALOGUE_ROLES,
    VALID_INNER_KINDS,
    VALID_PROVENANCES,
    VALID_REMEMBER_SCOPES,
    VALID_THREAD_ORIGINS,
    VALID_THREAD_STATUSES,
    ActionEntry,
    Belief,
    DialogueEntry,
    DriveState,
    Episode,
    InnerEntry,
    OpenThread,
    PermissionApproval,
    Provenance,
    UserFact,
)


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso_now(now: datetime | None = None) -> str:
    return _utc_now(now).isoformat()


def _parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _validate_choice(value: str, allowed: frozenset[str], label: str) -> None:
    if value not in allowed:
        raise ValueError(f"Invalid {label}: {value!r} (expected one of {sorted(allowed)})")


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row_to_dialogue(row: sqlite3.Row) -> DialogueEntry:
    raw_attachments = (
        row["attachments_json"] if "attachments_json" in row.keys() else "[]"
    )
    return DialogueEntry(
        id=row["id"],
        seq_id=row["seq_id"],
        role=row["role"],
        origin=row["origin"],
        content=row["content"],
        delivered=bool(row["delivered"]),
        thread_id=row["thread_id"],
        created_at=row["created_at"],
        attachments=json.loads(raw_attachments or "[]"),
    )


def _row_to_approval(row: sqlite3.Row) -> PermissionApproval:
    return PermissionApproval(
        id=row["id"],
        channel=row["channel"],
        tool_name=row["tool_name"],
        args_json=row["args_json"],
        reason=row["reason"],
        status=row["status"],
        remember_scope=row["remember_scope"],
        created_at=row["created_at"],
        resolved_at=row["resolved_at"],
        resolved_by=row["resolved_by"],
    )


def _row_to_inner(row: sqlite3.Row) -> InnerEntry:
    return InnerEntry(
        id=row["id"],
        seq_id=row["seq_id"],
        kind=row["kind"],
        thread_id=row["thread_id"],
        content=row["content"],
        consolidated=bool(row["consolidated"]),
        created_at=row["created_at"],
    )


def _row_to_action(row: sqlite3.Row) -> ActionEntry:
    return ActionEntry(
        id=row["id"],
        seq_id=row["seq_id"],
        channel=row["channel"],
        thread_id=row["thread_id"],
        tool_name=row["tool_name"],
        args_json=row["args_json"],
        result_summary=row["result_summary"],
        result_raw=row["result_raw"],
        success=bool(row["success"]),
        novelty_score=float(row["novelty_score"]),
        duration_ms=int(row["duration_ms"]),
        consolidated=bool(row["consolidated"]),
        created_at=row["created_at"],
    )


def _row_to_thread(row: sqlite3.Row) -> OpenThread:
    return OpenThread(
        id=row["id"],
        title=row["title"],
        question=row["question"],
        origin=row["origin"],
        status=row["status"],
        salience=float(row["salience"]),
        steps_taken=int(row["steps_taken"]),
        max_steps=int(row["max_steps"]),
        last_touched_at=row["last_touched_at"],
        created_at=row["created_at"],
    )


def _row_to_belief(row: sqlite3.Row) -> Belief:
    return Belief(
        id=row["id"],
        topic=row["topic"],
        statement=row["statement"],
        provenance=row["provenance"],
        confidence=float(row["confidence"]),
        source_seq_ids=json.loads(row["source_seq_ids_json"] or "[]"),
        updated_at=row["updated_at"],
        created_at=row["created_at"],
    )


def _row_to_user_fact(row: sqlite3.Row) -> UserFact:
    return UserFact(
        id=row["id"],
        key=row["key"],
        value=row["value"],
        provenance=row["provenance"],
        confidence=float(row["confidence"]),
        source_seq_ids=json.loads(row["source_seq_ids_json"] or "[]"),
        updated_at=row["updated_at"],
        created_at=row["created_at"],
    )


def _row_to_episode(row: sqlite3.Row, score: float | None = None) -> Episode:
    return Episode(
        id=row["id"],
        summary=row["summary"],
        provenance=row["provenance"],
        confidence=float(row["confidence"]),
        source_seq_ids=json.loads(row["source_seq_ids_json"] or "[]"),
        created_at=row["created_at"],
        score=score,
    )


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dialogue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seq_id INTEGER NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
    origin TEXT NOT NULL CHECK(origin IN ('user_input', 'reactive_reply', 'proactive_outreach')),
    content TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 1 CHECK(delivered IN (0, 1)),
    thread_id TEXT,
    attachments_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dialogue_seq ON dialogue(seq_id);
CREATE INDEX IF NOT EXISTS idx_dialogue_undelivered ON dialogue(origin, delivered);

CREATE TABLE IF NOT EXISTS inner_stream (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seq_id INTEGER NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('impulse_summary', 'decision', 'reflection', 'consolidation')),
    thread_id TEXT,
    content TEXT NOT NULL,
    consolidated INTEGER NOT NULL DEFAULT 0 CHECK(consolidated IN (0, 1)),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inner_seq ON inner_stream(seq_id);
CREATE INDEX IF NOT EXISTS idx_inner_unconsolidated ON inner_stream(consolidated);

CREATE TABLE IF NOT EXISTS action_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seq_id INTEGER NOT NULL UNIQUE,
    channel TEXT NOT NULL CHECK(channel IN ('chat', 'autonomous')),
    thread_id TEXT,
    tool_name TEXT NOT NULL,
    args_json TEXT NOT NULL,
    result_summary TEXT NOT NULL,
    result_raw TEXT NOT NULL,
    success INTEGER NOT NULL CHECK(success IN (0, 1)),
    novelty_score REAL NOT NULL DEFAULT 0.0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    consolidated INTEGER NOT NULL DEFAULT 0 CHECK(consolidated IN (0, 1)),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_action_seq ON action_log(seq_id);
CREATE INDEX IF NOT EXISTS idx_action_unconsolidated ON action_log(consolidated);

CREATE TABLE IF NOT EXISTS open_threads (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    question TEXT NOT NULL,
    origin TEXT NOT NULL CHECK(origin IN ('seed', 'user', 'exploration')),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'parked', 'resolved')),
    salience REAL NOT NULL DEFAULT 0.5,
    steps_taken INTEGER NOT NULL DEFAULT 0,
    max_steps INTEGER NOT NULL DEFAULT 6,
    last_touched_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_threads_status_salience ON open_threads(status, salience DESC, last_touched_at DESC);

CREATE TABLE IF NOT EXISTS beliefs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL UNIQUE,
    statement TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK(provenance IN ('user_stated', 'external_observed', 'self_inferred')),
    confidence REAL NOT NULL,
    source_seq_ids_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_model (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    value TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK(provenance IN ('user_stated', 'external_observed', 'self_inferred')),
    confidence REAL NOT NULL,
    source_seq_ids_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    summary TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK(provenance IN ('user_stated', 'external_observed', 'self_inferred')),
    confidence REAL NOT NULL,
    source_seq_ids_json TEXT NOT NULL DEFAULT '[]',
    embedding BLOB,
    created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts
USING fts5(summary, content='episodes', content_rowid='id', tokenize='trigram');

CREATE TRIGGER IF NOT EXISTS episodes_ai AFTER INSERT ON episodes BEGIN
    INSERT INTO episodes_fts(rowid, summary) VALUES (new.id, new.summary);
END;

CREATE TRIGGER IF NOT EXISTS episodes_ad AFTER DELETE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, summary) VALUES('delete', old.id, old.summary);
END;

CREATE TRIGGER IF NOT EXISTS episodes_au AFTER UPDATE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, summary) VALUES('delete', old.id, old.summary);
    INSERT INTO episodes_fts(rowid, summary) VALUES (new.id, new.summary);
END;

CREATE TABLE IF NOT EXISTS token_usage (
    day_utc TEXT PRIMARY KEY,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS autonomous_cycles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    ts_epoch REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cycles_ts ON autonomous_cycles(ts_epoch);

CREATE TABLE IF NOT EXISTS activity_rounds (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    report_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_started ON activity_rounds(started_at DESC);

CREATE TABLE IF NOT EXISTS permission_approvals (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL CHECK(channel IN ('chat', 'autonomous')),
    tool_name TEXT NOT NULL,
    args_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'approved', 'denied', 'expired')),
    remember_scope TEXT CHECK(remember_scope IS NULL OR remember_scope IN ('once', 'session', 'rule')),
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_status_created ON permission_approvals(status, created_at);
"""


class StateStore:
    """Thread-safe SQLite WAL persistent store for Global Workspace Agents v2.

    Uses short-lived connections with ``PRAGMA journal_mode=WAL`` and
    ``PRAGMA busy_timeout=5000`` so concurrent System 1 reads never block on
    System 2 writes, while an internal lock + ``BEGIN IMMEDIATE`` guarantees
    atomic monotonic ``seq_id`` allocation across all three event streams.
    """

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._write_lock = threading.RLock()
        if self.db_path.is_file():
            with self._write_lock, self._connect() as conn:
                self._apply_migrations(conn)

    def _apply_migrations(self, conn: sqlite3.Connection) -> None:
        """Apply idempotent additive v2.1 migrations to an existing or new SQLite DB."""
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(dialogue)").fetchall()
        }
        if cols and "attachments_json" not in cols:
            conn.execute(
                "ALTER TABLE dialogue ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'"
            )
        conn.executescript(_SCHEMA_SQL)
        conn.execute("BEGIN IMMEDIATE;")
        try:
            row = conn.execute(
                "SELECT value FROM meta_kv WHERE key = 'seq_counter'"
            ).fetchone()
            if row is None:
                max_seq = 0
                for tbl in ("dialogue", "inner_stream", "action_log"):
                    tbl_max = conn.execute(
                        f"SELECT COALESCE(MAX(seq_id), 0) FROM {tbl}"
                    ).fetchone()[0]
                    if int(tbl_max) > max_seq:
                        max_seq = int(tbl_max)
                conn.execute(
                    "INSERT OR IGNORE INTO meta_kv(key, value) VALUES('seq_counter', ?)",
                    (str(max_seq),),
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            yield conn
        finally:
            conn.close()

    def _next_seq_id(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT value FROM meta_kv WHERE key = 'seq_counter'"
        ).fetchone()
        current = int(row["value"]) if row else 0
        nxt = current + 1
        conn.execute(
            """
            INSERT INTO meta_kv(key, value) VALUES('seq_counter', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(nxt),),
        )
        return nxt

    def _enforce_thread_cap_tx(
        self,
        conn: sqlite3.Connection,
        max_active: int,
        keep_id: str | None = None,
    ) -> list[str]:
        rows = conn.execute(
            """
            SELECT id, salience, last_touched_at
            FROM open_threads
            WHERE status = 'active'
            ORDER BY salience DESC, last_touched_at DESC
            """
        ).fetchall()
        overflow = len(rows) - max_active
        if overflow <= 0:
            return []

        candidates = [
            r for r in reversed(rows) if keep_id is None or r["id"] != keep_id
        ]
        to_park = [r["id"] for r in candidates[:overflow]]
        if to_park:
            placeholders = ",".join("?" for _ in to_park)
            conn.execute(
                f"UPDATE open_threads SET status = 'parked' WHERE id IN ({placeholders})",
                to_park,
            )
        return to_park

    def initialize(self, seed_threads: list[dict[str, Any]] | None = None) -> None:
        """Enable WAL mode, create/migrate schema and FTS5 tables, and optionally seed threads once."""
        with self._write_lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            self._apply_migrations(conn)

            conn.execute("BEGIN IMMEDIATE;")
            try:
                now = _iso_now()
                conn.execute(
                    "INSERT OR IGNORE INTO meta_kv(key, value) VALUES('seq_counter', '0')"
                )
                default_drives = DriveState(updated_at=now)
                conn.execute(
                    "INSERT OR IGNORE INTO meta_kv(key, value) VALUES('drives_json', ?)",
                    (json.dumps(asdict(default_drives)),),
                )

                seeded_row = conn.execute(
                    "SELECT value FROM meta_kv WHERE key = 'seeded'"
                ).fetchone()
                if seed_threads and seeded_row is None:
                    counts = [
                        conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                        for tbl in ("open_threads", "dialogue", "inner_stream", "action_log")
                    ]
                    if all(c == 0 for c in counts):
                        for item in seed_threads:
                            tid = str(item.get("id") or f"thr-{uuid.uuid4().hex[:8]}")
                            origin = str(item.get("origin", "seed"))
                            _validate_choice(origin, VALID_THREAD_ORIGINS, "thread origin")
                            salience = _clamp01(float(item.get("salience", 0.6)))
                            max_steps = int(item.get("max_steps", 6))
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO open_threads(
                                    id, title, question, origin, status, salience,
                                    steps_taken, max_steps, last_touched_at, created_at
                                ) VALUES (?, ?, ?, ?, 'active', ?, 0, ?, ?, ?)
                                """,
                                (
                                    tid,
                                    str(item["title"]),
                                    str(item["question"]),
                                    origin,
                                    salience,
                                    max_steps,
                                    now,
                                    now,
                                ),
                            )
                    conn.execute(
                        "INSERT OR REPLACE INTO meta_kv(key, value) VALUES('seeded', '1')"
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    # ------------------------------------------------------------------
    # Stream 1: dialogue (external user/assistant exchanges only)
    # ------------------------------------------------------------------

    def append_dialogue(
        self,
        role: str,
        origin: str,
        content: str,
        delivered: bool = True,
        thread_id: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> DialogueEntry:
        _validate_choice(role, VALID_DIALOGUE_ROLES, "dialogue role")
        _validate_choice(origin, VALID_DIALOGUE_ORIGINS, "dialogue origin")
        attachments_json = json.dumps(list(attachments or []))

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                seq_id = self._next_seq_id(conn)
                now = _iso_now()
                cur = conn.execute(
                    """
                    INSERT INTO dialogue(
                        seq_id, role, origin, content, delivered, thread_id,
                        attachments_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        seq_id,
                        role,
                        origin,
                        content,
                        int(bool(delivered)),
                        thread_id,
                        attachments_json,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM dialogue WHERE id = ?", (cur.lastrowid,)
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_dialogue(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def append_dialogue_attachment(
        self,
        dialogue_id: int,
        attachment: dict[str, Any],
    ) -> DialogueEntry:
        """Append a lightweight attachment metadata dict to an existing dialogue row."""
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT * FROM dialogue WHERE id = ?", (dialogue_id,)
                ).fetchone()
                if row is None:
                    raise ValueError(f"Dialogue entry not found: {dialogue_id}")
                raw = row["attachments_json"] if "attachments_json" in row.keys() else "[]"
                existing: list[dict[str, Any]] = json.loads(raw or "[]")
                existing.append(dict(attachment))
                conn.execute(
                    "UPDATE dialogue SET attachments_json = ? WHERE id = ?",
                    (json.dumps(existing), dialogue_id),
                )
                updated = conn.execute(
                    "SELECT * FROM dialogue WHERE id = ?", (dialogue_id,)
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_dialogue(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_recent_dialogue(self, limit: int = 20) -> list[DialogueEntry]:
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM dialogue ORDER BY seq_id DESC LIMIT ?
                ) ORDER BY seq_id ASC
                """,
                (limit,),
            ).fetchall()
        return [_row_to_dialogue(r) for r in rows]

    def get_undelivered_proactive(self) -> list[DialogueEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM dialogue
                WHERE origin = 'proactive_outreach' AND delivered = 0
                ORDER BY seq_id ASC
                """
            ).fetchall()
        return [_row_to_dialogue(r) for r in rows]

    def ack_dialogue(self, ids: list[int]) -> int:
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                cur = conn.execute(
                    f"""
                    UPDATE dialogue
                    SET delivered = 1
                    WHERE delivered = 0 AND id IN ({placeholders})
                    """,
                    list(ids),
                )
                acked = cur.rowcount
                conn.execute("COMMIT;")
                return acked
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    # ------------------------------------------------------------------
    # Stream 2: inner_stream (private thoughts, never sent as chat)
    # ------------------------------------------------------------------

    def append_inner(
        self,
        kind: str,
        content: str,
        thread_id: str | None = None,
    ) -> InnerEntry:
        _validate_choice(kind, VALID_INNER_KINDS, "inner_stream kind")

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                seq_id = self._next_seq_id(conn)
                now = _iso_now()
                cur = conn.execute(
                    """
                    INSERT INTO inner_stream(seq_id, kind, thread_id, content, consolidated, created_at)
                    VALUES (?, ?, ?, ?, 0, ?)
                    """,
                    (seq_id, kind, thread_id, content, now),
                )
                row = conn.execute(
                    "SELECT * FROM inner_stream WHERE id = ?", (cur.lastrowid,)
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_inner(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_recent_inner(self, limit: int = 10) -> list[InnerEntry]:
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM inner_stream ORDER BY seq_id DESC LIMIT ?
                ) ORDER BY seq_id ASC
                """,
                (limit,),
            ).fetchall()
        return [_row_to_inner(r) for r in rows]

    # ------------------------------------------------------------------
    # Stream 3: action_log (objective tool execution observations)
    # ------------------------------------------------------------------

    def append_action(
        self,
        channel: str,
        tool_name: str,
        args_json: str,
        result_summary: str,
        result_raw: str,
        success: bool,
        novelty_score: float = 0.0,
        duration_ms: int = 0,
        thread_id: str | None = None,
    ) -> ActionEntry:
        _validate_choice(channel, VALID_ACTION_CHANNELS, "action channel")

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                seq_id = self._next_seq_id(conn)
                now = _iso_now()
                cur = conn.execute(
                    """
                    INSERT INTO action_log(
                        seq_id, channel, thread_id, tool_name, args_json,
                        result_summary, result_raw, success, novelty_score,
                        duration_ms, consolidated, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        seq_id,
                        channel,
                        thread_id,
                        tool_name,
                        args_json,
                        result_summary,
                        result_raw,
                        int(bool(success)),
                        float(novelty_score),
                        int(duration_ms),
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM action_log WHERE id = ?", (cur.lastrowid,)
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_action(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_recent_actions(
        self,
        limit: int = 10,
        *,
        channel: str | None = None,
    ) -> list[ActionEntry]:
        if limit <= 0:
            return []
        with self._connect() as conn:
            if channel is None:
                rows = conn.execute(
                    """
                    SELECT * FROM (
                        SELECT * FROM action_log ORDER BY seq_id DESC LIMIT ?
                    ) ORDER BY seq_id ASC
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM (
                        SELECT * FROM action_log WHERE channel = ? ORDER BY seq_id DESC LIMIT ?
                    ) ORDER BY seq_id ASC
                    """,
                    (channel, limit),
                ).fetchall()
        return [_row_to_action(r) for r in rows]

    # ------------------------------------------------------------------
    # Consolidation bookkeeping
    # ------------------------------------------------------------------

    def get_unconsolidated_events(
        self,
    ) -> dict[Literal["inner", "actions"], list[Any]]:
        with self._connect() as conn:
            inner_rows = conn.execute(
                "SELECT * FROM inner_stream WHERE consolidated = 0 ORDER BY seq_id ASC"
            ).fetchall()
            action_rows = conn.execute(
                "SELECT * FROM action_log WHERE consolidated = 0 ORDER BY seq_id ASC"
            ).fetchall()
        return {
            "inner": [_row_to_inner(r) for r in inner_rows],
            "actions": [_row_to_action(r) for r in action_rows],
        }

    def mark_consolidated(self, inner_ids: list[int], action_ids: list[int]) -> None:
        if not inner_ids and not action_ids:
            return
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                if inner_ids:
                    placeholders = ",".join("?" for _ in inner_ids)
                    conn.execute(
                        f"UPDATE inner_stream SET consolidated = 1 WHERE id IN ({placeholders})",
                        list(inner_ids),
                    )
                if action_ids:
                    placeholders = ",".join("?" for _ in action_ids)
                    conn.execute(
                        f"UPDATE action_log SET consolidated = 1 WHERE id IN ({placeholders})",
                        list(action_ids),
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    # ------------------------------------------------------------------
    # Open threads (cap + exponential salience decay)
    # ------------------------------------------------------------------

    def upsert_thread(
        self,
        title: str,
        question: str,
        thread_id: str | None = None,
        origin: str = "exploration",
        status: str = "active",
        salience: float = 0.6,
        max_steps: int = 6,
        steps_taken: int | None = None,
        increment_steps: bool = False,
        max_active_threads: int = 7,
    ) -> OpenThread:
        _validate_choice(origin, VALID_THREAD_ORIGINS, "thread origin")
        _validate_choice(status, VALID_THREAD_STATUSES, "thread status")
        tid = thread_id or f"thr-{uuid.uuid4().hex[:8]}"
        sal = _clamp01(salience)
        now = _iso_now()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT * FROM open_threads WHERE id = ?", (tid,)
                ).fetchone()
                if existing is None:
                    new_steps = int(steps_taken) if steps_taken is not None else (1 if increment_steps else 0)
                    conn.execute(
                        """
                        INSERT INTO open_threads(
                            id, title, question, origin, status, salience,
                            steps_taken, max_steps, last_touched_at, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (tid, title, question, origin, status, sal, new_steps, int(max_steps), now, now),
                    )
                else:
                    if steps_taken is not None:
                        new_steps = int(steps_taken)
                    elif increment_steps:
                        new_steps = int(existing["steps_taken"]) + 1
                    else:
                        new_steps = int(existing["steps_taken"])
                    conn.execute(
                        """
                        UPDATE open_threads
                        SET title = ?, question = ?, origin = ?, status = ?,
                            salience = ?, steps_taken = ?, max_steps = ?, last_touched_at = ?
                        WHERE id = ?
                        """,
                        (title, question, origin, status, sal, new_steps, int(max_steps), now, tid),
                    )

                if status == "active" and max_active_threads > 0:
                    self._enforce_thread_cap_tx(conn, max_active_threads, keep_id=tid)

                row = conn.execute(
                    "SELECT * FROM open_threads WHERE id = ?", (tid,)
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_thread(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def list_threads(self, status: str | None = "active") -> list[OpenThread]:
        with self._connect() as conn:
            if status is None:
                rows = conn.execute(
                    """
                    SELECT * FROM open_threads
                    ORDER BY salience DESC, last_touched_at DESC
                    """
                ).fetchall()
            else:
                _validate_choice(status, VALID_THREAD_STATUSES, "thread status")
                rows = conn.execute(
                    """
                    SELECT * FROM open_threads
                    WHERE status = ?
                    ORDER BY salience DESC, last_touched_at DESC
                    """,
                    (status,),
                ).fetchall()
        return [_row_to_thread(r) for r in rows]

    def update_thread_status(
        self,
        thread_id: str,
        status: str,
        increment_steps: bool = False,
        salience: float | None = None,
        max_active_threads: int = 7,
    ) -> OpenThread | None:
        _validate_choice(status, VALID_THREAD_STATUSES, "thread status")
        now = _iso_now()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT * FROM open_threads WHERE id = ?", (thread_id,)
                ).fetchone()
                if existing is None:
                    conn.execute("COMMIT;")
                    return None

                new_steps = int(existing["steps_taken"]) + (1 if increment_steps else 0)
                new_salience = (
                    _clamp01(salience)
                    if salience is not None
                    else float(existing["salience"])
                )
                conn.execute(
                    """
                    UPDATE open_threads
                    SET status = ?, steps_taken = ?, salience = ?, last_touched_at = ?
                    WHERE id = ?
                    """,
                    (status, new_steps, new_salience, now, thread_id),
                )

                if status == "active" and max_active_threads > 0:
                    self._enforce_thread_cap_tx(conn, max_active_threads, keep_id=thread_id)

                row = conn.execute(
                    "SELECT * FROM open_threads WHERE id = ?", (thread_id,)
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_thread(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def enforce_thread_cap(
        self,
        max_active: int = 7,
        keep_id: str | None = None,
    ) -> list[str]:
        """Park lowest-salience active threads beyond ``max_active``."""
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                parked = self._enforce_thread_cap_tx(conn, max_active, keep_id=keep_id)
                conn.execute("COMMIT;")
                return parked
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def decay_threads(
        self,
        now: datetime | None = None,
        half_life_hours: float = 24.0,
        min_salience: float = 0.05,
    ) -> int:
        """Apply exponential time decay to active threads without double-decaying."""
        if half_life_hours <= 0:
            raise ValueError("half_life_hours must be > 0")
        current = _utc_now(now)
        current_iso = current.isoformat()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                last_decay_row = conn.execute(
                    "SELECT value FROM meta_kv WHERE key = 'last_thread_decay_at'"
                ).fetchone()
                last_decay = _parse_iso(last_decay_row["value"]) if last_decay_row else None

                rows = conn.execute(
                    "SELECT id, salience, last_touched_at FROM open_threads WHERE status = 'active'"
                ).fetchall()
                updated = 0
                for row in rows:
                    touched = _parse_iso(row["last_touched_at"])
                    ref = max(touched, last_decay) if last_decay is not None else touched
                    elapsed_hours = (current - ref).total_seconds() / 3600.0
                    if elapsed_hours <= 0.0:
                        continue
                    old_sal = float(row["salience"])
                    factor = 0.5 ** (elapsed_hours / half_life_hours)
                    new_sal = max(min_salience, old_sal * factor)
                    if new_sal < old_sal:
                        conn.execute(
                            "UPDATE open_threads SET salience = ? WHERE id = ?",
                            (new_sal, row["id"]),
                        )
                        updated += 1

                if last_decay is None or current > last_decay:
                    conn.execute(
                        """
                        INSERT INTO meta_kv(key, value) VALUES('last_thread_decay_at', ?)
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value
                        """,
                        (current_iso,),
                    )
                conn.execute("COMMIT;")
                return updated
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    # ------------------------------------------------------------------
    # Beliefs & User Model (with provenance overwrite guards)
    # ------------------------------------------------------------------

    def upsert_belief(
        self,
        topic: str,
        statement: str,
        provenance: Provenance,
        confidence: float,
        source_seq_ids: list[int] | None = None,
    ) -> Belief:
        _validate_choice(provenance, VALID_PROVENANCES, "provenance")
        conf = _clamp01(confidence)
        seq_json = json.dumps(list(source_seq_ids or []))
        now = _iso_now()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT * FROM beliefs WHERE topic = ?", (topic,)
                ).fetchone()
                if existing is not None:
                    if existing["provenance"] == "user_stated" and provenance == "self_inferred":
                        conn.execute("COMMIT;")
                        return _row_to_belief(existing)
                    conn.execute(
                        """
                        UPDATE beliefs
                        SET statement = ?, provenance = ?, confidence = ?,
                            source_seq_ids_json = ?, updated_at = ?
                        WHERE topic = ?
                        """,
                        (statement, provenance, conf, seq_json, now, topic),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO beliefs(
                            topic, statement, provenance, confidence,
                            source_seq_ids_json, updated_at, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (topic, statement, provenance, conf, seq_json, now, now),
                    )
                row = conn.execute(
                    "SELECT * FROM beliefs WHERE topic = ?", (topic,)
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_belief(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def list_beliefs(self, limit: int = 30) -> list[Belief]:
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM beliefs ORDER BY updated_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_belief(r) for r in rows]

    def upsert_user_fact(
        self,
        key: str,
        value: str,
        provenance: Provenance,
        confidence: float,
        source_seq_ids: list[int] | None = None,
    ) -> tuple[UserFact, bool]:
        """Upsert a user fact, returning ``(fact, updated)``.

        Provenance guard: ``self_inferred`` NEVER silently overwrites an
        existing ``user_stated`` fact.
        """
        _validate_choice(provenance, VALID_PROVENANCES, "provenance")
        conf = _clamp01(confidence)
        seq_json = json.dumps(list(source_seq_ids or []))
        now = _iso_now()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT * FROM user_model WHERE key = ?", (key,)
                ).fetchone()
                if existing is not None:
                    if existing["provenance"] == "user_stated" and provenance == "self_inferred":
                        conn.execute("COMMIT;")
                        return _row_to_user_fact(existing), False
                    conn.execute(
                        """
                        UPDATE user_model
                        SET value = ?, provenance = ?, confidence = ?,
                            source_seq_ids_json = ?, updated_at = ?
                        WHERE key = ?
                        """,
                        (value, provenance, conf, seq_json, now, key),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO user_model(
                            key, value, provenance, confidence,
                            source_seq_ids_json, updated_at, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (key, value, provenance, conf, seq_json, now, now),
                    )
                row = conn.execute(
                    "SELECT * FROM user_model WHERE key = ?", (key,)
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_user_fact(row), True
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def list_user_facts(self, limit: int = 30) -> list[UserFact]:
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM user_model ORDER BY updated_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_user_fact(r) for r in rows]

    # ------------------------------------------------------------------
    # Episodes (vector BLOB + FTS5 trigram / LIKE search helpers)
    # ------------------------------------------------------------------

    def add_episode(
        self,
        summary: str,
        provenance: Provenance,
        confidence: float,
        source_seq_ids: list[int] | None = None,
        embedding: list[float] | None = None,
    ) -> Episode:
        _validate_choice(provenance, VALID_PROVENANCES, "provenance")
        conf = _clamp01(confidence)
        seq_json = json.dumps(list(source_seq_ids or []))
        blob: bytes | None = None
        if embedding is not None and len(embedding) > 0:
            blob = np.asarray(embedding, dtype=np.float32).tobytes()
        now = _iso_now()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                cur = conn.execute(
                    """
                    INSERT INTO episodes(
                        summary, provenance, confidence, source_seq_ids_json,
                        embedding, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (summary, provenance, conf, seq_json, blob, now),
                )
                row = conn.execute(
                    "SELECT id, summary, provenance, confidence, source_seq_ids_json, created_at "
                    "FROM episodes WHERE id = ?",
                    (cur.lastrowid,),
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_episode(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def list_episodes(self, limit: int = 50) -> list[Episode]:
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, summary, provenance, confidence, source_seq_ids_json, created_at
                FROM episodes ORDER BY id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [_row_to_episode(r) for r in rows]

    def fetch_episodes_with_embeddings(self) -> list[tuple[Episode, bytes]]:
        """Return all episodes that have a non-null embedding BLOB."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, summary, provenance, confidence, source_seq_ids_json, created_at, embedding
                FROM episodes
                WHERE embedding IS NOT NULL
                ORDER BY id DESC
                """
            ).fetchall()
        return [(_row_to_episode(r), bytes(r["embedding"])) for r in rows]

    def search_episodes_fts(self, query: str, limit: int = 5) -> list[Episode]:
        """Search episodes using SQLite FTS5 trigram matching."""
        cleaned = query.strip()
        if not cleaned or limit <= 0:
            return []
        # Quote as a literal phrase so FTS5 syntax chars (+, -, ", *, :) do not fail
        fts_query = '"' + cleaned.replace('"', '""') + '"'
        with self._connect() as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT e.id, e.summary, e.provenance, e.confidence,
                           e.source_seq_ids_json, e.created_at,
                           bm25(episodes_fts) AS rank
                    FROM episodes_fts
                    JOIN episodes e ON e.id = episodes_fts.rowid
                    WHERE episodes_fts MATCH ?
                    ORDER BY rank ASC, e.id DESC
                    LIMIT ?
                    """,
                    (fts_query, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        return [_row_to_episode(r) for r in rows]

    def search_episodes_like(self, query: str, limit: int = 5) -> list[Episode]:
        """Fallback substring search via escaped SQL LIKE (handles short CJK queries)."""
        cleaned = query.strip()
        if not cleaned or limit <= 0:
            return []
        pattern = f"%{_escape_like(cleaned)}%"
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, summary, provenance, confidence, source_seq_ids_json, created_at
                FROM episodes
                WHERE summary LIKE ? ESCAPE '\\'
                ORDER BY id DESC
                LIMIT ?
                """,
                (pattern, limit),
            ).fetchall()
        return [_row_to_episode(r) for r in rows]

    # ------------------------------------------------------------------
    # Drive state
    # ------------------------------------------------------------------

    def get_drives(self) -> DriveState:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM meta_kv WHERE key = 'drives_json'"
            ).fetchone()
        if row is None:
            return DriveState()
        data = json.loads(row["value"])
        return DriveState(
            curiosity=_clamp01(data.get("curiosity", 0.5)),
            boredom=_clamp01(data.get("boredom", 0.1)),
            social_urge=_clamp01(data.get("social_urge", 0.2)),
            consolidation_pressure=_clamp01(data.get("consolidation_pressure", 0.0)),
            unanswered_proactive=max(0, int(data.get("unanswered_proactive", 0))),
            last_user_interaction_at=data.get("last_user_interaction_at"),
            last_proactive_at=data.get("last_proactive_at"),
            last_observation_at=data.get("last_observation_at"),
            consecutive_low_novelty_cycles=max(
                0, int(data.get("consecutive_low_novelty_cycles", 0))
            ),
            updated_at=data.get("updated_at", ""),
        )

    def save_drives(self, drives: DriveState) -> None:
        drives.curiosity = _clamp01(drives.curiosity)
        drives.boredom = _clamp01(drives.boredom)
        drives.social_urge = _clamp01(drives.social_urge)
        drives.consolidation_pressure = _clamp01(drives.consolidation_pressure)
        drives.unanswered_proactive = max(0, int(drives.unanswered_proactive))
        drives.consecutive_low_novelty_cycles = max(
            0, int(drives.consecutive_low_novelty_cycles)
        )
        drives.updated_at = _iso_now()
        payload = json.dumps(asdict(drives))

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    INSERT INTO meta_kv(key, value) VALUES('drives_json', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (payload,),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    # ------------------------------------------------------------------
    # Budget counters (daily tokens & hourly autonomous cycles)
    # ------------------------------------------------------------------

    def record_token_usage(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        now: datetime | None = None,
    ) -> int:
        current = _utc_now(now)
        day_utc = current.strftime("%Y-%m-%d")
        p = max(0, int(prompt_tokens))
        c = max(0, int(completion_tokens))
        delta = p + c
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    INSERT INTO token_usage(day_utc, prompt_tokens, completion_tokens, total_tokens, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(day_utc) DO UPDATE SET
                        prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                        completion_tokens = completion_tokens + excluded.completion_tokens,
                        total_tokens = total_tokens + excluded.total_tokens,
                        updated_at = excluded.updated_at
                    """,
                    (day_utc, p, c, delta, current.isoformat()),
                )
                total = conn.execute(
                    "SELECT total_tokens FROM token_usage WHERE day_utc = ?",
                    (day_utc,),
                ).fetchone()[0]
                conn.execute("COMMIT;")
                return int(total)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_daily_tokens(self, now: datetime | None = None) -> int:
        day_utc = _utc_now(now).strftime("%Y-%m-%d")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT total_tokens FROM token_usage WHERE day_utc = ?",
                (day_utc,),
            ).fetchone()
        return int(row["total_tokens"]) if row else 0

    def record_autonomous_cycle(self, now: datetime | None = None) -> int:
        current = _utc_now(now)
        ts_epoch = current.timestamp()
        cutoff = ts_epoch - 3600.0
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    "INSERT INTO autonomous_cycles(created_at, ts_epoch) VALUES (?, ?)",
                    (current.isoformat(), ts_epoch),
                )
                count = conn.execute(
                    "SELECT COUNT(*) FROM autonomous_cycles WHERE ts_epoch >= ? AND ts_epoch <= ?",
                    (cutoff, ts_epoch),
                ).fetchone()[0]
                conn.execute("COMMIT;")
                return int(count)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_cycles_last_hour(self, now: datetime | None = None) -> int:
        ts_epoch = _utc_now(now).timestamp()
        cutoff = ts_epoch - 3600.0
        with self._connect() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM autonomous_cycles WHERE ts_epoch >= ? AND ts_epoch <= ?",
                (cutoff, ts_epoch),
            ).fetchone()[0]
        return int(count)

    def save_activity_round(self, report: dict[str, Any]) -> None:
        with self._write_lock, self._connect() as conn:
            conn.execute(
                """INSERT INTO activity_rounds(id, started_at, report_json) VALUES (?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET report_json = excluded.report_json""",
                (report["id"], report["started_at"], json.dumps(report, ensure_ascii=False)),
            )

    def recent_activity_rounds(self, limit: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT id, started_at, report_json FROM activity_rounds
                   UNION ALL
                   SELECT 'legacy-' || c.id, c.created_at, NULL FROM autonomous_cycles c
                   WHERE NOT EXISTS (
                       SELECT 1 FROM activity_rounds r WHERE r.started_at = c.created_at
                   )
                   ORDER BY started_at DESC, id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            json.loads(row["report_json"]) if row["report_json"] else {
                "id": row["id"],
                "started_at": row["started_at"],
                "ended_at": None,
                "revision": 0,
                "status": "legacy",
                "phase": "finished",
                "direction": "",
                "reason": "",
                "outcome": "historical_timestamp_only",
                "tools": [],
            }
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Tool permission approvals queue
    # ------------------------------------------------------------------

    def create_approval(
        self,
        channel: str,
        tool_name: str,
        args: dict[str, Any],
        reason: str = "",
    ) -> PermissionApproval:
        """Persist a new pending tool approval request."""
        _validate_choice(channel, VALID_ACTION_CHANNELS, "approval channel")
        approval_id = f"apr-{uuid.uuid4().hex[:8]}"
        args_json = json.dumps(args, ensure_ascii=False, sort_keys=True)
        now = _iso_now()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    INSERT INTO permission_approvals(
                        id, channel, tool_name, args_json, reason, status,
                        remember_scope, created_at, resolved_at, resolved_by
                    ) VALUES (?, ?, ?, ?, ?, 'pending', NULL, ?, NULL, NULL)
                    """,
                    (approval_id, channel, tool_name, args_json, reason, now),
                )
                row = conn.execute(
                    "SELECT * FROM permission_approvals WHERE id = ?",
                    (approval_id,),
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_approval(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_approval(self, approval_id: str) -> PermissionApproval | None:
        """Fetch a single permission approval by ID, or None if missing."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM permission_approvals WHERE id = ?",
                (approval_id,),
            ).fetchone()
        return _row_to_approval(row) if row is not None else None

    def list_approvals(
        self,
        status: str | None = None,
        limit: int = 50,
    ) -> list[PermissionApproval]:
        """List permission approvals optionally filtered by status, newest first."""
        if limit <= 0:
            return []
        with self._connect() as conn:
            if status is None:
                rows = conn.execute(
                    """
                    SELECT * FROM permission_approvals
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                _validate_choice(status, VALID_APPROVAL_STATUSES, "approval status")
                rows = conn.execute(
                    """
                    SELECT * FROM permission_approvals
                    WHERE status = ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (status, limit),
                ).fetchall()
        return [_row_to_approval(r) for r in rows]

    def resolve_approval(
        self,
        approval_id: str,
        status: str,
        remember_scope: str | None = None,
        resolved_by: str = "user",
    ) -> PermissionApproval | None:
        """Resolve an approval request with status and optional remember_scope."""
        _validate_choice(status, VALID_APPROVAL_STATUSES, "approval status")
        if remember_scope is not None:
            _validate_choice(remember_scope, VALID_REMEMBER_SCOPES, "remember_scope")
        now = _iso_now()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT id FROM permission_approvals WHERE id = ?",
                    (approval_id,),
                ).fetchone()
                if existing is None:
                    conn.execute("COMMIT;")
                    return None
                conn.execute(
                    """
                    UPDATE permission_approvals
                    SET status = ?, remember_scope = ?, resolved_at = ?, resolved_by = ?
                    WHERE id = ?
                    """,
                    (status, remember_scope, now, resolved_by, approval_id),
                )
                row = conn.execute(
                    "SELECT * FROM permission_approvals WHERE id = ?",
                    (approval_id,),
                ).fetchone()
                conn.execute("COMMIT;")
                return _row_to_approval(row)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def expire_stale_approvals(
        self,
        max_age_sec: int = 86400,
        now: datetime | None = None,
    ) -> int:
        """Mark pending approvals older than ``max_age_sec`` as expired."""
        current = _utc_now(now)
        cutoff = current - timedelta(seconds=max(0, int(max_age_sec)))
        current_iso = current.isoformat()

        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                rows = conn.execute(
                    "SELECT id, created_at FROM permission_approvals WHERE status = 'pending'"
                ).fetchall()
                stale_ids = [
                    row["id"] for row in rows if _parse_iso(row["created_at"]) < cutoff
                ]
                if stale_ids:
                    placeholders = ",".join("?" for _ in stale_ids)
                    conn.execute(
                        f"""
                        UPDATE permission_approvals
                        SET status = 'expired', resolved_at = ?, resolved_by = 'system:timeout'
                        WHERE id IN ({placeholders})
                        """,
                        [current_iso, *stale_ids],
                    )
                conn.execute("COMMIT;")
                return len(stale_ids)
            except Exception:
                conn.execute("ROLLBACK;")
                raise
