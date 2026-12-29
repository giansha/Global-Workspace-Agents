export interface ActivityTool {
  id: number;
  name: string;
  started_at: string;
  status: "running" | "completed" | "failed" | "interrupted";
  summary: string;
}

export interface ActivityRound {
  id: string;
  started_at: string;
  ended_at: string | null;
  revision: number;
  status: "running" | "completed" | "interrupted" | "failed" | "consolidated" | "legacy";
  phase: "choosing" | "planning" | "tool" | "consolidating" | "finished";
  direction: string;
  reason: string;
  outcome: string;
  tools: ActivityTool[];
}

export interface ActivityFeed {
  rounds: ActivityRound[];
  paused: boolean;
  sleeping: boolean;
  next_wakeup_at: string | null;
}

export interface ActivityState extends ActivityFeed {
  availability: "pending" | "ready" | "unsupported";
}

export const EMPTY_ACTIVITY: ActivityState = {
  availability: "pending", rounds: [], paused: false, sleeping: false, next_wakeup_at: null,
};

export const RECENT_ACTIVITY_LIMIT = 10;

export function isActivityRound(value: unknown): value is ActivityRound {
  if (!value || typeof value !== "object") return false;
  const round = value as Partial<ActivityRound>;
  return typeof round.id === "string" && typeof round.started_at === "string" &&
    Number.isInteger(round.revision) && typeof round.status === "string" &&
    typeof round.direction === "string" && typeof round.reason === "string" &&
    typeof round.outcome === "string" && Array.isArray(round.tools) &&
    round.tools.every((tool) => tool && Number.isInteger(tool.id) &&
      typeof tool.name === "string" && typeof tool.summary === "string" &&
      typeof tool.status === "string" && typeof tool.started_at === "string");
}

export function mergeActivityRounds(current: ActivityRound[], incoming: ActivityRound[]): ActivityRound[] {
  const byId = new Map(current.map((round) => [round.id, round]));
  for (const round of incoming) {
    const existing = byId.get(round.id);
    // A reconnect can arrive after a newer live snapshot. Terminal updates win
    // ties because the server can recover a previously running round on read.
    if (!existing || (round.revision >= existing.revision &&
        !(existing.status !== "running" && round.status === "running"))) {
      byId.set(round.id, round);
    }
  }
  const sorted = [...byId.values()].sort((a, b) =>
    b.started_at.localeCompare(a.started_at) || b.id.localeCompare(a.id),
  );
  const newest = sorted[0];
  const recent = sorted.filter((round) => round.status !== "running").slice(0, RECENT_ACTIVITY_LIMIT);
  return newest?.status === "running" ? [newest, ...recent] : recent;
}
