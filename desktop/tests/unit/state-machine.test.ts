import { describe, expect, it } from "vitest";
import {
  DualStateStore,
  resolveEffectivePetState,
  resolveSpriteAsset,
} from "../../src/shared/state-machine";
import type { ApprovalItem, PetManifest } from "../../src/shared/types";

const SAMPLE_PET: PetManifest = {
  id: "dsh-whale",
  name: "DSH Whale",
  version: "1.0.0",
  author: "PC2005-cloud (MIT)",
  default_size: { width: 180, height: 180 },
  anchor: "bottom-right",
  states: {
    idle: ["animations/idle.webm"],
    thinking: ["animations/thinking.webm"],
    approval: ["animations/approval.webm"],
  },
  builtin: false,
};

const SAMPLE_APPROVAL: ApprovalItem = {
  id: "apr-1",
  tool_name: "run_shell",
  args_json: '{"command":"pytest -q"}',
  channel: "chat",
  status: "pending",
  reason: "Shell command requires confirmation",
  created_at: "2026-12-28T00:00:00Z",
};

describe("state-machine", () => {
  it("enforces sprite state precedence: dragging > approval > sleeping > talking/audio > server", () => {
    expect(
      resolveEffectivePetState({
        dragging: true,
        pendingApprovalCount: 1,
        sleeping: true,
        serverState: "thinking",
        playingAudio: true,
      }),
    ).toBe("dragging");

    expect(
      resolveEffectivePetState({
        dragging: false,
        pendingApprovalCount: 1,
        sleeping: true,
        serverState: "idle",
        playingAudio: false,
      }),
    ).toBe("approval");

    expect(
      resolveEffectivePetState({
        dragging: false,
        pendingApprovalCount: 0,
        sleeping: true,
        serverState: "exploring",
        playingAudio: true,
      }),
    ).toBe("sleeping");

    expect(
      resolveEffectivePetState({
        dragging: false,
        pendingApprovalCount: 0,
        sleeping: false,
        serverState: "idle",
        playingAudio: true,
      }),
    ).toBe("talking");

    expect(
      resolveEffectivePetState({
        dragging: false,
        pendingApprovalCount: 0,
        sleeping: false,
        serverState: "proactive",
        playingAudio: false,
      }),
    ).toBe("proactive");
  });

  it("resolves sprite assets with video detection and idle fallback", () => {
    expect(resolveSpriteAsset(SAMPLE_PET, "thinking")).toEqual({
      relPath: "animations/thinking.webm",
      isVideo: true,
    });
    expect(resolveSpriteAsset(SAMPLE_PET, "sleeping")).toEqual({
      relPath: "animations/idle.webm",
      isVideo: true,
    });
    const svgPet: PetManifest = {
      ...SAMPLE_PET,
      id: "default-orb",
      states: { idle: ["animations/idle.svg"] },
      builtin: true,
    };
    expect(resolveSpriteAsset(svgPet, "idle")).toEqual({
      relPath: "animations/idle.svg",
      isVideo: false,
    });
  });

  it("preempts transient bubble on approval and blocks blur dismissal while approval or capture active (Review Focus #5)", () => {
    const store = new DualStateStore();
    expect(store.getSnapshot().popoverMode).toBe("collapsed");

    store.showTransientBubble({ id: 10, text: "刚发现一条有趣新闻！", audioUrl: null, proactive: true });
    expect(store.getSnapshot().popoverMode).toBe("bubble");

    // Approval preempts bubble immediately
    store.upsertPendingApproval(SAMPLE_APPROVAL);
    expect(store.getSnapshot().popoverMode).toBe("approval");
    expect(store.getSnapshot().pendingApprovals).toHaveLength(1);
    expect(store.getSnapshot().effectivePetState).toBe("approval");

    // Outside click (blur) must NOT dismiss approval card
    expect(store.shouldDismissOnBlur({ isRecording: false, isCapturing: false, isUploading: false })).toBe(false);

    // Second approval queues cleanly; resolving first keeps approval mode active
    store.upsertPendingApproval({ ...SAMPLE_APPROVAL, id: "apr-2" });
    expect(store.getSnapshot().pendingApprovals).toHaveLength(2);
    store.removeApproval("apr-1");
    expect(store.getSnapshot().popoverMode).toBe("approval");
    expect(store.getSnapshot().pendingApprovals[0].id).toBe("apr-2");

    // Resolving last approval restores collapsed state and resting pet_state
    store.removeApproval("apr-2");
    expect(store.getSnapshot().popoverMode).toBe("collapsed");
    expect(store.getSnapshot().effectivePetState).toBe("idle");

    // In expanded mode, blur is allowed ONLY when idle (not recording/capturing/uploading)
    store.toggleExpanded();
    expect(store.getSnapshot().popoverMode).toBe("expanded");
    expect(store.shouldDismissOnBlur({ isRecording: true, isCapturing: false, isUploading: false })).toBe(false);
    expect(store.shouldDismissOnBlur({ isRecording: false, isCapturing: true, isUploading: false })).toBe(false);
    expect(store.shouldDismissOnBlur({ isRecording: false, isCapturing: false, isUploading: true })).toBe(false);
    expect(store.shouldDismissOnBlur({ isRecording: false, isCapturing: false, isUploading: false })).toBe(true);
  });
});
