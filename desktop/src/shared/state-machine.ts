import { EMPTY_ACTIVITY, mergeActivityRounds, type ActivityFeed, type ActivityRound } from "./activity";
import type {
  ApprovalItem,
  BlurGuardFlags,
  DesktopSnapshot,
  PetManifest,
  PetState,
  PopoverMode,
  ThemeManifest,
  TransientBubble,
  UIConfig,
} from "./types";

const VIDEO_EXTENSIONS = new Set([".webm", ".mp4"]);

export function resolveEffectivePetState(input: {
  dragging: boolean;
  pendingApprovalCount: number;
  sleeping: boolean;
  serverState: PetState;
  playingAudio: boolean;
}): PetState {
  if (input.dragging) {
    return "dragging";
  }
  if (input.pendingApprovalCount > 0) {
    return "approval";
  }
  if (input.sleeping) {
    return "sleeping";
  }
  if (input.playingAudio || input.serverState === "talking") {
    return "talking";
  }
  return input.serverState || "idle";
}

export function resolveSpriteAsset(
  manifest: PetManifest | null,
  state: PetState,
): { relPath: string; isVideo: boolean } | null {
  if (!manifest || !manifest.states) {
    return null;
  }
  const candidates = manifest.states[state]?.length
    ? manifest.states[state]
    : manifest.states.idle;
  if (!candidates || candidates.length === 0) {
    return null;
  }
  const relPath = candidates[0];
  const lower = relPath.toLowerCase();
  const dot = lower.lastIndexOf(".");
  const ext = dot >= 0 ? lower.slice(dot) : "";
  return { relPath, isVideo: VIDEO_EXTENSIONS.has(ext) };
}

export class DualStateStore {
  private snapshot: DesktopSnapshot;
  private modeBeforeApproval: Exclude<PopoverMode, "approval"> = "collapsed";
  private listeners = new Set<(snap: DesktopSnapshot) => void>();

  constructor(initial?: Partial<DesktopSnapshot>) {
    const ui: UIConfig = initial?.ui ?? {
      active_pet: "default-orb",
      active_theme: "default-light",
      muted: false,
      sleeping: false,
    };
    this.snapshot = {
      daemonBaseUrl: initial?.daemonBaseUrl ?? "gwa-desktop://app/daemon",
      online: initial?.online ?? false,
      agentHome: initial?.agentHome ?? "",
      ui,
      pets: initial?.pets ?? [],
      themes: initial?.themes ?? [],
      activePet: initial?.activePet ?? null,
      serverPetState: initial?.serverPetState ?? "idle",
      effectivePetState: "idle",
      popoverMode: initial?.popoverMode ?? "collapsed",
      transientBubble: initial?.transientBubble ?? null,
      pendingApprovals: initial?.pendingApprovals ?? [],
      scale: initial?.scale ?? 1.0,
      alwaysOnTop: initial?.alwaysOnTop ?? true,
      dragging: false,
      playingAudio: false,
      stagedDropFiles: [],
      activity: initial?.activity ?? EMPTY_ACTIVITY,
    };
    this.recomputeEffectiveState();
  }

