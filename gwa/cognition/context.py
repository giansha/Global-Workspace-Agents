"""Four-layer Source Monitoring context builders for System 1 and System 2."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from gwa.bootstrap import get_cold_start_pack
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

if TYPE_CHECKING:
    from gwa.media.store import MediaStore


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


def _is_zh(language: str) -> bool:
    return not language.strip().lower().startswith("en")


def _truncate(text: str, max_chars: int = 240) -> str:
    compact = " ".join(text.split())
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 3] + "..."


def _format_duration(seconds: float | None, is_zh: bool) -> str:
    if seconds is None:
        return "暂无记录" if is_zh else "never"
    sec = max(0.0, seconds)
    if sec < 60:
        return f"{int(sec)}秒" if is_zh else f"{int(sec)}s"
    if sec < 3600:
        mins = int(sec // 60)
        return f"{mins}分钟" if is_zh else f"{mins}m"
    if sec < 86400:
        hours = sec / 3600.0
        return f"{hours:.1f}小时" if is_zh else f"{hours:.1f}h"
    days = sec / 86400.0
    return f"{days:.1f}天" if is_zh else f"{days:.1f}d"


def _provenance_tag(provenance: str, labels: dict[str, str]) -> str:
    return f"[{labels.get(provenance, provenance)}]"


def _format_threads(threads: list[OpenThread], is_zh: bool) -> str:
    if not threads:
        return "(暂无活跃线索)" if is_zh else "(no active threads)"
    lines: list[str] = []
    for t in threads:
        warn = ""
        if t.steps_taken >= t.max_steps:
            warn = (
                " [已达max_steps，请总结并标记resolved/parked]"
                if is_zh
                else " [reached max_steps: summarize and mark resolved/parked]"
            )
        lines.append(
            f"- {t.id} | {t.title} (origin={t.origin}, salience={t.salience:.2f}, "
            f"steps={t.steps_taken}/{t.max_steps}){warn}: {_truncate(t.question, 180)}"
        )
    return "\n".join(lines)


def _format_inner(entries: list[InnerEntry], is_zh: bool) -> str:
    if not entries:
        return "(暂无私有想法)" if is_zh else "(no recent private thoughts)"
    return "\n".join(
        f"- [{e.created_at}] ({e.kind}) {_truncate(e.content, 220)}" for e in entries
    )


def _format_actions(entries: list[ActionEntry], is_zh: bool) -> str:
    if not entries:
        return "(暂无环境观测)" if is_zh else "(no recent observations)"
    lines: list[str] = []
    for a in entries:
        status = "ok" if a.success else "err"
        lines.append(
            f"- [{a.created_at}] {a.tool_name} ({status}, novelty={a.novelty_score:.2f}): "
            f"{_truncate(a.result_summary, 220)}"
        )
    return "\n".join(lines)


def _format_beliefs_and_user_model(
    beliefs: list[Belief],
    user_facts: list[UserFact],
    labels: dict[str, str],
    is_zh: bool,
) -> str:
    lines: list[str] = []
    if user_facts:
        lines.append("User Model:" if not is_zh else "用户画像：")
        for f in user_facts:
            tag = _provenance_tag(f.provenance, labels)
            lines.append(f"- {tag} {f.key}: {_truncate(f.value, 160)} (conf={f.confidence:.2f})")
    if beliefs:
        lines.append("Beliefs:" if not is_zh else "已有观点：")
        for b in beliefs:
            tag = _provenance_tag(b.provenance, labels)
            lines.append(
                f"- {tag} {b.topic}: {_truncate(b.statement, 180)} (conf={b.confidence:.2f})"
            )
    if not lines:
        return "(暂无记录)" if is_zh else "(none yet)"
    return "\n".join(lines)


def _format_recalled(recalled: list[Episode], labels: dict[str, str], is_zh: bool) -> str:
    if not recalled:
        return "(无相关长期记忆)" if is_zh else "(no recalled memories)"
    lines: list[str] = []
    for ep in recalled:
        tag = _provenance_tag(ep.provenance, labels)
        score_part = f", score={ep.score:.2f}" if ep.score is not None else ""
        lines.append(
            f"- {tag} {_truncate(ep.summary, 220)} (conf={ep.confidence:.2f}{score_part})"
        )
    return "\n".join(lines)


def _format_dialogue_for_system2(entries: list[DialogueEntry], is_zh: bool) -> str:
    if not entries:
        return "(暂无对话)" if is_zh else "(no dialogue yet)"
    lines: list[str] = []
    for d in entries:
        if d.role == "user":
            speaker = "[USER]"
        elif d.origin == "proactive_outreach":
            speaker = "[YOU_SPOKE_TO_USER (proactive)]"
        else:
            speaker = "[YOU_SPOKE_TO_USER]"
        lines.append(f"- [{d.created_at}] {speaker} {_truncate(d.content, 260)}")
    return "\n".join(lines)


def build_system1_messages(
    self_md: str,
    store: StateStore,
    recalled: list[Episode],
    language: str,
    now: datetime | None = None,
    *,
    dialogue_limit: int = 20,
    skill_catalog: str = "",
    media_store: MediaStore | None = None,
    vision_enabled: bool = True,
    max_vision_images: int = 3,
) -> list[dict]:
    """Build native multi-turn System 1 chat messages with strict Source Monitoring.

    Private background thoughts, observations, memories, beliefs, and user facts
    are isolated strictly inside ``<private_mind_snapshot>`` in the ``system``
    message. Subsequent turns contain ONLY real ``dialogue`` entries.
    """
    current = _utc_now(now)
    is_zh = _is_zh(language)
    labels = get_cold_start_pack(language).provenance_labels

    threads = store.list_threads("active")[:5]
    inner = store.get_recent_inner(limit=5)
    actions = store.get_recent_actions(limit=5)
    beliefs = store.list_beliefs(limit=15)
    user_facts = store.list_user_facts(limit=15)
    dialogue = store.get_recent_dialogue(limit=dialogue_limit)

    if is_zh:
        notice = (
            "注意：<private_mind_snapshot> 仅存在于你的脑海中，用户完全看不到，也从未读过；"
            "只有下方对话历史中的内容才是你们真正交流过的。\n"
            "对话原则：优先基于已知信息自然、快速地直接回话；不要在用户等待回复时运行耗时安装或重型命令"
            "（如 pip/rustup/nohup）。若聊到值得后续深入查证或实验的方向，可用 manage_thread 记为线索，"
            "留给后台自主时间去探索。"
        )
        time_label = "当前时间 (UTC)"
        threads_hdr = "近期关注线索："
        inner_hdr = "近期私有内心想法（未对用户说过）："
        actions_hdr = "近期环境/工具观测："
        mem_hdr = "相关长期记忆："
        knowledge_hdr = "观点与用户画像："
    else:
        notice = (
            "IMPORTANT: <private_mind_snapshot> exists ONLY in your private mind. "
            "The user cannot see it and has never read it; ONLY the conversation turns "
            "below have actually been exchanged with the user.\n"
            "Conversation pacing: reply naturally and promptly from what you already know; "
            "avoid slow installs or heavy shell commands (pip/rustup/nohup) while the user is waiting. "
            "Use manage_thread to queue deeper experiments for background exploration."
        )
        time_label = "Current Time (UTC)"
        threads_hdr = "Active Threads:"
        inner_hdr = "Recent Private Thoughts (never said to the user):"
        actions_hdr = "Recent Tool/Environment Observations:"
        mem_hdr = "Recalled Long-Term Memories:"
        knowledge_hdr = "Beliefs and User Model:"

    snapshot_block = "\n".join(
        [
            "<private_mind_snapshot>",
            notice,
            f"{time_label}: {current.isoformat()}",
            "",
            threads_hdr,
            _format_threads(threads, is_zh),
            "",
            inner_hdr,
            _format_inner(inner, is_zh),
            "",
            actions_hdr,
            _format_actions(actions, is_zh),
            "",
            mem_hdr,
            _format_recalled(recalled, labels, is_zh),
            "",
            knowledge_hdr,
            _format_beliefs_and_user_model(beliefs, user_facts, labels, is_zh),
            "</private_mind_snapshot>",
        ]
    )

    sections: list[str] = []
    if self_md.strip():
        sections.append(self_md.strip())
    sections.append(snapshot_block)
    if skill_catalog.strip():
        sections.append(f"<available_skills>\n{skill_catalog.strip()}\n</available_skills>")
    system_content = "\n\n".join(sections)

    image_positions: list[tuple[int, int]] = []
    for entry_idx, entry in enumerate(dialogue):
        if entry.role != "user" or not entry.attachments:
            continue
        for att_idx, att in enumerate(entry.attachments):
            if isinstance(att, dict) and att.get("kind") == "image" and att.get("id"):
                image_positions.append((entry_idx, att_idx))

    if vision_enabled and media_store is not None and max_vision_images > 0:
        active_images: set[tuple[int, int]] = set(image_positions[-max_vision_images:])
    else:
        active_images = set()

    messages: list[dict] = [{"role": "system", "content": system_content}]
    for entry_idx, entry in enumerate(dialogue):
        if entry.role != "user" or not entry.attachments:
            messages.append({"role": entry.role, "content": entry.content})
            continue

        image_parts: list[dict[str, Any]] = []
        placeholders: list[str] = []
        for att_idx, att in enumerate(entry.attachments):
            if not isinstance(att, dict) or att.get("kind") != "image":
                continue
            att_id = str(att.get("id") or "unknown")
            if (entry_idx, att_idx) in active_images and media_store is not None:
                data_uri = media_store.to_data_uri(att_id)
                if data_uri:
                    image_parts.append(
                        {"type": "image_url", "image_url": {"url": data_uri}}
                    )
                    continue
            placeholders.append(f"[attached image: {att_id}]")

        text_pieces = [p for p in (entry.content, *placeholders) if p]
        if image_parts:
            content_parts: list[dict[str, Any]] = []
            if text_pieces:
                content_parts.append({"type": "text", "text": "\n".join(text_pieces)})
            content_parts.extend(image_parts)
            messages.append({"role": entry.role, "content": content_parts})
        elif placeholders:
            messages.append({"role": entry.role, "content": "\n".join(text_pieces)})
        else:
            messages.append({"role": entry.role, "content": entry.content})
    return messages


def build_system2_snapshot(
    self_md: str,
    store: StateStore,
    recalled: list[Episode],
    drives: DriveState,
    language: str,
    now: datetime | None = None,
    *,
    skill_catalog: str = "",
) -> str:
    """Build the structured System 2 ``<workspace_snapshot>`` with zero fake user turns."""
    current = _utc_now(now)
    is_zh = _is_zh(language)
    labels = get_cold_start_pack(language).provenance_labels

    last_user_dt = _parse_iso(drives.last_user_interaction_at)
    last_proactive_dt = _parse_iso(drives.last_proactive_at)
    since_user = (current - last_user_dt).total_seconds() if last_user_dt else None
    since_proactive = (current - last_proactive_dt).total_seconds() if last_proactive_dt else None

    dialogue = store.get_recent_dialogue(limit=12)
    inner = store.get_recent_inner(limit=8)
    actions = store.get_recent_actions(limit=8)
    threads = store.list_threads("active")
    beliefs = store.list_beliefs(limit=20)
    user_facts = store.list_user_facts(limit=20)

    if is_zh:
        thought_note = "（仅你可见，未对用户说过）"
        dialogue_note = "（仅真实双方对话；只有调用 message_user 工具才会真正发送给用户）"
        clock_lines = [
            f"- 当前时间 (UTC): {current.isoformat()}",
            f"- 距上次用户发言: {_format_duration(since_user, True)}",
            f"- 距上次主动发言: {_format_duration(since_proactive, True)}",
            f"- 未获回复的主动消息计数: {drives.unanswered_proactive}",
        ]
    else:
        thought_note = "(visible only to you, never said to the user)"
        dialogue_note = "(actual exchanged dialogue only; ordinary text never reaches the user—only message_user does)"
        clock_lines = [
            f"- Current Time (UTC): {current.isoformat()}",
            f"- Time since last user message: {_format_duration(since_user, False)}",
            f"- Time since last proactive message: {_format_duration(since_proactive, False)}",
            f"- Unanswered proactive messages: {drives.unanswered_proactive}",
        ]

    drive_lines = [
        f"- curiosity: {drives.curiosity:.2f}",
        f"- boredom: {drives.boredom:.2f}",
        f"- social_urge: {drives.social_urge:.2f}",
        f"- consolidation_pressure: {drives.consolidation_pressure:.2f}",
        f"- consecutive_low_novelty_cycles: {drives.consecutive_low_novelty_cycles}",
        f"- unanswered_proactive: {drives.unanswered_proactive}",
    ]

    workspace_sections = [
        "<workspace_snapshot>",
        "<clock_and_silence>",
        *clock_lines,
        "</clock_and_silence>",
        "",
        "<dialogue_with_user>",
        dialogue_note,
        _format_dialogue_for_system2(dialogue, is_zh),
        "</dialogue_with_user>",
        "",
        "<your_private_thoughts>",
        thought_note,
        _format_inner(inner, is_zh),
        "</your_private_thoughts>",
        "",
        "<recent_observations>",
        _format_actions(actions, is_zh),
        "</recent_observations>",
        "",
        "<open_threads>",
        _format_threads(threads, is_zh),
        "</open_threads>",
        "",
        "<drives>",
        *drive_lines,
        "</drives>",
        "",
        "<beliefs_and_user_model>",
        _format_beliefs_and_user_model(beliefs, user_facts, labels, is_zh),
        "</beliefs_and_user_model>",
        "",
        "<recalled_memories>",
        _format_recalled(recalled, labels, is_zh),
        "</recalled_memories>",
    ]
    if skill_catalog.strip():
        workspace_sections.extend(
            [
                "",
                "<available_skills>",
                skill_catalog.strip(),
                "</available_skills>",
            ]
        )
    workspace_sections.append("</workspace_snapshot>")
    snapshot = "\n".join(workspace_sections)

    if self_md.strip():
        return f"{self_md.strip()}\n\n{snapshot}"
    return snapshot
