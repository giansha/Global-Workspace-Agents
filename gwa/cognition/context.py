"""Four-layer Source Monitoring context builders for System 1 and System 2."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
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
    PermissionApproval,
    UserFact,
)

if TYPE_CHECKING:
    from gwa.media.store import MediaStore

_ACTIVITY_TAG_RE = re.compile(r"<activity>\s*(.{1,4096}?)\s*</activity>", re.DOTALL)
_BRIEF_ARG_KEYS: tuple[str, ...] = (
    "query",
    "url",
    "path",
    "command",
    "purpose",
    "topic",
    "title",
    "action",
)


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


def _clean_inner_content(content: str) -> str:
    match = _ACTIVITY_TAG_RE.search(content)
    if not match:
        return content
    replacement = ""
    try:
        parsed = json.loads(match.group(1))
        if isinstance(parsed, dict):
            direction = str(parsed.get("direction", "")).strip()
            reason = str(parsed.get("reason", "")).strip()
            if direction and reason:
                replacement = f"{direction}（{reason}）"
            else:
                replacement = direction or reason
    except json.JSONDecodeError:
        replacement = ""
    cleaned = _ACTIVITY_TAG_RE.sub(replacement, content).strip()
    return cleaned or content


def _format_inner(entries: list[InnerEntry], is_zh: bool) -> str:
    if not entries:
        return "(暂无私有想法)" if is_zh else "(no recent private thoughts)"
    return "\n".join(
        f"- [{e.created_at}] ({e.kind}) {_truncate(_clean_inner_content(e.content), 240)}"
        for e in entries
    )


def _format_tool_args_brief(raw_args: str | dict[str, Any] | None, *, max_chars: int = 160) -> str:
    parsed: dict[str, Any] | None = None
    if isinstance(raw_args, dict):
        parsed = raw_args
    elif isinstance(raw_args, str) and raw_args.strip():
        try:
            loaded = json.loads(raw_args)
            if isinstance(loaded, dict):
                parsed = loaded
        except json.JSONDecodeError:
            return _truncate(raw_args, max_chars)
    if not parsed:
        return ""
    parts: list[str] = []
    for key in _BRIEF_ARG_KEYS:
        val = parsed.get(key)
        if val is None or val == "":
            continue
        rendered = str(val) if isinstance(val, (str, int, float, bool)) else json.dumps(val, ensure_ascii=False)
        parts.append(f"{key}={_truncate(rendered, 80)}")
    if not parts:
        for key, val in list(parsed.items())[:2]:
            if val is None or val == "":
                continue
            rendered = str(val) if isinstance(val, (str, int, float, bool)) else json.dumps(val, ensure_ascii=False)
            parts.append(f"{key}={_truncate(rendered, 60)}")
    return _truncate(", ".join(parts), max_chars) if parts else ""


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


def _format_actions_for_system1(entries: list[ActionEntry], is_zh: bool) -> str:
    if not entries:
        return "(暂无环境观测)" if is_zh else "(no recent observations)"
    auto_excerpt_ids = {a.seq_id for a in [e for e in entries if e.channel == "autonomous"][-3:]}
    recent_excerpt_ids = {a.seq_id for a in entries[-2:]}
    excerpt_ids = auto_excerpt_ids | recent_excerpt_ids

    lines: list[str] = []
    for a in entries:
        status = "ok" if a.success else "err"
        ch_label = ("后台" if a.channel == "autonomous" else "对话") if is_zh else (
            "bg" if a.channel == "autonomous" else "chat"
        )
        arg_brief = _format_tool_args_brief(a.args_json)
        arg_part = f" [{arg_brief}]" if arg_brief else ""
        lines.append(
            f"- [{a.created_at}] ({ch_label}) {a.tool_name}{arg_part} "
            f"({status}, novelty={a.novelty_score:.2f}): {_truncate(a.result_summary, 220)}"
        )
        if a.seq_id in excerpt_ids and a.result_raw:
            raw_excerpt = _truncate(a.result_raw, 360)
            summary_norm = " ".join(a.result_summary.split())
            if raw_excerpt and raw_excerpt != summary_norm:
                prefix = "  结果摘录: " if is_zh else "  Excerpt: "
                lines.append(f"{prefix}{raw_excerpt}")
    return "\n".join(lines)


def _format_live_activity(
    rounds: list[dict[str, Any]],
    in_flight_tool: dict[str, Any] | None,
    is_zh: bool,
) -> str:
    if not rounds and not in_flight_tool:
        return ""
    phase_zh = {
        "choosing": "选择探索方向",
        "planning": "规划下一步",
        "tool": "正在执行工具",
        "consolidating": "整理记忆",
        "finished": "已结束",
    }
    status_zh = {
        "running": "进行中",
        "completed": "已完成",
        "interrupted": "已中断",
        "consolidated": "已整理记忆",
        "failed": "失败",
    }
    lines: list[str] = []
    for rd in rounds[:3]:
        status = str(rd.get("status") or "")
        phase = str(rd.get("phase") or "")
        direction = str(rd.get("direction") or "").strip()
        reason = str(rd.get("reason") or "").strip()
        outcome = str(rd.get("outcome") or "").strip()
        tools = rd.get("tools") or []
        if is_zh:
            st_lbl = status_zh.get(status, status or "未知")
            ph_lbl = phase_zh.get(phase, phase)
            header = f"- [{st_lbl}" + (f" / {ph_lbl}" if status == "running" and ph_lbl else "") + "]"
            if direction:
                header += f" 方向：{direction}"
            elif status == "running":
                header += " 后台自主思考中"
            if reason:
                header += f"（原因：{_truncate(reason, 180)}）"
            if outcome and status != "running":
                header += f" -> {outcome}"
        else:
            header = f"- [{status}" + (f" / {phase}" if status == "running" and phase else "") + "]"
            if direction:
                header += f" direction: {direction}"
            elif status == "running":
                header += " autonomous thinking in progress"
            if reason:
                header += f" (reason: {_truncate(reason, 180)})"
            if outcome and status != "running":
                header += f" -> {outcome}"
        lines.append(header)

        for tool in tools[-4:]:
            if not isinstance(tool, dict):
                continue
            tname = str(tool.get("name") or "")
            tstatus = str(tool.get("status") or "")
            tsummary = str(tool.get("summary") or "").strip()
            if tstatus == "running" and in_flight_tool and in_flight_tool.get("name") == tname:
                args_str = _format_tool_args_brief(in_flight_tool.get("arguments"))
                if args_str:
                    tsummary = f"{args_str}" + (f" | {tsummary}" if tsummary else "")
            if is_zh:
                tst = {"running": "执行中", "completed": "已完成", "failed": "失败", "interrupted": "已中断"}.get(
                    tstatus, tstatus
                )
            else:
                tst = tstatus
            lines.append(f"  * {tname} ({tst})" + (f": {_truncate(tsummary, 200)}" if tsummary else ""))

    if in_flight_tool and not any(str(r.get("status") or "") == "running" for r in rounds):
        tname = str(in_flight_tool.get("name") or "")
        args_str = _format_tool_args_brief(in_flight_tool.get("arguments"))
        if is_zh:
            lines.append(f"- [进行中] 正在执行后台工具 {tname}" + (f" ({args_str})" if args_str else ""))
        else:
            lines.append(f"- [running] executing background tool {tname}" + (f" ({args_str})" if args_str else ""))
    return "\n".join(lines)


def _format_pending_approvals(approvals: list[PermissionApproval], is_zh: bool) -> str:
    if not approvals:
        return ""
    lines: list[str] = []
    for apr in approvals[:5]:
        arg_brief = _format_tool_args_brief(apr.args_json)
        reason = _truncate(apr.reason, 180) if apr.reason else ""
        if is_zh:
            ch = "自主后台" if apr.channel == "autonomous" else "对话"
            line = f"- [{ch}] {apr.tool_name}" + (f" ({arg_brief})" if arg_brief else "")
            if reason:
                line += f" — 意图/原因：{reason}"
        else:
            line = f"- [{apr.channel}] {apr.tool_name}" + (f" ({arg_brief})" if arg_brief else "")
            if reason:
                line += f" — intent/reason: {reason}"
        lines.append(line)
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
    live_activity: list[dict[str, Any]] | None = None,
    in_flight_tool: dict[str, Any] | None = None,
) -> list[dict]:
    """Build native multi-turn System 1 chat messages with strict Source Monitoring.

    Private background thoughts, live System 2 activity, pending approvals,
    observations, memories, beliefs, and user facts are isolated strictly inside
    ``<private_mind_snapshot>`` in the ``system`` message. Subsequent turns
    contain ONLY real ``dialogue`` entries.
    """
    current = _utc_now(now)
    is_zh = _is_zh(language)
    labels = get_cold_start_pack(language).provenance_labels

    threads = store.list_threads("active")[:5]
    inner = store.get_recent_inner(limit=6)

    # Preserve recent autonomous observations even when chat tools are used frequently.
    auto_actions = store.get_recent_actions(limit=6, channel="autonomous")
    all_actions = store.get_recent_actions(limit=4)
    merged_by_seq: dict[int, ActionEntry] = {a.seq_id: a for a in auto_actions}
    for a in all_actions:
        merged_by_seq[a.seq_id] = a
    actions = [merged_by_seq[k] for k in sorted(merged_by_seq)][-8:]

    activity_rounds = (
        live_activity if live_activity is not None else store.recent_activity_rounds(limit=2)
    )
    pending_approvals = store.list_approvals(status="pending")
    beliefs = store.list_beliefs(limit=15)
    user_facts = store.list_user_facts(limit=15)
    dialogue = store.get_recent_dialogue(limit=dialogue_limit)

    if is_zh:
        notice = (
            "注意：<private_mind_snapshot> 仅存在于你的脑海中，用户完全看不到，也从未读过；"
            "只有下方对话历史中的内容才是你们真正交流过的。\n"
            "对话原则：优先基于已知信息自然、快速地直接回话；如果用户问起你刚才或此刻后台在做什么、"
            "查到了什么、或者为什么弹出审批，直接结合下方实时后台状态与观测摘录如实回答；"
            "不要在用户等待回复时运行耗时安装或重型命令（如 pip/rustup/nohup）。"
            "若聊到值得后续深入查证或实验的方向，可用 manage_thread 记为线索，留给后台自主时间去探索。"
        )
        time_label = "当前时间 (UTC)"
        activity_hdr = "后台自主探索实时状态（含正在进行与最近轮次）："
        approvals_hdr = "当前等待用户审批的工具调用："
        threads_hdr = "近期关注线索："
        inner_hdr = "近期私有内心想法（未对用户说过）："
        actions_hdr = "近期环境/工具观测（含结果摘录）："
        mem_hdr = "相关长期记忆："
        knowledge_hdr = "观点与用户画像："
    else:
        notice = (
            "IMPORTANT: <private_mind_snapshot> exists ONLY in your private mind. "
            "The user cannot see it and has never read it; ONLY the conversation turns "
            "below have actually been exchanged with the user.\n"
            "Conversation pacing: reply naturally and promptly from what you already know; "
            "if the user asks what you are doing in the background right now, what you just found, "
            "or why an approval card popped up, answer directly from the live background status and "
            "observation excerpts below. Avoid slow installs or heavy shell commands (pip/rustup/nohup) "
            "while the user is waiting; use manage_thread to queue deeper experiments."
        )
        time_label = "Current Time (UTC)"
        activity_hdr = "Live & Recent Background Activity:"
        approvals_hdr = "Pending Tool Approvals Waiting for User:"
        threads_hdr = "Active Threads:"
        inner_hdr = "Recent Private Thoughts (never said to the user):"
        actions_hdr = "Recent Tool/Environment Observations (with excerpts):"
        mem_hdr = "Recalled Long-Term Memories:"
        knowledge_hdr = "Beliefs and User Model:"

    snapshot_parts: list[str] = [
        "<private_mind_snapshot>",
        notice,
        f"{time_label}: {current.isoformat()}",
    ]

    activity_text = _format_live_activity(activity_rounds, in_flight_tool, is_zh)
    if activity_text:
        snapshot_parts.extend(["", activity_hdr, activity_text])

    approvals_text = _format_pending_approvals(pending_approvals, is_zh)
    if approvals_text:
        snapshot_parts.extend(["", approvals_hdr, approvals_text])

    snapshot_parts.extend(
        [
            "",
            threads_hdr,
            _format_threads(threads, is_zh),
            "",
            inner_hdr,
            _format_inner(inner, is_zh),
            "",
            actions_hdr,
            _format_actions_for_system1(actions, is_zh),
            "",
            mem_hdr,
            _format_recalled(recalled, labels, is_zh),
            "",
            knowledge_hdr,
            _format_beliefs_and_user_model(beliefs, user_facts, labels, is_zh),
            "</private_mind_snapshot>",
        ]
    )
    snapshot_block = "\n".join(snapshot_parts)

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