  subscribe(listener: (snap: DesktopSnapshot) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  getSnapshot(): DesktopSnapshot {
    return {
      ...this.snapshot,
      ui: { ...this.snapshot.ui },
      pendingApprovals: [...this.snapshot.pendingApprovals],
      stagedDropFiles: [...this.snapshot.stagedDropFiles],
    };
  }

  private emit(): void {
    this.recomputeEffectiveState();
    const copy = this.getSnapshot();
    for (const listener of this.listeners) {
      listener(copy);
    }
  }

  private recomputeEffectiveState(): void {
    const activePet =
      this.snapshot.pets.find((p) => p.id === this.snapshot.ui.active_pet) ??
      this.snapshot.pets[0] ??
      null;
    this.snapshot.activePet = activePet;
    this.snapshot.effectivePetState = resolveEffectivePetState({
      dragging: this.snapshot.dragging,
      pendingApprovalCount: this.snapshot.pendingApprovals.length,
      sleeping: this.snapshot.ui.sleeping,
      serverState: this.snapshot.serverPetState,
      playingAudio: this.snapshot.playingAudio,
    });
  }

  setOnline(online: boolean): void {
    if (this.snapshot.online === online) return;
    this.snapshot.online = online;
    this.emit();
  }

  setAgentHome(agentHome: string): void {
    if (this.snapshot.agentHome === agentHome) return;
    this.snapshot.agentHome = agentHome;
    this.emit();
  }

  setCatalog(pets: PetManifest[], themes: ThemeManifest[], ui: UIConfig): void {
    this.snapshot.pets = pets;
    this.snapshot.themes = themes;
    this.snapshot.ui = { ...ui };
    this.emit();
  }

  setUIConfig(ui: Partial<UIConfig>): void {
    this.snapshot.ui = { ...this.snapshot.ui, ...ui };
    this.emit();
  }

  setServerPetState(state: PetState): void {
    this.snapshot.serverPetState = state;
    this.emit();
  }

  setDragging(dragging: boolean): void {
    if (this.snapshot.dragging === dragging) return;
    this.snapshot.dragging = dragging;
    this.emit();
  }

  setActivityFeed(feed: ActivityFeed): void {
    this.snapshot.activity = {
      ...feed,
      rounds: mergeActivityRounds(this.snapshot.activity.rounds, feed.rounds),
      availability: "ready",
    };
    this.emit();
  }

  markActivityUnsupported(): void {
    if (this.snapshot.activity.availability === "unsupported") return;
    this.snapshot.activity = { ...EMPTY_ACTIVITY, availability: "unsupported" };
    this.emit();
  }

  upsertActivityRound(round: ActivityRound): void {
    this.snapshot.activity = {
      ...this.snapshot.activity,
      rounds: mergeActivityRounds(this.snapshot.activity.rounds, [round]),
      availability: "ready",
    };
    this.emit();
  }

  setPlayingAudio(playing: boolean): void {
    if (this.snapshot.playingAudio === playing) return;
    this.snapshot.playingAudio = playing;
    this.emit();
  }

  setScale(scale: number): void {
    this.snapshot.scale = scale;
    this.emit();
  }

  setAlwaysOnTop(value: boolean): void {
    this.snapshot.alwaysOnTop = value;
    this.emit();
  }

  toggleExpanded(): void {
    if (this.snapshot.pendingApprovals.length > 0) {
      this.snapshot.popoverMode = "approval";
      this.emit();
      return;
    }
    if (this.snapshot.popoverMode === "expanded") {
      this.snapshot.popoverMode = "collapsed";
    } else {
      this.snapshot.transientBubble = null;
      this.snapshot.popoverMode = "expanded";
    }
    this.emit();
  }

  setPopoverMode(mode: PopoverMode): void {
    if (this.snapshot.pendingApprovals.length > 0 && mode !== "approval") {
      return;
    }
    if (mode !== "bubble") {
      this.snapshot.transientBubble = null;
    }
    this.snapshot.popoverMode = mode;
    this.emit();
  }

  showTransientBubble(bubble: TransientBubble): void {
    if (this.snapshot.ui.sleeping) {
      return;
    }
    if (this.snapshot.pendingApprovals.length > 0 || this.snapshot.popoverMode === "expanded") {
      return;
    }
    this.snapshot.transientBubble = bubble;
    this.snapshot.popoverMode = "bubble";
    this.emit();
  }

  dismissBubble(): void {
    this.snapshot.transientBubble = null;
    if (this.snapshot.popoverMode === "bubble") {
      this.snapshot.popoverMode = "collapsed";
    }
    this.emit();
  }

  setPendingApprovals(approvals: ApprovalItem[]): void {
    const pending = approvals.filter((a) => a.status === "pending");
    const hadPending = this.snapshot.pendingApprovals.length > 0;
    this.snapshot.pendingApprovals = pending;

    if (pending.length > 0) {
      if (!hadPending && this.snapshot.popoverMode !== "approval") {
        this.modeBeforeApproval =
          this.snapshot.popoverMode === "expanded" ? "expanded" : "collapsed";
      }
      this.snapshot.transientBubble = null;
      this.snapshot.popoverMode = "approval";
    } else if (hadPending && this.snapshot.popoverMode === "approval") {
      this.snapshot.popoverMode = this.modeBeforeApproval;
      this.modeBeforeApproval = "collapsed";
    }
    this.emit();
  }

  upsertPendingApproval(approval: ApprovalItem): void {
    const existing = this.snapshot.pendingApprovals.filter((a) => a.id !== approval.id);
    if (approval.status === "pending") {
      this.setPendingApprovals([...existing, approval]);
    } else {
      this.setPendingApprovals(existing);
    }
  }

  removeApproval(approvalId: string): void {
    const next = this.snapshot.pendingApprovals.filter((a) => a.id !== approvalId);
    this.setPendingApprovals(next);
  }

  pushStagedDrop(file: { name: string; mimeType: string; base64: string }): void {
    this.snapshot.stagedDropFiles = [...this.snapshot.stagedDropFiles, file];
    if (this.snapshot.pendingApprovals.length === 0) {
      this.snapshot.transientBubble = null;
      this.snapshot.popoverMode = "expanded";
    }
    this.emit();
  }

  consumeStagedDrops(): Array<{ name: string; mimeType: string; base64: string }> {
    const files = [...this.snapshot.stagedDropFiles];
    if (files.length > 0) {
      this.snapshot.stagedDropFiles = [];
      this.emit();
    }
    return files;
  }

  shouldDismissOnBlur(flags: BlurGuardFlags): boolean {
    if (this.snapshot.popoverMode !== "expanded") {
      return false;
    }
    if (this.snapshot.pendingApprovals.length > 0) {
      return false;
    }
    if (flags.isRecording || flags.isCapturing || flags.isUploading) {
      return false;
    }
    return true;
  }
}
