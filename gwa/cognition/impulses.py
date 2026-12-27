"""Parallel heterogeneous impulse modules competing for Global Workspace ignition."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Literal

from gwa.cognition.consolidation import _clamp01, _parse_json_object
from gwa.cognition.drives import ProactiveGateStatus
from gwa.llm.client import LLMClient
from gwa.storage.models import DriveState

ImpulseModule = Literal["explorer", "synthesizer", "social"]

_MODULE_ORDER: dict[str, int] = {
    "explorer": 0,
    "synthesizer": 1,
    "social": 2,
}


@dataclass
class Impulse:
    """Candidate action urge proposed by a lightweight subconscious module."""

    module: ImpulseModule
    urge_score: float
    proposal: str
    target_thread_id: str | None = None
    grounding_ref: str = ""


def _build_module_prompt(
    module: ImpulseModule,
    workspace_snapshot: str,
    drives: DriveState,
    language: str,
) -> list[dict[str, str]]:
    is_zh = language.lower().startswith("zh")
    drive_summary = (
        f"curiosity={drives.curiosity:.2f}, boredom={drives.boredom:.2f}, "
        f"social_urge={drives.social_urge:.2f}, "
        f"consolidation_pressure={drives.consolidation_pressure:.2f}, "
        f"unanswered_proactive={drives.unanswered_proactive}, "
        f"consecutive_low_novelty_cycles={drives.consecutive_low_novelty_cycles}"
    )

    if is_zh:
        role_focus = {
            "explorer": (
                "你是 Explorer 冲动模块。仅关注 open_threads、近期 action_log 外部观测、"
                "curiosity 和 boredom。提出一条具体、可验证的下一步外部探索或实验动作"
                "（如 web_search、web_fetch、run_shell 或读写沙箱脚本）。"
                "若 boredom 较高或某线索停滞，请建议新方向或切换到更有信息量的目标。"
                "不要自我表演或空谈哲学。"
            ),
            "synthesizer": (
                "你是 Synthesizer 冲动模块。仅关注近期工具观测、beliefs 与工作区笔记。"
                "判断当前是否适合把已获得的事实沉淀到 workspace/notes/、更新观点，"
                "或者把已经达到步数上限/得出结论的线索标记 resolved 或 parked。"
                "若暂无新事实需要整理，请给出较低 urge_score（如 0.1~0.3）。"
            ),
            "social": (
                "你是 Social 冲动模块。当前主动搭话门控已开放，你负责判断此刻是否适合自然地向用户打开话匣子。"
                "关注近期真实外部发现、刚完成的实验/笔记与 user_model。"
                "以下两种情况都值得给出较高的 urge_score（0.70~0.95）并提议一句自然、具体的开场白："
                "1) 发现或验证了与用户已有兴趣相关的新内容；"
                "2) 尚未与用户聊过天（初次破冰），但刚才已经做出了有意思的具体发现或小实验，"
                "且 social_urge 较高，适合像真人一样随口抛一个具体见闻或好奇的问题开启交流。"
                "只有在完全没有具体发现、只是空泛寒暄时，才返回 urge_score: 0.0 和空 proposal。"
            ),
        }[module]
        output_spec = (
            "仅输出一个 JSON 对象，不要包含任何额外说明或 Markdown：\n"
            '{"urge_score": 0.0, "proposal": "简短具体建议", '
            '"target_thread_id": null, "grounding_ref": "所依据的线索或观测摘要"}'
        )
    else:
        role_focus = {
            "explorer": (
                "You are the Explorer impulse module. Focus strictly on open_threads, recent action_log "
                "observations, curiosity, and boredom. Propose one concrete, verifiable next external "
                "exploration or sandbox step (web_search, web_fetch, run_shell, or experiment script). "
                "If boredom is high or a thread is stalling, propose a fresh angle. No theatrical roleplay."
            ),
            "synthesizer": (
                "You are the Synthesizer impulse module. Focus strictly on recent observations, beliefs, "
                "and workspace notes. Propose distilling verified findings into workspace/notes/, updating "
                "beliefs, or resolving/parking stalled or completed threads. "
                "If nothing new warrants synthesis, return a low urge_score (e.g., 0.1-0.3)."
            ),
            "social": (
                "You are the Social impulse module. The proactive gate is currently open; decide whether "
                "now is a good moment to naturally open a conversation with the user. "
                "Give a strong urge_score (0.70-0.95) with a concise, natural opener when either: "
                "(1) a concrete finding connects to user_model, OR (2) there is no prior dialogue yet "
                "(first contact) and social_urge is high with an intriguing concrete discovery or experiment "
                "worth sharing casually. Return urge_score: 0.0 only when there is nothing concrete to share."
            ),
        }[module]
        output_spec = (
            "Return ONLY a single JSON object with no extra prose or markdown:\n"
            '{"urge_score": 0.0, "proposal": "short concrete proposal", '
            '"target_thread_id": null, "grounding_ref": "thread or observation reference"}'
        )

    user_content = (
        f"<drives>{drive_summary}</drives>\n\n"
        f"{workspace_snapshot}"
    )
    return [
        {"role": "system", "content": f"{role_focus}\n{output_spec}"},
        {"role": "user", "content": user_content},
    ]


def _parse_impulse(module: ImpulseModule, raw: str) -> Impulse:
    data = _parse_json_object(raw)
    if data is None:
        return Impulse(
            module=module,
            urge_score=0.0,
            proposal="",
            target_thread_id=None,
            grounding_ref="",
        )

    urge_score = _clamp01(data.get("urge_score"), default=0.0)
    proposal = str(data.get("proposal") or "").strip()

    raw_tid = data.get("target_thread_id")
    if isinstance(raw_tid, str):
        target_thread_id: str | None = raw_tid.strip() or None
    else:
        target_thread_id = None

    grounding_ref = str(data.get("grounding_ref") or "").strip()
    return Impulse(
        module=module,
        urge_score=urge_score,
        proposal=proposal,
        target_thread_id=target_thread_id,
        grounding_ref=grounding_ref,
    )


class ImpulseCompetition:
    """Runs lightweight parallel impulse proposals using the fast model tier."""

    def __init__(self, llm: LLMClient) -> None:
        self.llm = llm

    async def _propose(
        self,
        module: ImpulseModule,
        workspace_snapshot: str,
        drives: DriveState,
        language: str,
    ) -> Impulse:
        messages = _build_module_prompt(module, workspace_snapshot, drives, language)
        try:
            resp = await self.llm.chat(
                messages,
                tier="fast",
                thinking_mode="off",
                temperature=0.4,
                max_tokens=300,
                trace_tag=f"impulse_{module}",
            )
            return _parse_impulse(module, resp.content)
        except Exception:
            return Impulse(
                module=module,
                urge_score=0.0,
                proposal="",
                target_thread_id=None,
                grounding_ref="",
            )

    async def gather(
        self,
        workspace_snapshot: str,
        drives: DriveState,
        gate: ProactiveGateStatus,
        language: str,
    ) -> list[Impulse]:
        """Gather Explorer and Synthesizer impulses in parallel, plus Social only if gate allows."""
        modules: list[ImpulseModule] = ["explorer", "synthesizer"]
        if gate.allowed is True:
            modules.append("social")

        results = await asyncio.gather(
            *(
                self._propose(module, workspace_snapshot, drives, language)
                for module in modules
            )
        )
        return sorted(
            results,
            key=lambda imp: (-imp.urge_score, _MODULE_ORDER.get(imp.module, 99)),
        )
