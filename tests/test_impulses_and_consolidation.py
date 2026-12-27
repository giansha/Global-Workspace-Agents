"""Tests for parallel impulse competition and Sleep memory consolidation."""

from __future__ import annotations

import asyncio

import pytest

from gwa.cognition.consolidation import MemoryConsolidator
from gwa.cognition.drives import ProactiveGateStatus
from gwa.cognition.impulses import ImpulseCompetition
from gwa.llm.client import LLMResponse
from gwa.storage.db import StateStore
from gwa.storage.vector import MemoryRetriever


class StubLLM:
    """Minimal async LLM stub recording calls and returning scripted outputs."""

    def __init__(
        self,
        responses: list[str | Exception] | dict[str, str | Exception],
        embedding: list[float] | None = None,
        embeddings_by_text: dict[str, list[float]] | None = None,
        on_chat=None,
    ) -> None:
        self._responses = list(responses) if isinstance(responses, list) else responses
        self.calls: list[tuple[list[dict], dict]] = []
        self.embed_calls: list[list[str]] = []
        self.embedding = embedding
        self.embeddings_by_text = embeddings_by_text
        self.on_chat = on_chat

    async def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.on_chat is not None:
            await self.on_chat(messages, kwargs)

        if isinstance(self._responses, dict):
            tag = kwargs.get("trace_tag", "")
            item = self._responses[tag]
        else:
            item = self._responses.pop(0)

        if isinstance(item, Exception):
            raise item

        return LLMResponse(
            content=item,
            reasoning="",
            tool_calls=[],
            prompt_tokens=10,
            completion_tokens=10,
            model="fast",
        )

    async def embed(self, texts: list[str]):
        self.embed_calls.append(list(texts))
        if self.embeddings_by_text is not None:
            return [self.embeddings_by_text[t] for t in texts]
        return [list(self.embedding) for _ in texts] if self.embedding else None


