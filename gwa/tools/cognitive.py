"""Cognitive management tools and gated proactive outreach tool."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from gwa.storage.db import StateStore
from gwa.storage.models import DialogueEntry, Provenance
from gwa.tools.registry import ToolResult, ToolSpec

_PROVENANCE_ENUM = ["user_stated", "external_observed", "self_inferred"]
_THREAD_ORIGIN_ENUM = ["seed", "user", "exploration"]
_THREAD_STATUS_ENUM = ["active", "parked", "resolved"]


def build_cognitive_tools(
    store: StateStore,
    on_proactive_message: Callable[[DialogueEntry], Awaitable[None] | None] | None = None,
) -> list[ToolSpec]:
    """Build ``manage_thread``, ``update_belief``, ``update_user_model``, and ``message_user``."""

    async def manage_thread(
        action: str,
        thread_id: str | None = None,
        title: str | None = None,
        question: str | None = None,
        origin: str | None = None,
        salience: float | None = None,
        max_steps: int | None = None,
        increment_steps: bool = False,
        status: str | None = None,
    ) -> ToolResult:
        act = action.strip().lower()

        if act == "list":
            threads = store.list_threads(status=status if status is not None else "active")
            if not threads:
                return ToolResult(
                    success=True,
                    output="(no threads)",
                    summary="listed 0 threads",
                    data={"threads": []},
                )
            lines = [
                f"- [{t.id}] ({t.status}, salience={t.salience:.2f}, steps={t.steps_taken}/{t.max_steps}) "
                f"{t.title}: {t.question}"
                for t in threads
            ]
            return ToolResult(
                success=True,
                output="\n".join(lines),
                summary=f"listed {len(threads)} threads",
                data={"threads": [t.id for t in threads]},
            )

        if act == "create":
            if not title or not question:
                return ToolResult(
                    success=False,
                    output="Creating a thread requires both 'title' and 'question'.",
                    summary="manage_thread create missing fields",
                )
            thread = store.upsert_thread(
                title=title.strip(),
                question=question.strip(),
                thread_id=thread_id,
                origin=origin or "exploration",
                status=status or "active",
                salience=0.6 if salience is None else float(salience),
                max_steps=6 if max_steps is None else int(max_steps),
                increment_steps=bool(increment_steps),
            )
            return ToolResult(
                success=True,
                output=f"Created thread [{thread.id}] {thread.title}: {thread.question}",
                summary=f"thread created: {thread.id}",
                novelty_score=0.1,
                data={"thread_id": thread.id, "status": thread.status},
            )

        if act == "update":
            if not thread_id:
                return ToolResult(
                    success=False,
                    output="Updating a thread requires 'thread_id'.",
                    summary="manage_thread update missing thread_id",
                )
            existing = next((t for t in store.list_threads(status=None) if t.id == thread_id), None)
            if existing is None:
                return ToolResult(
                    success=False,
                    output=f"Thread not found: {thread_id}",
                    summary=f"thread missing: {thread_id}",
                )
            thread = store.upsert_thread(
                title=(title.strip() if title is not None else existing.title),
                question=(question.strip() if question is not None else existing.question),
                thread_id=existing.id,
                origin=(origin if origin is not None else existing.origin),
                status=(status if status is not None else existing.status),
                salience=(existing.salience if salience is None else float(salience)),
                max_steps=(existing.max_steps if max_steps is None else int(max_steps)),
                increment_steps=bool(increment_steps),
            )
            return ToolResult(
                success=True,
                output=f"Updated thread [{thread.id}] ({thread.status}, steps={thread.steps_taken}/{thread.max_steps}): {thread.title}",
                summary=f"thread updated: {thread.id}",
                data={"thread_id": thread.id, "status": thread.status, "steps_taken": thread.steps_taken},
            )

        if act in {"step", "resolve", "park"}:
            if not thread_id:
                return ToolResult(
                    success=False,
                    output=f"Action '{act}' requires 'thread_id'.",
                    summary=f"manage_thread {act} missing thread_id",
                )
            target_status = (
                "resolved"
                if act == "resolve"
                else "parked"
                if act == "park"
                else (status or "active")
            )
            do_increment = True if act == "step" else bool(increment_steps)
            thread = store.update_thread_status(
                thread_id=thread_id,
                status=target_status,
                increment_steps=do_increment,
                salience=salience,
            )
            if thread is None:
                return ToolResult(
                    success=False,
                    output=f"Thread not found: {thread_id}",
                    summary=f"thread missing: {thread_id}",
                )
            msg = f"Thread [{thread.id}] -> {thread.status} (steps={thread.steps_taken}/{thread.max_steps})"
            if thread.status == "active" and thread.steps_taken >= thread.max_steps:
                msg += " — step limit reached; summarize findings and resolve or park this thread."
            return ToolResult(
                success=True,
                output=msg,
                summary=f"thread {act}: {thread.id}",
                data={"thread_id": thread.id, "status": thread.status, "steps_taken": thread.steps_taken},
            )

        return ToolResult(
            success=False,
            output=f"Unknown manage_thread action: {action!r} (expected create|update|step|resolve|park|list).",
            summary=f"manage_thread invalid action: {action}",
        )

    async def update_belief(
        topic: str,
        statement: str,
        provenance: Provenance = "self_inferred",
        confidence: float = 0.6,
        source_seq_ids: list[int] | None = None,
    ) -> ToolResult:
        cleaned_topic = topic.strip()
        cleaned_stmt = statement.strip()
        if not cleaned_topic or not cleaned_stmt:
            return ToolResult(
                success=False,
                output="Both 'topic' and 'statement' are required.",
                summary="update_belief missing fields",
            )
        existing = next((b for b in store.list_beliefs(limit=200) if b.topic == cleaned_topic), None)
        belief = store.upsert_belief(
            topic=cleaned_topic,
            statement=cleaned_stmt,
            provenance=provenance,
            confidence=confidence,
            source_seq_ids=source_seq_ids,
        )
        if existing is not None and existing.provenance == "user_stated" and provenance == "self_inferred":
            return ToolResult(
                success=False,
                output=(
                    f"Blocked by provenance guard: belief '{cleaned_topic}' is user_stated "
                    f"({existing.statement!r}); self_inferred cannot overwrite it."
                ),
                summary=f"belief guarded: {cleaned_topic}",
                data={"updated": False, "topic": belief.topic, "provenance": belief.provenance},
            )
        return ToolResult(
            success=True,
            output=f"Belief updated [{belief.topic}] ({belief.provenance}, conf={belief.confidence:.2f}): {belief.statement}",
            summary=f"belief updated: {belief.topic}",
            data={"updated": True, "topic": belief.topic, "provenance": belief.provenance},
        )

    async def update_user_model(
        key: str,
        value: str,
        provenance: Provenance = "self_inferred",
        confidence: float = 0.6,
        source_seq_ids: list[int] | None = None,
    ) -> ToolResult:
        cleaned_key = key.strip()
        cleaned_val = value.strip()
        if not cleaned_key or not cleaned_val:
            return ToolResult(
                success=False,
                output="Both 'key' and 'value' are required.",
                summary="update_user_model missing fields",
            )
        fact, updated = store.upsert_user_fact(
            key=cleaned_key,
            value=cleaned_val,
            provenance=provenance,
            confidence=confidence,
            source_seq_ids=source_seq_ids,
        )
        if not updated:
            return ToolResult(
                success=False,
                output=(
                    f"Blocked by provenance guard: user fact '{cleaned_key}' is user_stated "
                    f"({fact.value!r}); self_inferred cannot silently overwrite it."
                ),
                summary=f"user_model guarded: {cleaned_key}",
                data={"updated": False, "key": fact.key, "value": fact.value, "provenance": fact.provenance},
            )
        return ToolResult(
            success=True,
            output=f"User model updated [{fact.key}] ({fact.provenance}, conf={fact.confidence:.2f}): {fact.value}",
            summary=f"user_model updated: {fact.key}",
            data={"updated": True, "key": fact.key, "value": fact.value, "provenance": fact.provenance},
        )

    async def message_user(content: str, thread_id: str | None = None) -> ToolResult:
        cleaned = content.strip()
        if not cleaned:
            return ToolResult(
                success=False,
                output="Message content must not be empty.",
                summary="message_user empty content",
            )
        entry = store.append_dialogue(
            role="assistant",
            origin="proactive_outreach",
            content=cleaned,
            delivered=False,
            thread_id=thread_id,
        )
        if on_proactive_message is not None:
            callback_result: Any = on_proactive_message(entry)
            if inspect.isawaitable(callback_result):
                await callback_result
        return ToolResult(
            success=True,
            output=f"Proactive message queued (id={entry.id}, seq_id={entry.seq_id}).",
            summary=f"message_user queued id={entry.id}",
            data={
                "dialogue_id": entry.id,
                "seq_id": entry.seq_id,
                "origin": entry.origin,
                "delivered": entry.delivered,
                "thread_id": entry.thread_id,
            },
        )

    return [
        ToolSpec(
            name="manage_thread",
            description="Create, update, advance, resolve, park, or list open exploration threads.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "update", "step", "resolve", "park", "list"],
                    },
                    "thread_id": {"type": "string"},
                    "title": {"type": "string"},
                    "question": {"type": "string"},
                    "origin": {"type": "string", "enum": _THREAD_ORIGIN_ENUM},
                    "salience": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "max_steps": {"type": "integer", "minimum": 1},
                    "increment_steps": {"type": "boolean", "default": False},
                    "status": {"type": "string", "enum": _THREAD_STATUS_ENUM},
                },
                "required": ["action"],
            },
            handler=manage_thread,
            mutates_workspace=False,
            source="builtin:cognitive",
            risk_level="write",
        ),
        ToolSpec(
            name="update_belief",
            description="Record or refine a belief with explicit provenance tracking.",
            parameters={
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "statement": {"type": "string"},
                    "provenance": {"type": "string", "enum": _PROVENANCE_ENUM, "default": "self_inferred"},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.6},
                    "source_seq_ids": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["topic", "statement"],
            },
            handler=update_belief,
            mutates_workspace=False,
            source="builtin:cognitive",
            risk_level="write",
        ),
        ToolSpec(
            name="update_user_model",
            description="Record or update a fact about the user (self_inferred cannot overwrite user_stated).",
            parameters={
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "value": {"type": "string"},
                    "provenance": {"type": "string", "enum": _PROVENANCE_ENUM, "default": "self_inferred"},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.6},
                    "source_seq_ids": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["key", "value"],
            },
            handler=update_user_model,
            mutates_workspace=False,
            source="builtin:cognitive",
            risk_level="write",
        ),
        ToolSpec(
            name="message_user",
            description="Send a proactive message to the user (only exposed when Proactive Gate passes).",
            parameters={
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "Natural, concise message to send to the user."},
                    "thread_id": {"type": "string", "description": "Optional related open thread id."},
                },
                "required": ["content"],
            },
            handler=message_user,
            mutates_workspace=False,
            source="builtin:cognitive",
            risk_level="external",
        ),
    ]
