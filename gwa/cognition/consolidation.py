"""Sleep memory consolidation cycle extracting episodes, beliefs, and user facts."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from gwa.llm.client import LLMClient, _strip_trailing_commas
from gwa.storage.db import StateStore
from gwa.storage.models import (
    VALID_PROVENANCES,
    ActionEntry,
    DialogueEntry,
    InnerEntry,
    Provenance,
)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)\n?\s*```", re.DOTALL | re.IGNORECASE)


def _clamp01(value: Any, default: float = 0.5) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, num))


def _safe_provenance(value: Any) -> Provenance:
    if isinstance(value, str) and value in VALID_PROVENANCES:
        return value  # type: ignore[return-value]
    return "self_inferred"


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    """Parse a JSON object from LLM text, tolerating fences, prose, and trailing commas."""
    text = (raw or "").strip()
    if not text:
        return None

    candidates: list[str] = [text]
    for match in _CODE_FENCE_RE.finditer(text):
        inner = match.group(1).strip()
        if inner:
            candidates.append(inner)

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])

    for candidate in candidates:
        for variant in (candidate, _strip_trailing_commas(candidate)):
            try:
                parsed = json.loads(variant)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return None


def _coerce_seq_ids(raw: Any, fallback: list[int]) -> list[int]:
    if isinstance(raw, list):
        ids: list[int] = []
        for item in raw:
            if isinstance(item, int) and not isinstance(item, bool):
                ids.append(item)
        if ids:
            return ids
    return list(fallback)


def _format_dialogue_context(entries: list[DialogueEntry]) -> str:
    if not entries:
        return "(none)"
    lines = []
    for entry in entries:
        tag = "USER" if entry.role == "user" else "ASSISTANT"
        lines.append(f"[seq={entry.seq_id} {tag} {entry.created_at}] {entry.content}")
    return "\n".join(lines)


def _format_inner_events(entries: list[InnerEntry]) -> str:
    if not entries:
        return "(none)"
    return "\n".join(
        f"[seq={entry.seq_id} {entry.kind} thread={entry.thread_id or '-'} {entry.created_at}] {entry.content}"
        for entry in entries
    )


def _format_action_events(entries: list[ActionEntry]) -> str:
    if not entries:
        return "(none)"
    lines = []
    for entry in entries:
        status = "ok" if entry.success else "err"
        lines.append(
            f"[seq={entry.seq_id} {entry.channel} {entry.tool_name} {status} "
            f"novelty={entry.novelty_score:.2f} {entry.created_at}] {entry.result_summary}"
        )
    return "\n".join(lines)


def _build_consolidation_messages(
    inner_events: list[InnerEntry],
    action_events: list[ActionEntry],
    dialogue_context: list[DialogueEntry],
    language: str,
    existing_user_keys: list[str] | None = None,
    existing_belief_topics: list[str] | None = None,
) -> list[dict[str, str]]:
    is_zh = language.lower().startswith("zh")
    user_keys_str = ", ".join(existing_user_keys or []) or "(none)"
    belief_topics_str = ", ".join(existing_belief_topics or []) or "(none)"
    if is_zh:
        system_prompt = (
            "你是记忆巩固模块。请从尚未整理的私有思考、客观工具观测以及近期只读对话上下文中，"
            "提炼出简洁、有依据的长期记忆更新。\n"
            "严格遵守来源归因（provenance）：\n"
            "- user_stated：仅限用户明确亲口表达的事实\n"
            "- external_observed：工具/网页/沙箱实际返回的客观结果\n"
            "- self_inferred：模型自身的综合、猜测或判断（严禁覆盖 user_stated 事实）\n"
            "键名复用规则：如果某条用户事实或观点已存在对应键名，请严格复用已有键名更新，"
            "不要创建不同语言的重复键（例如已有“姓名”就不要再建“name”）；若信息已完整记录且无变化则省略。\n"
            "仅输出一个 JSON 对象，不要包含额外说明：\n"
            '{"episodes": [{"summary": "1-3条简洁经历摘要", "provenance": "external_observed", "confidence": 0.8, "source_seq_ids": [1]}], '
            '"beliefs": [{"topic": "短标识", "statement": "观点陈述", "provenance": "external_observed", "confidence": 0.8, "source_seq_ids": [1]}], '
            '"user_facts": [{"key": "属性键", "value": "属性值", "provenance": "user_stated", "confidence": 0.9, "source_seq_ids": [1]}]}\n'
            "如果没有值得写入长期记忆的内容，对应数组返回空数组 []。"
        )
    else:
        system_prompt = (
            "You are the memory consolidation module. Distill concise, grounded long-term memory updates "
            "from unconsolidated private thoughts, objective tool observations, and recent read-only dialogue context.\n"
            "Strictly assign provenance:\n"
            "- user_stated: ONLY facts explicitly stated by the user\n"
            "- external_observed: objective results returned by sandbox/web tools\n"
            "- self_inferred: your own synthesis, inference, or hypothesis (never overwrites user_stated facts)\n"
            "Key reuse rule: reuse existing user_facts keys and belief topics when updating the same attribute; "
            "NEVER create translated duplicates (e.g. do not add 'name' if '姓名' already exists). Omit unchanged facts.\n"
            "Return ONLY a single JSON object with no extra prose:\n"
            '{"episodes": [{"summary": "1-3 concise summaries", "provenance": "external_observed", "confidence": 0.8, "source_seq_ids": [1]}], '
            '"beliefs": [{"topic": "short_key", "statement": "belief statement", "provenance": "external_observed", "confidence": 0.8, "source_seq_ids": [1]}], '
            '"user_facts": [{"key": "fact_key", "value": "fact_value", "provenance": "user_stated", "confidence": 0.9, "source_seq_ids": [1]}]}\n'
            "Return empty arrays [] for categories with nothing worth persisting."
        )

    user_prompt = (
        f"<existing_user_model_keys>{user_keys_str}</existing_user_model_keys>\n"
        f"<existing_belief_topics>{belief_topics_str}</existing_belief_topics>\n\n"
        "<dialogue_context>\n"
        f"{_format_dialogue_context(dialogue_context)}\n"
        "</dialogue_context>\n\n"
        "<unconsolidated_inner_stream>\n"
        f"{_format_inner_events(inner_events)}\n"
        "</unconsolidated_inner_stream>\n\n"
        "<unconsolidated_action_log>\n"
        f"{_format_action_events(action_events)}\n"
        "</unconsolidated_action_log>"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


@dataclass
class ConsolidationResult:
    """Summary counts produced by one Sleep memory consolidation cycle."""

    episodes_created: int
    beliefs_updated: int
    user_facts_updated: int
    consolidated_events: int


class MemoryConsolidator:
    """Consolidates unconsolidated inner/action logs into episodic and semantic memory."""

    def __init__(self, llm: LLMClient, store: StateStore) -> None:
        self.llm = llm
        self.store = store

    async def run(self, language: str) -> ConsolidationResult:
        """Execute a consolidation cycle without deleting or truncating ``dialogue``."""
        uncons = self.store.get_unconsolidated_events()
        inner_events: list[InnerEntry] = list(uncons.get("inner", []))
        action_events: list[ActionEntry] = list(uncons.get("actions", []))

        if not inner_events and not action_events:
            return ConsolidationResult(
                episodes_created=0,
                beliefs_updated=0,
                user_facts_updated=0,
                consolidated_events=0,
            )

        dialogue_context = self.store.get_recent_dialogue(limit=12)
        existing_user_keys = [f.key for f in self.store.list_user_facts(limit=50)]
        existing_belief_topics = [b.topic for b in self.store.list_beliefs(limit=50)]
        messages = _build_consolidation_messages(
            inner_events=inner_events,
            action_events=action_events,
            dialogue_context=dialogue_context,
            language=language,
            existing_user_keys=existing_user_keys,
            existing_belief_topics=existing_belief_topics,
        )

        resp = await self.llm.chat(
            messages,
            tier="fast",
            thinking_mode="off",
            temperature=0.2,
            max_tokens=1024,
            trace_tag="consolidation",
        )

        parsed = _parse_json_object(resp.content)
        if parsed is None:
            # Leave events unconsolidated so a later cycle can retry cleanly.
            return ConsolidationResult(
                episodes_created=0,
                beliefs_updated=0,
                user_facts_updated=0,
                consolidated_events=0,
            )

        batch_seq_ids = sorted(
            [e.seq_id for e in inner_events] + [e.seq_id for e in action_events]
        )

        raw_episodes = parsed.get("episodes")
        episode_items: list[dict[str, Any]] = []
        if isinstance(raw_episodes, list):
            for item in raw_episodes:
                if not isinstance(item, dict):
                    continue
                summary = str(item.get("summary") or "").strip()
                if summary:
                    episode_items.append(
                        {
                            "summary": summary,
                            "provenance": _safe_provenance(item.get("provenance")),
                            "confidence": _clamp01(item.get("confidence"), default=0.7),
                            "source_seq_ids": _coerce_seq_ids(
                                item.get("source_seq_ids"), batch_seq_ids
                            ),
                        }
                    )

        embeddings: list[list[float]] | None = None
        if episode_items:
            summaries = [ep["summary"] for ep in episode_items]
            try:
                maybe_embeds = await self.llm.embed(summaries)
                if maybe_embeds is not None and len(maybe_embeds) == len(summaries):
                    embeddings = maybe_embeds
            except Exception:
                embeddings = None

        episodes_created = 0
        for idx, ep in enumerate(episode_items):
            emb = embeddings[idx] if embeddings is not None else None
            self.store.add_episode(
                summary=ep["summary"],
                provenance=ep["provenance"],
                confidence=ep["confidence"],
                source_seq_ids=ep["source_seq_ids"],
                embedding=emb,
            )
            episodes_created += 1

        existing_beliefs = {b.topic: b for b in self.store.list_beliefs(limit=200)}
        beliefs_updated = 0
        raw_beliefs = parsed.get("beliefs")
        if isinstance(raw_beliefs, list):
            for item in raw_beliefs:
                if not isinstance(item, dict):
                    continue
                topic = str(item.get("topic") or "").strip()
                statement = str(item.get("statement") or "").strip()
                if not topic or not statement:
                    continue
                provenance = _safe_provenance(item.get("provenance"))
                confidence = _clamp01(item.get("confidence"), default=0.7)
                seq_ids = _coerce_seq_ids(item.get("source_seq_ids"), batch_seq_ids)

                prev = existing_beliefs.get(topic)
                blocked_by_guard = (
                    prev is not None
                    and prev.provenance == "user_stated"
                    and provenance == "self_inferred"
                )
                saved = self.store.upsert_belief(
                    topic=topic,
                    statement=statement,
                    provenance=provenance,
                    confidence=confidence,
                    source_seq_ids=seq_ids,
                )
                if not blocked_by_guard and saved.statement == statement and saved.provenance == provenance:
                    existing_beliefs[topic] = saved
                    beliefs_updated += 1

        user_facts_updated = 0
        raw_facts = (
            parsed.get("user_facts")
            if "user_facts" in parsed
            else parsed.get("user_model")
        )
        if isinstance(raw_facts, list):
            for item in raw_facts:
                if not isinstance(item, dict):
                    continue
                key = str(item.get("key") or "").strip()
                value = str(item.get("value") or "").strip()
                if not key or not value:
                    continue
                provenance = _safe_provenance(item.get("provenance"))
                confidence = _clamp01(item.get("confidence"), default=0.7)
                seq_ids = _coerce_seq_ids(item.get("source_seq_ids"), batch_seq_ids)
                _, updated = self.store.upsert_user_fact(
                    key=key,
                    value=value,
                    provenance=provenance,
                    confidence=confidence,
                    source_seq_ids=seq_ids,
                )
                if updated:
                    user_facts_updated += 1

        inner_ids = [e.id for e in inner_events]
        action_ids = [e.id for e in action_events]
        self.store.mark_consolidated(inner_ids, action_ids)

        drives = self.store.get_drives()
        drives.consolidation_pressure = 0.0
        self.store.save_drives(drives)

        return ConsolidationResult(
            episodes_created=episodes_created,
            beliefs_updated=beliefs_updated,
            user_facts_updated=user_facts_updated,
            consolidated_events=len(inner_ids) + len(action_ids),
        )
