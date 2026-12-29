import type { ActivityRound, ActivityTool } from "../shared/activity";
import type { DesktopSnapshot } from "../shared/types";

const ROUND_STATUS: Record<ActivityRound["status"], string> = {
  running: "进行中", completed: "已完成", failed: "失败", interrupted: "已中断",
  consolidated: "记忆已整理", legacy: "早期记录",
};
const TOOL_STATUS: Record<ActivityTool["status"], string> = {
  running: "执行中", completed: "执行完成", failed: "执行失败", interrupted: "执行中断",
};
const OUTCOMES: Record<string, string> = {
  user_intervened: "收到新消息，结束本轮",
  cancelled: "后台周期被取消",
  daemon_stopped: "守护进程在本轮结束前停止",
  engine_error: "后台周期执行失败",
  shared_message: "已发出主动消息",
  no_action: "本轮没有执行工具",
  historical_timestamp_only: "旧版本仅保存了本轮的开始时间",
};
const TOOL_NAMES: Record<string, string> = {
  web_search: "搜索资料", web_fetch: "阅读来源", run_shell: "运行命令",
  list_files: "清点工作区", read_file: "读取文件", write_file: "写入笔记",
  manage_thread: "更新探索线索", update_belief: "更新观点", update_user_model: "整理用户记忆",
  message_user: "发送主动消息",
};
const LOCAL_TIME = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const LOCAL_DATE = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric" });

function clock(iso: string | null, includeDate = false): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (!Number.isFinite(date.getTime())) return "";
  const day = includeDate && date.toDateString() !== new Date().toDateString() ? LOCAL_DATE.format(date) + " " : "";
  return day + LOCAL_TIME.format(date);
}

function elapsed(iso: string): string {
  const seconds = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1000));
  if (!Number.isFinite(seconds)) return "";
  return String(Math.floor(seconds / 60)).padStart(2, "0") + ":" + String(seconds % 60).padStart(2, "0");
}

function toolName(tool: ActivityTool): string {
  return TOOL_NAMES[tool.name] ?? tool.name;
}

function roundTitle(round: ActivityRound): string {
  return round.direction || (round.status === "consolidated" ? "整理近期记忆" : "后台探索");
}

function phaseLabel(round: ActivityRound): string {
  if (round.phase === "consolidating") return "正在整理记忆";
  if (round.phase === "tool") {
    const tool = round.tools.at(-1);
    return tool ? "正在" + toolName(tool) : "正在执行工具";
  }
  return round.phase === "choosing" ? "正在比较探索方向" : "正在决定下一步";
}

function element<T extends HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

function text(node: Element, value: string): void {
  if (node.textContent !== value) node.textContent = value;
}

interface Row {
  id: string;
  status: ActivityRound["status"] | ActivityTool["status"];
  title: string;
  summary: string;
  time: string;
  detail: string;
}

function renderRows(container: HTMLElement, rows: Row[]): void {
  const template = element<HTMLTemplateElement>("activity-row-template");
  const old = new Map([...container.children].map((item) =>
    [(item as HTMLElement).dataset.itemId, item as HTMLDetailsElement] as const,
  ));
  rows.forEach((row, index) => {
    const card = old.get(row.id) ?? (template.content.firstElementChild!.cloneNode(true) as HTMLDetailsElement);
    old.delete(row.id);
    card.dataset.itemId = row.id;
    card.dataset.status = row.status;
    const crown = { running: "…", failed: "!", interrupted: "–", legacy: "·" } as Record<string, string>;
    text(card.querySelector(".activity-glyph")!, crown[row.status] ?? "✓");
    text(card.querySelector("strong")!, row.title);
    text(card.querySelector(".activity-row-copy > span")!, row.summary);
    text(card.querySelector("time")!, row.time);
    text(card.querySelector("p")!, row.detail);
    if (container.children[index] !== card) container.insertBefore(card, container.children[index] ?? null);
  });
  for (const card of old.values()) card.remove();
}

function historyRow(round: ActivityRound): Row {
  const outcome = OUTCOMES[round.outcome];
  const steps = round.tools.map((tool) => toolName(tool) + " · " + (tool.summary || TOOL_STATUS[tool.status]));
  const details = [
    round.reason && "选择依据 · " + round.reason,
    outcome,
    ...steps,
  ].filter(Boolean);
  return {
    id: round.id,
    status: round.status,
    title: roundTitle(round),
    summary: [ROUND_STATUS[round.status], outcome || steps.at(-1)].filter(Boolean).join(" · "),
    time: clock(round.started_at, true),
    detail: details.join("\n") || "本轮没有记录选题依据或工具结果。",
  };
}

export class ActivityPanel {
  readonly section = element("popover-activity");
  private readonly deck = element("activity-deck");
  private readonly peek = element<HTMLButtonElement>("activity-peek");
  private readonly content = element("activity-content");
  private readonly reason = element<HTMLDetailsElement>("activity-reason");
  private readonly scroll = element("activity-scroll");
  private readonly history = element("activity-history");
  private readonly tools = element("activity-tools");
  private readonly jump = element<HTMLButtonElement>("activity-jump");
  private readonly fold = element<HTMLButtonElement>("activity-fold");
  private expanded = false;
  private activeRoundId: string | null = null;
  private clockTimer: number | null = null;
  private clockStartedAt: string | null = null;

