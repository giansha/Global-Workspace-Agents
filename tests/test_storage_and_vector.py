"""Tests for SQLite WAL three-stream storage, provenance guards, and hybrid memory search."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from gwa.storage.db import StateStore
from gwa.storage.models import (
    ActionEntry,
    Belief,
    DialogueEntry,
    DriveState,
    Episode,
    InnerEntry,
    OpenThread,
    UserFact,
)
from gwa.storage.vector import MemoryRetriever


def test_wal_mode_and_busy_timeout_configured(tmp_path):
    db_path = tmp_path / "state.db"
    store = StateStore(db_path)
    store.initialize()

    conn = sqlite3.connect(db_path)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert journal_mode.lower() == "wal"
    finally:
        conn.close()

    with store._connect() as sconn:
        busy_timeout = sconn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert busy_timeout >= 5000


def test_three_streams_share_monotonic_seq_id_and_stay_isolated(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    d = store.append_dialogue("user", "user_input", "你好")
    i = store.append_inner("decision", "我准备去查一下量子计算")
    a = store.append_action(
        "autonomous",
        "web_search",
        '{"query":"qc"}',
        "found 3 results",
        "raw",
        True,
        0.8,
        120,
    )
    assert isinstance(d, DialogueEntry)
    assert isinstance(i, InnerEntry)
    assert isinstance(a, ActionEntry)
    assert d.seq_id < i.seq_id < a.seq_id
    assert [x.content for x in store.get_recent_dialogue()] == ["你好"]
    assert [x.content for x in store.get_recent_inner()] == ["我准备去查一下量子计算"]
    assert [x.tool_name for x in store.get_recent_actions()] == ["web_search"]
    assert store.get_recent_dialogue()[0].delivered is True
    assert store.get_recent_inner()[0].consolidated is False
    assert store.get_recent_actions()[0].consolidated is False


def test_seed_threads_applied_only_once_on_empty_db(tmp_path):
    store = StateStore(tmp_path / "state.db")
    seeds = [
        {"id": "seed-env", "title": "Env", "question": "Check env", "origin": "seed", "salience": 0.75},
        {"id": "seed-world", "title": "World", "question": "Check world", "origin": "seed", "salience": 0.7},
        {"id": "seed-curiosity", "title": "Curiosity", "question": "Ask why", "origin": "seed", "salience": 0.6},
    ]
    store.initialize(seed_threads=seeds)
    active = store.list_threads("active")
    assert {t.id for t in active} == {"seed-env", "seed-world", "seed-curiosity"}

    # Resolve all threads and re-initialize; seeds must NOT reappear
    for t in active:
        store.update_thread_status(t.id, "resolved")
    store.initialize(seed_threads=seeds)
    assert store.list_threads("active") == []
    assert len(store.list_threads(None)) == 3


def test_undelivered_proactive_and_ack_dialogue(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.append_dialogue("user", "user_input", "hi", delivered=True)
    p1 = store.append_dialogue("assistant", "proactive_outreach", "发现1", delivered=False)
    p2 = store.append_dialogue("assistant", "proactive_outreach", "发现2", delivered=False)
    store.append_dialogue("assistant", "reactive_reply", "普通回复", delivered=True)

    undelivered = store.get_undelivered_proactive()
    assert [m.id for m in undelivered] == [p1.id, p2.id]
    assert all(m.delivered is False for m in undelivered)

    acked = store.ack_dialogue([p1.id])
    assert acked == 1
    assert [m.id for m in store.get_undelivered_proactive()] == [p2.id]

    # Acking an already delivered row returns 0 newly acked
    assert store.ack_dialogue([p1.id]) == 0
    assert store.ack_dialogue([]) == 0


def test_unconsolidated_events_and_mark_consolidated(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    i1 = store.append_inner("reflection", "思考1")
    i2 = store.append_inner("decision", "决定2")
    a1 = store.append_action("autonomous", "read_file", "{}", "ok", "raw", True, 0.5, 10)
    a2 = store.append_action("chat", "run_shell", "{}", "ok", "raw", True, 0.2, 50)

    uncons = store.get_unconsolidated_events()
    assert set(uncons.keys()) == {"inner", "actions"}
    assert [x.id for x in uncons["inner"]] == [i1.id, i2.id]
    assert [x.id for x in uncons["actions"]] == [a1.id, a2.id]

    store.mark_consolidated([i1.id], [a1.id])
    uncons_after = store.get_unconsolidated_events()
    assert [x.id for x in uncons_after["inner"]] == [i2.id]
    assert [x.id for x in uncons_after["actions"]] == [a2.id]

    # Empty lists should be safe no-ops
    store.mark_consolidated([], [])
    assert len(store.get_unconsolidated_events()["inner"]) == 1


def test_provenance_prevents_self_inferred_overwriting_user_stated(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    fact1, updated1 = store.upsert_user_fact("city", "Tokyo", "user_stated", 0.95, source_seq_ids=[1])
    assert isinstance(fact1, UserFact)
    assert updated1 is True and fact1.value == "Tokyo" and fact1.source_seq_ids == [1]

    fact2, updated2 = store.upsert_user_fact("city", "Osaka", "self_inferred", 0.9, source_seq_ids=[2])
    assert updated2 is False and fact2.value == "Tokyo" and fact2.provenance == "user_stated"

    # external_observed can update? Wait: only self_inferred is blocked from overwriting user_stated,
    # and user_stated can always update user_stated.
    fact3, updated3 = store.upsert_user_fact("city", "Kyoto", "user_stated", 1.0, source_seq_ids=[3])
    assert updated3 is True and fact3.value == "Kyoto" and fact3.source_seq_ids == [3]

    # Beliefs also enforce the same guard
    b1 = store.upsert_belief("pref", "User likes tea", "user_stated", 0.95, source_seq_ids=[1])
    assert isinstance(b1, Belief)
    b2 = store.upsert_belief("pref", "User hates tea", "self_inferred", 0.8, source_seq_ids=[2])
    assert b2.statement == "User likes tea" and b2.provenance == "user_stated"
    b3 = store.upsert_belief("pref", "User likes green tea", "user_stated", 1.0, source_seq_ids=[3])
    assert b3.statement == "User likes green tea"

    assert len(store.list_beliefs()) == 1
    assert len(store.list_user_facts()) == 1


def test_invalid_provenance_rejected(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    with pytest.raises(ValueError):
        store.upsert_user_fact("k", "v", "fabricated", 0.5)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        store.upsert_belief("t", "s", "fabricated", 0.5)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        store.add_episode("sum", "fabricated", 0.5)  # type: ignore[arg-type]


def test_thread_decay_and_active_cap(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    base = datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)

    created = []
    for idx in range(9):
        t = store.upsert_thread(
            title=f"Thread {idx}",
            question=f"Question {idx}",
            thread_id=f"t-{idx}",
            salience=0.1 * (idx + 1),
            max_active_threads=7,
        )
        assert isinstance(t, OpenThread)
        created.append(t)

    active = store.list_threads("active")
    parked = store.list_threads("parked")
    assert len(active) == 7
    assert len(parked) == 2
    assert {t.id for t in parked} == {"t-0", "t-1"}

    # Re-activating a parked thread parks the lowest-salience active thread
    reactivated = store.update_thread_status("t-0", "active", increment_steps=True, salience=0.95, max_active_threads=7)
    assert reactivated is not None and reactivated.steps_taken == 1
    assert len(store.list_threads("active")) == 7
    assert "t-0" in {t.id for t in store.list_threads("active")}
    assert "t-2" in {t.id for t in store.list_threads("parked")}

    # Non-existent thread returns None
    assert store.update_thread_status("missing-id", "resolved") is None

    # Backdate last_touched_at by 24h for exponential half-life decay test
    with store._connect() as conn:
        conn.execute(
            "UPDATE open_threads SET last_touched_at = ?, salience = 0.8 WHERE id = 't-0'",
            (base.isoformat(),),
        )
        conn.commit()

    after_24h = base + timedelta(hours=24)
    decayed_count = store.decay_threads(now=after_24h, half_life_hours=24.0)
    assert decayed_count >= 1
    t0 = next(t for t in store.list_threads("active") if t.id == "t-0")
    assert 0.38 <= t0.salience <= 0.42

    # Repeating decay at the exact same timestamp must NOT double-decay
    store.decay_threads(now=after_24h, half_life_hours=24.0)
    t0_again = next(t for t in store.list_threads("active") if t.id == "t-0")
    assert abs(t0_again.salience - t0.salience) < 1e-6


def test_drives_daily_tokens_and_hourly_cycles(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()

    d = store.get_drives()
    assert isinstance(d, DriveState)
    assert 0.0 <= d.social_urge <= 0.3

    d.curiosity = 0.85
    d.boredom = 0.4
    d.social_urge = 0.65
    d.unanswered_proactive = 1
    store.save_drives(d)
    loaded = store.get_drives()
    assert loaded.curiosity == 0.85
    assert loaded.boredom == 0.4
    assert loaded.social_urge == 0.65
    assert loaded.unanswered_proactive == 1

    day1 = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    day2 = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
    assert store.get_daily_tokens(now=day1) == 0
    assert store.record_token_usage(100, 50, now=day1) == 150
    assert store.record_token_usage(20, 30, now=day1) == 200
    assert store.get_daily_tokens(now=day1) == 200
    assert store.get_daily_tokens(now=day2) == 0

    t0 = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    assert store.record_autonomous_cycle(now=t0) == 1
    assert store.record_autonomous_cycle(now=t0 + timedelta(minutes=10)) == 2
    assert store.get_cycles_last_hour(now=t0 + timedelta(minutes=30)) == 2
    assert store.get_cycles_last_hour(now=t0 + timedelta(minutes=65)) == 1
    assert store.get_cycles_last_hour(now=t0 + timedelta(minutes=75)) == 0


def test_vector_search_and_short_cjk_fts_fallback(tmp_path):
    """Covers Review Focus #4: short CJK queries (<3 chars) without embeddings."""
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    ep1 = store.add_episode(
        "用户提到自己很喜欢量子力学和科普书",
        "user_stated",
        0.9,
        source_seq_ids=[1],
        embedding=[1.0, 0.0, 0.0],
    )
    store.add_episode(
        "今天在沙箱里写了一个爬虫脚本",
        "external_observed",
        0.8,
        source_seq_ids=[2],
        embedding=[0.0, 1.0, 0.0],
    )
    store.add_episode(
        "邻居家的猫在窗台上晒太阳",
        "external_observed",
        0.7,
        embedding=None,
    )
    assert isinstance(ep1, Episode)

    retriever = MemoryRetriever(store)

    # Vector path
    vec_hits = retriever.search("quantum", query_embedding=[0.98, 0.02, 0.0], top_k=1)
    assert len(vec_hits) == 1 and "量子" in vec_hits[0].summary
    assert vec_hits[0].score is not None and vec_hits[0].score > 0.9

    # Vector min_score filtering must NOT fall back to FTS5
    low_hits = retriever.search("量子", query_embedding=[0.0, 0.0, 1.0], top_k=3, min_score=0.25)
    assert low_hits == []

    # Zero-norm vector must not raise or return NaN
    zero_hits = retriever.search("量子", query_embedding=[0.0, 0.0, 0.0], top_k=3)
    assert zero_hits == []

    # Fallback path (no embedding) with 1-char & 2-char CJK queries (< 3 chars breaks bare FTS5 trigram)
    cjk_one = retriever.search("猫", query_embedding=None, top_k=3)
    assert len(cjk_one) == 1 and "猫" in cjk_one[0].summary
    cjk_short = retriever.search("量子", query_embedding=None, top_k=3)
    assert len(cjk_short) == 1 and "量子" in cjk_short[0].summary

    # Fallback path with >= 3-char CJK query via FTS5 trigram
    cjk_long = retriever.search("爬虫脚本", query_embedding=None, top_k=3)
    assert len(cjk_long) == 1 and "爬虫脚本" in cjk_long[0].summary

    # Empty query returns []
    assert retriever.search("   ", query_embedding=None, top_k=3) == []

    # Special FTS5 syntax chars must not crash
    store.add_episode('排查了 C++ "test" 编译报错', "external_observed", 0.8)
    special = retriever.search('C++ "test"', query_embedding=None, top_k=3)
    assert len(special) == 1 and "C++" in special[0].summary

    # LIKE wildcard chars must be escaped literally
    wildcard = retriever.search("%", query_embedding=None, top_k=3)
    assert wildcard == []


def test_concurrent_wal_reads_and_writes(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    errors: list[Exception] = []

    def writer():
        try:
            for idx in range(25):
                store.append_inner("reflection", f"thought-{idx}")
                store.append_action("autonomous", "read_file", "{}", f"res-{idx}", "raw", True, 0.5, 5)
        except Exception as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    def reader():
        try:
            for _ in range(25):
                _ = store.get_recent_inner(10)
                _ = store.get_recent_actions(10)
                _ = store.get_recent_dialogue(10)
        except Exception as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader), threading.Thread(target=reader)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert errors == []
    inner = store.get_recent_inner(100)
    actions = store.get_recent_actions(100)
    assert len(inner) == 25
    assert len(actions) == 25
    seq_ids = sorted([x.seq_id for x in inner] + [x.seq_id for x in actions])
    assert seq_ids == list(range(1, 51))