@pytest.mark.asyncio
async def test_impulse_competition_skips_social_when_gate_closed(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    llm = StubLLM(
        [
            '{"urge_score": 0.8, "proposal": "Search recent papers on GWT", "target_thread_id": "seed-world", "grounding_ref": "seed"}',
            '{"urge_score": 0.3, "proposal": "No note update needed", "target_thread_id": null, "grounding_ref": ""}',
        ]
    )
    comp = ImpulseCompetition(llm)
    impulses = await comp.gather(
        "<workspace_snapshot/>",
        store.get_drives(),
        ProactiveGateStatus(False, "cooldown"),
        "zh-CN",
    )
    assert {i.module for i in impulses} == {"explorer", "synthesizer"}
    assert len(llm.calls) == 2
    assert all(
        call[1]["tier"] == "fast" and call[1]["thinking_mode"] == "off"
        for call in llm.calls
    )
    assert impulses[0].module == "explorer" and impulses[0].urge_score == pytest.approx(0.8)


@pytest.mark.asyncio
async def test_impulse_competition_runs_all_three_concurrently_when_gate_open(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    drives = store.get_drives()
    drives.social_urge = 0.8
    store.save_drives(drives)

    all_entered = asyncio.Event()
    in_flight = 0
    max_in_flight = 0

    async def barrier_hook(_messages, _kwargs):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        if in_flight == 3:
            all_entered.set()
        await asyncio.wait_for(all_entered.wait(), timeout=2.0)
        in_flight -= 1

    llm = StubLLM(
        {
            "impulse_explorer": '{"urge_score": 0.5, "proposal": "Check benchmarks", "target_thread_id": "t1", "grounding_ref": "obs1"}',
            "impulse_synthesizer": '{"urge_score": 0.4, "proposal": "Write summary note", "target_thread_id": null, "grounding_ref": "obs1"}',
            "impulse_social": '{"urge_score": 0.85, "proposal": "Share benchmark finding", "target_thread_id": "t1", "grounding_ref": "obs1"}',
        },
        on_chat=barrier_hook,
    )
    comp = ImpulseCompetition(llm)
    impulses = await comp.gather(
        "<workspace_snapshot/>",
        drives,
        ProactiveGateStatus(True, "ok"),
        "en",
    )
    assert max_in_flight == 3
    assert {i.module for i in impulses} == {"explorer", "synthesizer", "social"}
    assert len(llm.calls) == 3
    assert all(
        call[1]["tier"] == "fast" and call[1]["thinking_mode"] == "off"
        for call in llm.calls
    )
    assert impulses[0].module == "social"
    assert impulses[0].urge_score == pytest.approx(0.85)


@pytest.mark.asyncio
async def test_impulse_competition_malformed_json_and_error_fallback(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    llm = StubLLM(
        {
            "impulse_explorer": "Here is my thought: not valid json at all!",
            "impulse_synthesizer": '```json\n{"urge_score": 1.7, "proposal": "Distill note", "target_thread_id": "", "grounding_ref": "obs",}\n```',
            "impulse_social": RuntimeError("temporary LLM outage"),
        }
    )
    comp = ImpulseCompetition(llm)
    impulses = await comp.gather(
        "<workspace_snapshot/>",
        store.get_drives(),
        ProactiveGateStatus(True, "ok"),
        "zh-CN",
    )
    by_mod = {i.module: i for i in impulses}
    assert by_mod["explorer"].urge_score == 0.0
    assert by_mod["explorer"].proposal == ""
    assert by_mod["synthesizer"].urge_score == 1.0  # clamped
    assert by_mod["synthesizer"].proposal == "Distill note"
    assert by_mod["synthesizer"].target_thread_id is None
    assert by_mod["social"].urge_score == 0.0
    assert by_mod["social"].proposal == ""


@pytest.mark.asyncio
async def test_consolidation_short_circuits_when_no_unconsolidated_events(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    # Dialogue alone should not trigger consolidation LLM calls.
    store.append_dialogue("user", "user_input", "你好")

    llm = StubLLM(["should never be called"], embedding=[1.0, 0.0])
    res = await MemoryConsolidator(llm, store).run("zh-CN")

    assert res.episodes_created == 0
    assert res.beliefs_updated == 0
    assert res.user_facts_updated == 0
    assert res.consolidated_events == 0
    assert llm.calls == []
    assert llm.embed_calls == []
    assert len(store.get_recent_dialogue()) == 1


@pytest.mark.asyncio
async def test_consolidation_extracts_episodes_and_preserves_dialogue(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.append_dialogue("user", "user_input", "我住在东京")
    store.append_inner("decision", "查了一下东京本周科技展")
    store.append_action(
        "autonomous",
        "web_search",
        "{}",
        "Tokyo tech meetup Friday",
        "raw",
        True,
        0.8,
        100,
    )
    store.upsert_user_fact("city", "Tokyo", "user_stated", 1.0)
    store.upsert_belief("user_pref", "用户偏好简洁回复", "user_stated", 1.0)

    drives = store.get_drives()
    drives.consolidation_pressure = 1.0
    store.save_drives(drives)

    llm = StubLLM(
        [
            """```json
            {
              "episodes": [{"summary": "查到东京周五有科技聚会", "provenance": "external_observed", "confidence": 0.9}],
              "beliefs": [
                {"topic": "tokyo_events", "statement": "东京周五有线下技术活动", "provenance": "external_observed", "confidence": 0.85},
                {"topic": "user_pref", "statement": "用户喜欢长篇报告", "provenance": "self_inferred", "confidence": 0.8}
              ],
              "user_facts": [{"key": "city", "value": "Osaka", "provenance": "self_inferred", "confidence": 0.7}]
            }
            ```"""
        ],
        embedding=[0.5, 0.5],
    )

    res = await MemoryConsolidator(llm, store).run("zh-CN")
    assert res.episodes_created == 1
    assert res.beliefs_updated == 1
    # Provenance guard must block self_inferred Osaka from overwriting user_stated Tokyo
    assert res.user_facts_updated == 0
    assert res.consolidated_events == 2
    assert store.list_user_facts()[0].value == "Tokyo"
    beliefs = {b.topic: b for b in store.list_beliefs()}
    assert beliefs["user_pref"].statement == "用户偏好简洁回复"
    assert beliefs["tokyo_events"].provenance == "external_observed"
    # Dialogue window must remain completely intact
    assert len(store.get_recent_dialogue()) == 1
    # Unconsolidated inner/action events marked consolidated and pressure reset
    uncons = store.get_unconsolidated_events()
    assert len(uncons["inner"]) == 0 and len(uncons["actions"]) == 0
    assert store.get_drives().consolidation_pressure == 0.0
    # Fast model with thinking off
    assert llm.calls[0][1]["tier"] == "fast"
    assert llm.calls[0][1]["thinking_mode"] == "off"


@pytest.mark.asyncio
async def test_consolidation_batch_embeds_episodes_in_single_call(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.append_inner("reflection", "整理了量子纠错和 Rust 异步的笔记")
    store.append_action("autonomous", "write_file", "{}", "wrote notes", "ok", True, 0.7, 50)

    llm = StubLLM(
        [
            """{
              "episodes": [
                {"summary": "阅读量子纠错入门资料", "provenance": "external_observed", "confidence": 0.85},
                {"summary": "总结 Rust 异步结构化并发", "provenance": "invalid_prov", "confidence": 0.8}
              ],
              "beliefs": [],
              "user_model": [
                {"key": "interest", "value": "systems", "provenance": "user_stated", "confidence": 0.9}
              ]
            }"""
        ],
        embeddings_by_text={
            "阅读量子纠错入门资料": [1.0, 0.0],
            "总结 Rust 异步结构化并发": [0.0, 1.0],
        },
    )

    res = await MemoryConsolidator(llm, store).run("zh-CN")
    assert res.episodes_created == 2
    assert res.user_facts_updated == 1
    assert len(llm.embed_calls) == 1
    assert llm.embed_calls[0] == ["阅读量子纠错入门资料", "总结 Rust 异步结构化并发"]

    # Invalid provenance coerced safely to self_inferred
    eps = {ep.summary: ep for ep in store.list_episodes()}
    assert eps["总结 Rust 异步结构化并发"].provenance == "self_inferred"

    # Batch embeddings persisted and retrievable via MemoryRetriever
    retriever = MemoryRetriever(store)
    hits = retriever.search("quantum", query_embedding=[0.99, 0.01], top_k=1)
    assert len(hits) == 1 and hits[0].summary == "阅读量子纠错入门资料"


@pytest.mark.asyncio
async def test_consolidation_handles_malformed_json_and_missing_embeddings(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.append_inner("decision", "探索了新的检索方法")

    # Malformed JSON leaves events unconsolidated for retry
    bad_llm = StubLLM(["broken {json"], embedding=[1.0, 0.0])
    bad_res = await MemoryConsolidator(bad_llm, store).run("en")
    assert bad_res.episodes_created == 0
    assert bad_res.consolidated_events == 0
    assert len(store.get_unconsolidated_events()["inner"]) == 1

    # Valid JSON with embedding=None still stores episode and marks consolidated
    no_embed_llm = StubLLM(
        [
            '{"episodes": [{"summary": "Explored retrieval methods", "provenance": "external_observed", "confidence": 0.75}], "beliefs": [], "user_facts": []}'
        ],
        embedding=None,
    )
    ok_res = await MemoryConsolidator(no_embed_llm, store).run("en")
    assert ok_res.episodes_created == 1
    assert ok_res.consolidated_events == 1
    assert len(store.get_unconsolidated_events()["inner"]) == 0
    assert len(store.list_episodes()) == 1
