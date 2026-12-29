"""Tests for deterministic homeostatic drives, Proactive Gate, and four-layer context builders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from gwa.cognition.context import build_system1_messages, build_system2_snapshot
from gwa.cognition.drives import DriveEngine, ProactiveGateStatus
from gwa.config import GWAConfig
from gwa.storage.db import StateStore
from gwa.storage.models import Episode


def test_proactive_gate_enforces_cooldown_unanswered_cap_and_threshold(tmp_path):
    cfg = GWAConfig(
        agent_home=tmp_path,
        social_cooldown_sec=900,
        max_unanswered_proactive=1,
        proactive_threshold=0.55,
    )
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = DriveEngine(cfg)
    now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)

    d = store.get_drives()
    d.social_urge = 0.7
    d.unanswered_proactive = 1
    status = engine.check_proactive_gate(d, has_grounded_discovery=True, now=now)
    assert isinstance(status, ProactiveGateStatus)
    assert status.allowed is False
    assert status.reason

    d.unanswered_proactive = 0
    d.last_proactive_at = (now - timedelta(seconds=300)).isoformat()
    assert engine.check_proactive_gate(d, has_grounded_discovery=True, now=now).allowed is False

    d.last_proactive_at = (now - timedelta(seconds=1000)).isoformat()
    assert engine.check_proactive_gate(d, has_grounded_discovery=False, now=now).allowed is False
    assert engine.check_proactive_gate(d, has_grounded_discovery=True, now=now).allowed is True

    d.social_urge = 0.40
    below = engine.check_proactive_gate(d, has_grounded_discovery=True, now=now)
    assert below.allowed is False
    assert "threshold" in below.reason


def test_proactive_gate_respects_quiet_hours_overnight_and_same_day(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    d = store.get_drives()
    d.social_urge = 0.85
    d.unanswered_proactive = 0

    overnight_engine = DriveEngine(GWAConfig(agent_home=tmp_path, quiet_hours="23:00-07:30"))
    late = datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc)
    early = datetime(2026, 12, 28, 6, 45, tzinfo=timezone.utc)
    daytime = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)

    assert overnight_engine.check_proactive_gate(d, True, now=late).allowed is False
    assert overnight_engine.check_proactive_gate(d, True, now=early).allowed is False
    assert overnight_engine.check_proactive_gate(d, True, now=daytime).allowed is True

    same_day_engine = DriveEngine(GWAConfig(agent_home=tmp_path, quiet_hours="01:00-05:00"))
    assert same_day_engine.check_proactive_gate(d, True, now=datetime(2026, 12, 27, 2, 15, tzinfo=timezone.utc)).allowed is False
    assert same_day_engine.check_proactive_gate(d, True, now=datetime(2026, 12, 27, 5, 0, tzinfo=timezone.utc)).allowed is True


def test_boredom_rises_without_novelty_and_resets_with_new_observation(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = DriveEngine(cfg)
    d1 = engine.recalibrate_after_cycle(store, max_novelty=0.0, spoke_to_user=False, took_action=False)
    d2 = engine.recalibrate_after_cycle(store, max_novelty=0.0, spoke_to_user=False, took_action=False)
    assert d2.boredom > d1.boredom
    assert d2.consecutive_low_novelty_cycles == 2

    d3 = engine.recalibrate_after_cycle(store, max_novelty=0.85, spoke_to_user=False, took_action=True)
    assert d3.boredom < d2.boredom
    assert d3.social_urge > d2.social_urge
    assert d3.consecutive_low_novelty_cycles == 0
    assert d3.last_observation_at is not None


def test_recalibrate_spoke_to_user_and_on_user_message_reset_pacing(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path, proactive_threshold=0.55)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = DriveEngine(cfg)
    t0 = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)

    d = store.get_drives()
    d.social_urge = 0.85
    store.save_drives(d)

    after_speak = engine.recalibrate_after_cycle(
        store, max_novelty=0.8, spoke_to_user=True, took_action=True, now=t0
    )
    assert after_speak.social_urge == 0.05
    assert after_speak.unanswered_proactive == 1
    assert after_speak.last_proactive_at == t0.isoformat()

    t1 = t0 + timedelta(minutes=5)
    after_user = engine.on_user_message(store, now=t1)
    assert after_user.unanswered_proactive == 0
    assert after_user.social_urge == 0.1
    assert after_user.last_user_interaction_at == t1.isoformat()


def test_update_before_cycle_updates_curiosity_consolidation_and_decays_threads(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path, consolidation_event_threshold=4)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = DriveEngine(cfg)

    store.upsert_thread(
        title="Async Rust",
        question="How does structured concurrency compare?",
        thread_id="t-rust",
        salience=0.8,
    )
    store.append_inner("decision", "think 1")
    store.append_action("autonomous", "web_search", "{}", "res", "raw", True, 0.4, 50)

    now = datetime.now(timezone.utc) + timedelta(hours=24)
    d = engine.update_before_cycle(store, now=now)
    assert d.consolidation_pressure == 0.5
    assert 0.0 <= d.curiosity <= 1.0
    assert 0.0 <= d.social_urge <= 0.45  # silent time drift never crosses proactive_threshold

    # Thread salience must have decayed over 24 hours
    threads = store.list_threads("active")
    assert threads[0].salience < 0.8

    # Adding 2 more unconsolidated events pushes pressure to 1.0
    store.append_inner("reflection", "think 2")
    store.append_inner("reflection", "think 3")
    d_full = engine.update_before_cycle(store, now=now + timedelta(minutes=5))
    assert d_full.consolidation_pressure == 1.0

    # Resolving all threads lowers curiosity
    store.update_thread_status("t-rust", "resolved")
    d_idle = engine.update_before_cycle(store, now=now + timedelta(minutes=10))
    assert d_idle.curiosity < d_full.curiosity


def test_compute_next_interval_sec_adapts_smoothly(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path, min_idle_interval_sec=30, max_idle_interval_sec=900)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = DriveEngine(cfg)

    d = store.get_drives()
    d.curiosity = 0.8
    d.consecutive_low_novelty_cycles = 0
    fast = engine.compute_next_interval_sec(d, took_action=True)
    assert fast == 30.0

    d.curiosity = 0.4
    d.consecutive_low_novelty_cycles = 1
    medium = engine.compute_next_interval_sec(d, took_action=False)
    assert fast < medium < 900.0

    d.curiosity = 0.05
    d.consecutive_low_novelty_cycles = 6
    slow = engine.compute_next_interval_sec(d, took_action=False)
    assert slow == 900.0


def test_source_monitoring_separates_private_thoughts_from_dialogue_roles(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.append_dialogue("user", "user_input", "最近在研究啥")
    store.append_dialogue("assistant", "reactive_reply", "刚在看 Rust 异步")
    store.append_inner("decision", "我还没告诉用户我发现了个内存泄漏的坑")
    store.upsert_user_fact("lang", "Python", "user_stated", 1.0)
    store.upsert_belief("async", "Structured concurrency reduces leaks", "external_observed", 0.8)

    msgs = build_system1_messages("I am WALL-E.", store, recalled=[], language="zh-CN")
    assert msgs[0]["role"] == "system"
    assert "<private_mind_snapshot>" in msgs[0]["content"]
    assert "内存泄漏的坑" in msgs[0]["content"]
    assert "用户完全看不到" in msgs[0]["content"]
    # Dialogue turns must ONLY contain actual spoken dialogue, never inner_stream
    turns = msgs[1:]
    assert [(m["role"], m["content"]) for m in turns] == [
        ("user", "最近在研究啥"),
        ("assistant", "刚在看 Rust 异步"),
    ]

    snap = build_system2_snapshot(
        "I am WALL-E.", store, recalled=[], drives=store.get_drives(), language="zh-CN"
    )
    assert "<dialogue_with_user>" in snap
    assert "<your_private_thoughts>" in snap
    assert "[用户曾说]" in snap
    assert "[查证观测]" in snap
    assert "[USER]" in snap
    assert "[YOU_SPOKE_TO_USER]" in snap


def test_context_builders_english_provenance_and_all_sections(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    now = datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc)

    store.upsert_thread(
        title="SQLite WAL",
        question="Verify concurrent reads during writes",
        thread_id="t-wal",
        salience=0.9,
        steps_taken=6,
        max_steps=6,
    )
    store.append_dialogue("user", "user_input", "Hello there")
    store.append_dialogue("assistant", "proactive_outreach", "Found a neat benchmark")
    store.append_inner("reflection", "Unspoken note about latency")
    store.append_action(
        "autonomous",
        "run_shell",
        '{"command":"pytest"}',
        "8 passed in 0.4s",
        "raw output",
        True,
        0.7,
        400,
    )
    store.upsert_user_fact("timezone", "UTC+9", "user_stated", 1.0)
    store.upsert_belief("wal", "WAL allows concurrent readers", "external_observed", 0.9)
    store.upsert_belief("pref", "User prefers concise notes", "self_inferred", 0.5)

    recalled = [
        Episode(
            id=1,
            summary="Ran WAL benchmark script",
            provenance="external_observed",
            confidence=0.85,
            source_seq_ids=[4],
            created_at=now.isoformat(),
            score=0.92,
        )
    ]

    msgs = build_system1_messages("I am WALL-E.", store, recalled=recalled, language="en", now=now)
    assert msgs[0]["role"] == "system"
    sys_text = msgs[0]["content"]
    assert "<private_mind_snapshot>" in sys_text
    assert "cannot see it" in sys_text.lower()
    assert "Unspoken note about latency" in sys_text
    assert "8 passed in 0.4s" in sys_text
    assert "[observed]" in sys_text
    assert "[user_stated]" in sys_text
    assert "[inferred]" in sys_text
    assert [(m["role"], m["content"]) for m in msgs[1:]] == [
        ("user", "Hello there"),
        ("assistant", "Found a neat benchmark"),
    ]

    drives = store.get_drives()
    drives.last_user_interaction_at = (now - timedelta(minutes=25)).isoformat()
    drives.last_proactive_at = (now - timedelta(minutes=10)).isoformat()
    drives.unanswered_proactive = 1

    snap = build_system2_snapshot(
        "I am WALL-E.", store, recalled=recalled, drives=drives, language="en", now=now
    )
    assert isinstance(snap, str)
    for tag in (
        "<workspace_snapshot>",
        "</workspace_snapshot>",
        "<clock_and_silence>",
        "<dialogue_with_user>",
        "<your_private_thoughts>",
        "<recent_observations>",
        "<open_threads>",
        "<drives>",
        "<beliefs_and_user_model>",
        "<recalled_memories>",
    ):
        assert tag in snap
    assert "[user_stated]" in snap
    assert "[observed]" in snap
    assert "[inferred]" in snap
    assert "6/6" in snap
    assert "max_steps" in snap.lower()
    assert "25m" in snap
    assert "10m" in snap


def test_system1_context_syncs_live_activity_approvals_and_autonomous_excerpts(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.append_dialogue("user", "user_input", "你刚才在后台查什么呢？")

    # Background autonomous observation with rich raw search snippet
    store.append_action(
        "autonomous",
        "web_search",
        '{"query":"14万年前 骨头 考古"}',
        "web_search [ddgs] '14万年前 骨头 考古' -> 2 results",
        "1. 海底惊现14万年前远古祖先骨骼，发现于印尼爪哇岛附近淹没的巽他之地。",
        True,
        0.8,
        120,
    )
    # 6 subsequent chat tool calls must NOT crowd out the autonomous observation
    for i in range(6):
        store.append_action(
            "chat",
            "list_files",
            "{}",
            f"listed {i}",
            f"file_{i}.txt",
            True,
            0.1,
            10,
        )

    # Pending approval waiting for user confirmation
    store.create_approval(
        channel="autonomous",
        tool_name="run_shell",
        args={"command": "python parse_news.py", "purpose": "解析刚才抓取的考古报道文本"},
        reason="解析刚才抓取的考古报道文本",
    )

    live_activity = [
        {
            "id": "round-live",
            "status": "running",
            "phase": "tool",
            "direction": "核实14万年前古人类骨骼研究细节",
            "reason": "看到中文报道提到爪哇岛海底化石，想核对论文出处",
            "outcome": "",
            "tools": [
                {"id": 1, "name": "web_search", "status": "completed", "summary": "web_search -> 2 results"},
                {"id": 2, "name": "web_fetch", "status": "running", "summary": ""},
            ],
        }
    ]
    in_flight = {"name": "web_fetch", "arguments": {"url": "https://news.qq.com/rain/a/20250522A09R3400"}}

    msgs = build_system1_messages(
        "I am WALL-E.",
        store,
        recalled=[],
        language="zh-CN",
        live_activity=live_activity,
        in_flight_tool=in_flight,
    )
    sys_text = msgs[0]["content"]
    # Live System 2 direction, reason, and in-flight tool URL are immediately visible
    assert "核实14万年前古人类骨骼研究细节" in sys_text
    assert "爪哇岛海底化石" in sys_text
    assert "https://news.qq.com/rain/a/20250522A09R3400" in sys_text
    # Pending approval tool & intent are visible
    assert "python parse_news.py" in sys_text
    assert "解析刚才抓取的考古报道文本" in sys_text
    # Autonomous observation & raw excerpt survive despite 6 newer chat actions
    assert "淹没的巽他之地" in sys_text
    assert "14万年前 骨头 考古" in sys_text
    # Source Monitoring preserved: dialogue turns only contain actual user message
    assert [(m["role"], m["content"]) for m in msgs[1:]] == [("user", "你刚才在后台查什么呢？")]