  constructor(resize: () => void) {
    this.peek.addEventListener("click", () => {
      this.setExpanded(true);
      this.fold.focus({ preventScroll: true });
      resize();
    });
    this.fold.addEventListener("click", () => {
      this.setExpanded(false);
      this.peek.focus({ preventScroll: true });
      resize();
    });
    this.scroll.addEventListener("scroll", () => {
      this.jump.hidden = !this.expanded || this.scroll.scrollTop < 24;
    });
    this.jump.addEventListener("click", () => {
      this.scroll.scrollTop = 0;
      this.fold.focus({ preventScroll: true });
    });
  }

  hide(): void {
    this.section.classList.add("hidden");
    this.setClock(null);
  }

  focus(): void {
    (this.expanded ? this.fold : this.peek).focus({ preventScroll: true });
  }

  render(snapshot: DesktopSnapshot): void {
    this.section.classList.remove("hidden");
    const feed = snapshot.activity;
    const active = feed.rounds.find((round) => round.status === "running");
    const recent = feed.rounds.filter((round) => round.status !== "running");
    const latest = recent[0];
    const next = snapshot.online && !snapshot.ui.sleeping && !feed.sleeping && !feed.paused &&
      feed.next_wakeup_at && Date.parse(feed.next_wakeup_at) > Date.now() ? clock(feed.next_wakeup_at) : "";
    const status = !snapshot.online ? "守护进程离线"
      : feed.availability === "unsupported" ? "当前守护进程不支持活动页"
        : active ? phaseLabel(active)
          : feed.availability === "pending" ? "正在读取活动"
            : snapshot.ui.sleeping || feed.sleeping ? "休眠中"
              : feed.paused ? "调度已暂停" : "等待下一轮";
    const liveTitle = active
      ? active.direction || (active.phase === "consolidating" ? "整理近期记忆" : "自主探索")
      : latest ? "最近一轮 · " + roundTitle(latest) : "尚无后台活动";
    const tool = active?.tools.at(-1);
    const preview = tool
      ? tool.summary || toolName(tool) + " · " + TOOL_STATUS[tool.status]
      : active?.reason || (latest ? historyRow(latest).summary : "");
    text(element("activity-peek-status"), status);
    text(element("activity-live-status"), status);
    text(element("activity-peek-title"), liveTitle);
    text(element("activity-live-title"), liveTitle);
    text(element("activity-peek-summary"), preview);
    text(element("activity-peek-count"), recent.length ? "展开 · 最近 " + recent.length + " 轮 ›" : "展开活动 ›");

    const roundId = active?.id ?? null;
    if (this.activeRoundId !== roundId) this.reason.open = false;
    this.activeRoundId = roundId;
    this.reason.hidden = !active;
    text(element("activity-reason-text"), active?.reason || "本轮暂未提供选题依据。");
    if (active && snapshot.online) {
      this.setClock(active.started_at);
    } else {
      this.setClock(null);
      const timestamp = next ? "预计 " + next : clock(active?.started_at ?? latest?.started_at ?? null);
      text(element("activity-peek-time"), timestamp);
      text(element("activity-live-time"), timestamp);
    }

    const scrollTop = this.scroll.scrollTop;
    const viewport = this.scroll.getBoundingClientRect();
    const anchor = scrollTop > 20 ? [...this.history.children].find((card) => {
      const bounds = card.getBoundingClientRect();
      return bounds.bottom > viewport.top && bounds.top < viewport.bottom;
    }) : undefined;
    const before = anchor?.getBoundingClientRect().top ?? 0;
    renderRows(this.tools, active ? active.tools.map((item) => ({
      id: active.id + "-" + item.id,
      title: toolName(item),
      summary: item.summary || TOOL_STATUS[item.status],
      status: item.status,
      time: clock(item.started_at),
      detail: item.name + (item.summary ? "\n" + item.summary : "\n" + TOOL_STATUS[item.status]),
    })) : []);
    renderRows(this.history, recent.map(historyRow));
    const noHistory = element("activity-empty");
    noHistory.hidden = recent.length > 0;
    text(noHistory, feed.availability === "ready" ? "还没有已结束的后台轮次。" : status + "。");
    if (anchor?.isConnected) this.scroll.scrollTop += anchor.getBoundingClientRect().top - before;
    else this.scroll.scrollTop = scrollTop;
  }

  private setExpanded(expanded: boolean): void {
    this.expanded = expanded;
    this.peek.setAttribute("aria-expanded", String(expanded));
    this.deck.hidden = expanded;
    this.content.hidden = !expanded;
    this.fold.hidden = !expanded;
    this.jump.hidden = !expanded || this.scroll.scrollTop < 24;
  }

  private setClock(startedAt: string | null): void {
    if (startedAt === this.clockStartedAt) return;
    if (this.clockTimer !== null) window.clearInterval(this.clockTimer);
    this.clockStartedAt = startedAt;
    this.clockTimer = null;
    if (startedAt) {
      const tick = () => {
        const value = elapsed(startedAt);
        text(element("activity-peek-time"), value);
        text(element("activity-live-time"), value);
      };
      tick();
      this.clockTimer = window.setInterval(tick, 1000);
    }
  }
}
