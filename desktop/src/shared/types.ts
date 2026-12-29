import type { ActivityState } from "./activity";

export type PetState =
  | "idle"
  | "thinking"
  | "exploring"
  | "talking"
  | "proactive"
  | "approval"
  | "sleeping"
  | "dragging";

export type PopoverMode = "collapsed" | "bubble" | "expanded" | "approval";

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface Size {
  width: number;
  height: number;
}

export interface PetManifest {
  id: string;
  name: string;
  version: string;
  author: string;
  default_size: Size;
  anchor: string;
  states: Record<string, string[]>;
  builtin: boolean;
}

export interface ThemeManifest {
  id: string;
  name: string;
  version: string;
  mode: "light" | "dark";
  tokens: Record<string, string>;
  stylesheet: string;
  builtin: boolean;
}

export interface UIConfig {
  active_pet: string;
  active_theme: string;
  muted: boolean;
  sleeping: boolean;
}

export interface AttachmentRef {
  id: string;
  kind: "image" | "audio" | string;
  mime_type: string;
  rel_path?: string;
  size_bytes?: number;
  transcript?: string | null;
}

export interface DialogueMessage {
  id: number;
  seq_id?: number;
  role: "user" | "assistant" | string;
  origin: string;
  content: string;
  delivered?: boolean;
  thread_id?: string | null;
  created_at?: string;
  attachments?: AttachmentRef[];
}

export interface ApprovalItem {
  id: string;
  tool_name: string;
  args_json: string;
  channel: string;
  status: string;
  reason: string;
  created_at?: string;
  resolved_at?: string | null;
  resolved_by?: string | null;
}

export interface TransientBubble {
  id: number | null;
  text: string;
  audioUrl: string | null;
  proactive: boolean;
}

export interface BlurGuardFlags {
  isRecording: boolean;
  isCapturing: boolean;
  isUploading: boolean;
}

export interface DesktopSnapshot {
  daemonBaseUrl: string;
  online: boolean;
  agentHome: string;
  ui: UIConfig;
  pets: PetManifest[];
  themes: ThemeManifest[];
  activePet: PetManifest | null;
  serverPetState: PetState;
  effectivePetState: PetState;
  popoverMode: PopoverMode;
  transientBubble: TransientBubble | null;
  pendingApprovals: ApprovalItem[];
  scale: number;
  alwaysOnTop: boolean;
  dragging: boolean;
  playingAudio: boolean;
  stagedDropFiles: Array<{ name: string; mimeType: string; base64: string }>;
  activity: ActivityState;
}

export interface ScreenCaptureResult {
  ok: boolean;
  pngBase64?: string;
  width?: number;
  height?: number;
  error?: string;
}

export interface GWADesktopBridge {
  getBootstrap(): Promise<DesktopSnapshot>;
  onStateUpdate(listener: (snapshot: DesktopSnapshot) => void): () => void;
  startDrag(screenX: number, screenY: number): void;
  moveDrag(screenX: number, screenY: number): void;
  endDrag(): void;
  toggleExpanded(): Promise<void>;
  setPopoverMode(mode: PopoverMode): Promise<void>;
  resizePopover(size: Size): void;
  dismissBubble(ackId: number | null): Promise<void>;
  setBlurGuard(flags: Partial<BlurGuardFlags>): void;
  setPlayingAudio(playing: boolean): void;
  captureScreen(): Promise<ScreenCaptureResult>;
  openContextMenu(): void;
  stageDroppedImage(file: { name: string; mimeType: string; base64: string }): Promise<void>;
  consumeStagedDrops(): Promise<Array<{ name: string; mimeType: string; base64: string }>>;
  setAlwaysOnTop(value: boolean): Promise<void>;
  setScale(scale: number): Promise<void>;
  installPreset(presetId: string): Promise<{ ok: boolean; error?: string }>;
  refreshDaemonState(): Promise<void>;
}
