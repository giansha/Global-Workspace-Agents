import { describe, expect, it } from "vitest";
import { mergeActivityRounds, RECENT_ACTIVITY_LIMIT, type ActivityRound } from "../../src/shared/activity";

function round(index: number, status: ActivityRound["status"], revision: number): ActivityRound {
  return {
    id: String(index), started_at: new Date(index * 1000).toISOString(), ended_at: null, revision,
    status, phase: status === "running" ? "tool" : "finished", direction: "", reason: "", outcome: "", tools: [],
  };
}

describe("activity history and live updates", () => {
  it("does not overwrite a finished round with an older reconnect snapshot", () => {
    const finished = round(2, "completed", 4);
    expect(mergeActivityRounds([finished], [round(2, "running", 2)])).toEqual([finished]);
    expect(mergeActivityRounds([round(2, "running", 2)], [round(2, "interrupted", 2)]))
      .toEqual([round(2, "interrupted", 2)]);
  });

  it("keeps the live round and only the most recent finished rounds", () => {
    const past = Array.from({ length: 15 }, (_, index) => round(index, "completed", 2));
    const live = round(15, "running", 1);
    const merged = mergeActivityRounds(past, [live]);
    expect(merged).toHaveLength(RECENT_ACTIVITY_LIMIT + 1);
    expect(merged[0]).toBe(live);
    expect(merged.at(-1)?.id).toBe("5");
  });
});
