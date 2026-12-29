import type {
  AttachmentRef,
  DesktopSnapshot,
  DialogueMessage,
  GWADesktopBridge,
} from "../shared/types";
import { DaemonApiClient } from "./api-client";
import { ActivityPanel } from "./activity";
import { WavMicrophoneRecorder } from "./audio-recorder";

declare global {
  interface Window {
    gwaDesktop: GWADesktopBridge;
  }
}

interface StagedAttachment {
  id: string;
  previewUrl: string;
  name: string;
}

const shellEl = document.getElementById("popover-shell") as HTMLDivElement;
const themeStyleEl =
  (document.getElementById("gwa-theme-style") as HTMLStyleElement | null) ??
  document.createElement("style");
themeStyleEl.id = "gwa-theme-style";
// Always move to the end of <head> so dynamic theme tokens override bundled popover.css defaults
document.head.appendChild(themeStyleEl);

// Bubble elements
const bubbleSection = document.getElementById("popover-bubble") as HTMLElement;
const bubbleBody = document.getElementById("bubble-body") as HTMLDivElement;
const bubbleTextEl = document.getElementById("popover-bubble-text") as HTMLParagraphElement;
const bubblePlayBtn = document.getElementById("bubble-play") as HTMLButtonElement;
const bubbleDismissBtn = document.getElementById("popover-bubble-dismiss") as HTMLButtonElement;

// Approval elements
const approvalSection = document.getElementById("approval-card") as HTMLElement;
const approvalChannelEl = document.getElementById("approval-channel") as HTMLSpanElement;
const approvalCountEl = document.getElementById("approval-queue-count") as HTMLSpanElement;
const approvalToolEl = document.getElementById("approval-tool-name") as HTMLElement;
const approvalArgsEl = document.getElementById("approval-args") as HTMLPreElement;
const approvalReasonEl = document.getElementById("approval-reason") as HTMLParagraphElement;
const btnApproveOnce = document.getElementById("btn-approve-once") as HTMLButtonElement;
const btnApproveRule = document.getElementById("btn-approve-rule") as HTMLButtonElement;
const btnDeny = document.getElementById("btn-deny") as HTMLButtonElement;

// Expanded chat elements
const chatSection = document.getElementById("popover-chat") as HTMLElement;
const btnOpenActivity = document.getElementById("btn-open-activity") as HTMLButtonElement;
const btnActivityChat = document.getElementById("activity-chat") as HTMLButtonElement;
const activityPanel = new ActivityPanel(reportSize);
const historyWrap = document.getElementById("chat-history-wrap") as HTMLDivElement;
const historyEl = document.getElementById("chat-history") as HTMLDivElement;
const toolStatusBar = document.getElementById("tool-status-bar") as HTMLDivElement;
const noticeBanner = document.getElementById("notice-banner") as HTMLDivElement;
const attachmentStrip = document.getElementById("attachment-strip") as HTMLDivElement;
const inputEl = document.getElementById("chat-input") as HTMLTextAreaElement;
const fileInputEl = document.getElementById("file-input") as HTMLInputElement;
const btnUploadImage = document.getElementById("btn-upload-image") as HTMLButtonElement;
const btnCaptureScreen = document.getElementById("btn-capture-screen") as HTMLButtonElement;
const btnRecordVoice = document.getElementById("btn-record-voice") as HTMLButtonElement;
const recordTimerEl = document.getElementById("record-timer") as HTMLSpanElement;
const btnCancelRecord = document.getElementById("btn-cancel-record") as HTMLButtonElement;
const btnSend = document.getElementById("btn-send") as HTMLButtonElement;

let api = new DaemonApiClient();
let currentSnapshot: DesktopSnapshot | null = null;
let showActivity = false;
let loadedThemeId = "";
let messages: DialogueMessage[] = [];
let staged: StagedAttachment[] = [];
let isSending = false;
let bubbleTimer: number | null = null;
let bubbleHovered = false;
let lastAutoPlayedBubbleKey = "";
let activeAudio: HTMLAudioElement | null = null;
let recorder = new WavMicrophoneRecorder();
let recordInterval: number | null = null;
let recordSeconds = 0;

function showNotice(text: string): void {
  noticeBanner.textContent = text;
  noticeBanner.classList.remove("hidden");
  reportSize();
}

function clearNotice(): void {
  noticeBanner.textContent = "";
  noticeBanner.classList.add("hidden");
}

function reportSize(): void {
  if (!currentSnapshot || currentSnapshot.popoverMode === "collapsed") return;
  const active =
    currentSnapshot.popoverMode === "approval"
      ? approvalSection
      : currentSnapshot.popoverMode === "bubble"
        ? bubbleSection
        : showActivity ? activityPanel.section : chatSection;
  const rect = active.getBoundingClientRect();
  if (rect.width > 0 && rect.height > 0) {
    window.gwaDesktop.resizePopover({
      width: Math.ceil(rect.width + 20),
      height: Math.ceil(rect.height + 20),
    });
  }
}

function playAudioUrl(url: string): void {
  if (activeAudio) {
    activeAudio.pause();
    activeAudio = null;
  }
  const audio = new Audio(url);
  activeAudio = audio;
  window.gwaDesktop.setPlayingAudio(true);
  const cleanup = () => {
    if (activeAudio === audio) {
      activeAudio = null;
      window.gwaDesktop.setPlayingAudio(false);
    }
    if (currentSnapshot?.popoverMode === "bubble") {
      scheduleBubbleAutoFade();
    }
  };
  audio.addEventListener("ended", cleanup, { once: true });
  audio.addEventListener("error", cleanup, { once: true });
  void audio.play().catch(cleanup);
}

function clearBubbleTimer(): void {
  if (bubbleTimer !== null) {
    window.clearTimeout(bubbleTimer);
    bubbleTimer = null;
  }
}

function scheduleBubbleAutoFade(): void {
  clearBubbleTimer();
  if (bubbleHovered || activeAudio) return;
  bubbleTimer = window.setTimeout(() => {
    if (currentSnapshot?.popoverMode === "bubble" && !bubbleHovered && !activeAudio) {
      void window.gwaDesktop.dismissBubble(currentSnapshot.transientBubble?.id ?? null);
    }
  }, 12_000);
}

async function applyTheme(themeId: string): Promise<void> {
  if (!themeId || themeId === loadedThemeId) return;
  try {
    const css = await api.getThemeCss(themeId);
    themeStyleEl.textContent = css;
    loadedThemeId = themeId;
  } catch {
    // Keep current fallback variables
  }
}

const POLICY_BOILERPLATE_PATTERNS: RegExp[] = [
  /^Shell commands in background autonomous cycles require approval/i,
  /^Tool ['"].+['"] requires approval\.?$/i,
  /^Default (?:chat|autonomous) policy:/i,
];

function extractArgIntent(raw: string): string {
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      for (const key of ["purpose", "intent"]) {
        const val = parsed[key];
        if (typeof val === "string" && val.trim()) return val.trim();
      }
    }
  } catch {
    // Ignore invalid JSON
  }
  return "";
}

function formatArgsPreview(raw: string): string {
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      const allEntries = Object.entries(parsed);
      if (allEntries.length === 0) return "{}";
      const filtered = allEntries.filter(([k]) => k !== "purpose" && k !== "intent");
      const entries = filtered.length > 0 ? filtered : allEntries;
      const lines = entries.map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`);
      const joined = lines.join("\n");
      return joined.length > 240 ? `${joined.slice(0, 237)}...` : joined;
    }
  } catch {
    // Use raw string
  }
  return raw.length > 240 ? `${raw.slice(0, 237)}...` : raw;
}

function formatApprovalIntent(
  cur: { tool_name: string; args_json: string; reason: string; channel: string },
  snapshot: DesktopSnapshot,
): string {
  const argIntent = extractArgIntent(cur.args_json || "{}");
  if (argIntent) return argIntent;
  const rawReason = (cur.reason || "").trim();
  const isBoilerplate = !rawReason || POLICY_BOILERPLATE_PATTERNS.some((re) => re.test(rawReason));
  if (!isBoilerplate) return rawReason;
  const active = snapshot.activity.rounds.find((r) => r.status === "running");
  const activeCopy = (active?.direction || active?.reason || "").trim();
  if (activeCopy) return activeCopy;
  return cur.tool_name === "run_shell"
    ? "GWA 想执行这条命令以继续当前任务。"
    : `GWA 请求调用 ${cur.tool_name} 以继续当前任务。`;
}

function renderAttachmentsStrip(): void {
  attachmentStrip.innerHTML = "";
  if (staged.length === 0) {
    attachmentStrip.classList.add("hidden");
  } else {
    attachmentStrip.classList.remove("hidden");
    for (const item of staged) {
      const chip = document.createElement("div");
      chip.className = "staged-chip";
      const img = document.createElement("img");
      img.src = item.previewUrl;
      img.alt = item.name;
      const removeBtn = document.createElement("button");
      removeBtn.className = "staged-chip-remove";
      removeBtn.type = "button";
      removeBtn.textContent = "×";
      removeBtn.addEventListener("click", () => {
        staged = staged.filter((s) => s.id !== item.id);
        renderAttachmentsStrip();
        updateSendVisibility();
        reportSize();
      });
      chip.append(img, removeBtn);
      attachmentStrip.appendChild(chip);
    }
  }
}

function renderDialogueHistory(): void {
  historyEl.innerHTML = "";
  if (messages.length === 0) {
    historyWrap.classList.add("hidden");
    reportSize();
    return;
  }
  historyWrap.classList.remove("hidden");

  for (const msg of messages) {
    const row = document.createElement("div");
    row.className = `msg-row ${msg.role === "user" ? "user" : "assistant"}`;

    if (msg.content) {
      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      bubble.textContent = msg.content;
      row.appendChild(bubble);
    }

    const atts: AttachmentRef[] = msg.attachments ?? [];
    if (atts.length > 0) {
      const attBox = document.createElement("div");
      attBox.className = "msg-attachments";
      for (const att of atts) {
        const mediaUrl = api.assetUrl(`/api/media/${encodeURIComponent(att.id)}`);
        if (att.kind === "image") {
          const img = document.createElement("img");
          img.className = "msg-img-thumb";
          img.src = mediaUrl;
          img.alt = "image attachment";
          attBox.appendChild(img);
        } else if (att.kind === "audio") {
          const pill = document.createElement("button");
          pill.type = "button";
          pill.className = "audio-pill";
          pill.textContent = "▶ 语音";
          pill.addEventListener("click", () => playAudioUrl(mediaUrl));
          attBox.appendChild(pill);
        }
      }
      row.appendChild(attBox);
    }

    historyEl.appendChild(row);
  }
  historyEl.scrollTop = historyEl.scrollHeight;
  reportSize();
}

function updateSendVisibility(): void {
  const hasContent = inputEl.value.trim().length > 0 || staged.length > 0;
  btnSend.classList.toggle("hidden", !hasContent || recorder.isRecording());
  btnSend.disabled = isSending;
}

async function hydrateDialogue(): Promise<void> {
  try {
    messages = await api.getDialogue(20);
    renderDialogueHistory();
    const unackedProactive = messages
      .filter((m) => m.origin === "proactive_outreach" && m.delivered === false)
      .map((m) => m.id);
    if (unackedProactive.length > 0) {
      void api.ackDialogue(unackedProactive);
    }
  } catch {
    // Keep existing list on transient error
  }
}

async function uploadAndStageBlob(blob: Blob, filename: string): Promise<void> {
  clearNotice();
  window.gwaDesktop.setBlurGuard({ isUploading: true });
  try {
    const ref = await api.uploadMedia(blob, filename);
    const previewUrl = api.assetUrl(`/api/media/${encodeURIComponent(ref.id)}`);
    staged.push({ id: ref.id, previewUrl, name: filename });
    renderAttachmentsStrip();
    updateSendVisibility();
    reportSize();
  } catch (err) {
    showNotice(err instanceof Error ? err.message : String(err));
  } finally {
    window.gwaDesktop.setBlurGuard({ isUploading: false });
  }
}

async function consumeAnyDroppedImages(): Promise<void> {
  const drops = await window.gwaDesktop.consumeStagedDrops();
  for (const file of drops) {
    const bin = atob(file.base64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    await uploadAndStageBlob(new Blob([bytes], { type: file.mimeType }), file.name);
  }
}

async function sendTextMessage(): Promise<void> {
  if (isSending) return;
  const text = inputEl.value.trim();
  const attachmentIds = staged.map((s) => s.id);
  if (!text && attachmentIds.length === 0) return;

  clearNotice();
  isSending = true;
  inputEl.value = "";
  inputEl.style.height = "auto";
  const sentStaged = [...staged];
  staged = [];
  renderAttachmentsStrip();
  updateSendVisibility();

  const tempUserMsg: DialogueMessage = {
    id: -Date.now(),
    role: "user",
    origin: "user_input",
    content: text || "[图片]",
    attachments: sentStaged.map((s) => ({ id: s.id, kind: "image", mime_type: "image/png" })),
  };
  const tempAssistantMsg: DialogueMessage = {
    id: -(Date.now() + 1),
    role: "assistant",
    origin: "chat_reply",
    content: "",
    attachments: [],
  };
  messages.push(tempUserMsg, tempAssistantMsg);
  renderDialogueHistory();

  try {
    await api.streamChat(
      { message: text, attachmentIds, speak: false },
      {
        onToken: (tok) => {
          tempAssistantMsg.content += tok;
          renderDialogueHistory();
        },
        onToolCall: (tc) => {
          const name = tc.tool_name || tc.name || "tool";
          toolStatusBar.textContent = `🔧 正在调用 ${name}…`;
          toolStatusBar.classList.remove("hidden");
          reportSize();
        },
        onToolResult: () => {
          toolStatusBar.classList.add("hidden");
          reportSize();
        },
        onAudioReady: (ev) => {
          if (ev.audio_url && !currentSnapshot?.ui.muted) {
            playAudioUrl(api.assetUrl(ev.audio_url));
          }
        },
        onDone: (finalMsg) => {
          tempAssistantMsg.id = finalMsg.id;
          tempAssistantMsg.content = finalMsg.content;
          tempAssistantMsg.attachments = finalMsg.attachments ?? [];
          toolStatusBar.classList.add("hidden");
          renderDialogueHistory();
        },
        onError: (msg) => {
          showNotice(msg);
        },
      },
    );
  } catch (err) {
    showNotice(err instanceof Error ? err.message : String(err));
  } finally {
    isSending = false;
    toolStatusBar.classList.add("hidden");
    updateSendVisibility();
    void hydrateDialogue();
  }
}

async function stopRecordingAndSendVoice(): Promise<void> {
  if (recordInterval !== null) {
    window.clearInterval(recordInterval);
    recordInterval = null;
  }
  btnRecordVoice.classList.remove("recording");
  recordTimerEl.classList.add("hidden");
  btnCancelRecord.classList.add("hidden");

  let wavBlob: Blob;
  try {
    wavBlob = await recorder.stop();
  } catch (err) {
    window.gwaDesktop.setBlurGuard({ isRecording: false });
    showNotice(err instanceof Error ? err.message : String(err));
    updateSendVisibility();
    return;
  }

  window.gwaDesktop.setBlurGuard({ isRecording: false });
  clearNotice();
  isSending = true;
  const attachmentIds = staged.map((s) => s.id);
  staged = [];
  renderAttachmentsStrip();
  updateSendVisibility();

  const tempUserMsg: DialogueMessage = {
    id: -Date.now(),
    role: "user",
    origin: "user_input",
    content: "🎤 识别语音中…",
    attachments: [],
  };
  const tempAssistantMsg: DialogueMessage = {
    id: -(Date.now() + 1),
    role: "assistant",
    origin: "chat_reply",
    content: "",
    attachments: [],
  };
  messages.push(tempUserMsg, tempAssistantMsg);
  renderDialogueHistory();

  try {
    await api.streamVoiceChat(
      { wavBlob, attachmentIds, speak: true },
      {
        onTranscript: (tr) => {
          tempUserMsg.content = tr.text || "[语音]";
          if (tr.attachment_id) {
            tempUserMsg.attachments = [
              { id: tr.attachment_id, kind: "audio", mime_type: "audio/wav", transcript: tr.text },
            ];
          }
          renderDialogueHistory();
        },
        onToken: (tok) => {
          tempAssistantMsg.content += tok;
          renderDialogueHistory();
        },
        onAudioReady: (ev) => {
          if (ev.attachment_id) {
            tempAssistantMsg.attachments = [
              { id: ev.attachment_id, kind: "audio", mime_type: ev.mime_type || "audio/wav" },
            ];
            renderDialogueHistory();
          }
          if (ev.audio_url && !currentSnapshot?.ui.muted) {
            playAudioUrl(api.assetUrl(ev.audio_url));
          }
        },
        onVoiceError: (ev) => {
          showNotice(`语音合成提示：${ev.error}`);
        },
        onDone: (finalMsg) => {
          tempAssistantMsg.id = finalMsg.id;
          tempAssistantMsg.content = finalMsg.content;
          tempAssistantMsg.attachments = finalMsg.attachments ?? tempAssistantMsg.attachments;
          renderDialogueHistory();
        },
        onError: (msg) => {
          showNotice(msg);
        },
      },
    );
  } catch (err) {
    messages = messages.filter((m) => m !== tempUserMsg && m !== tempAssistantMsg);
    renderDialogueHistory();
    showNotice(err instanceof Error ? err.message : String(err));
  } finally {
    isSending = false;
    updateSendVisibility();
    void hydrateDialogue();
  }
}

async function resolveCurrentApproval(
  decision: "approve" | "deny",
  remember: "once" | "rule",
): Promise<void> {
  const item = currentSnapshot?.pendingApprovals[0];
  if (!item) return;
  btnApproveOnce.disabled = true;
  btnApproveRule.disabled = true;
  btnDeny.disabled = true;
  try {
    await api.resolveApproval(item.id, decision, remember);
    await window.gwaDesktop.refreshDaemonState();
  } catch (err) {
    showNotice(err instanceof Error ? err.message : String(err));
  } finally {
    btnApproveOnce.disabled = false;
    btnApproveRule.disabled = false;
    btnDeny.disabled = false;
  }
}

function applySnapshot(snapshot: DesktopSnapshot): void {
  const prevMode = currentSnapshot?.popoverMode;
  currentSnapshot = snapshot;
  api = new DaemonApiClient(snapshot.daemonBaseUrl);
  void applyTheme(snapshot.ui.active_theme);

  bubbleSection.classList.add("hidden");
  approvalSection.classList.add("hidden");
  chatSection.classList.add("hidden");
  if (snapshot.popoverMode !== "expanded" || !showActivity || snapshot.stagedDropFiles.length > 0) {
    activityPanel.hide();
  }

  if (snapshot.popoverMode === "bubble" && snapshot.transientBubble) {
    bubbleSection.classList.remove("hidden");
    bubbleTextEl.textContent = snapshot.transientBubble.text;
    const audioUrl = snapshot.transientBubble.audioUrl;
    bubblePlayBtn.classList.toggle("hidden", !audioUrl);
    bubblePlayBtn.onclick = audioUrl ? () => playAudioUrl(audioUrl) : null;

    const bubbleKey = `${snapshot.transientBubble.id ?? ""}:${snapshot.transientBubble.text}`;
    if (audioUrl && !snapshot.ui.muted && lastAutoPlayedBubbleKey !== bubbleKey) {
      lastAutoPlayedBubbleKey = bubbleKey;
      playAudioUrl(audioUrl);
    }
    scheduleBubbleAutoFade();
    reportSize();
  } else {
    clearBubbleTimer();
  }

  if (snapshot.popoverMode === "approval" && snapshot.pendingApprovals.length > 0) {
    const cur = snapshot.pendingApprovals[0];
    approvalSection.classList.remove("hidden");
    approvalChannelEl.textContent = cur.channel === "autonomous" ? "自主后台" : "对话";
    approvalCountEl.textContent = `1 / ${snapshot.pendingApprovals.length}`;
    approvalToolEl.textContent = cur.tool_name;
    approvalArgsEl.textContent = formatArgsPreview(cur.args_json || "{}");
    approvalReasonEl.textContent = formatApprovalIntent(cur, snapshot);
    reportSize();
  }

  if (snapshot.popoverMode === "expanded") {
    if (prevMode !== "expanded") {
      void hydrateDialogue();
    }
    if (snapshot.stagedDropFiles.length > 0) {
      showActivity = false;
      void consumeAnyDroppedImages();
    }
    if (showActivity) {
      activityPanel.render(snapshot);
    } else {
      chatSection.classList.remove("hidden");
      if (prevMode !== "expanded") inputEl.focus();
      updateSendVisibility();
    }
    reportSize();
  }
}

// Event bindings
btnOpenActivity.addEventListener("click", () => {
  if (!currentSnapshot) return;
  showActivity = true;
  applySnapshot(currentSnapshot);
  activityPanel.focus();
  void window.gwaDesktop.refreshDaemonState();
});

btnActivityChat.addEventListener("click", () => {
  if (!currentSnapshot) return;
  showActivity = false;
  applySnapshot(currentSnapshot);
  inputEl.focus();
});

bubbleBody.addEventListener("click", () => {
  showActivity = false;
  const ackId = currentSnapshot?.transientBubble?.id ?? null;
  if (typeof ackId === "number") {
    void api.ackDialogue([ackId]);
  }
  void window.gwaDesktop.setPopoverMode("expanded");
});

bubbleDismissBtn.addEventListener("click", () => {
  void window.gwaDesktop.dismissBubble(currentSnapshot?.transientBubble?.id ?? null);
});

bubbleSection.addEventListener("mouseenter", () => {
  bubbleHovered = true;
  clearBubbleTimer();
});

bubbleSection.addEventListener("mouseleave", () => {
  bubbleHovered = false;
  if (currentSnapshot?.popoverMode === "bubble") {
    scheduleBubbleAutoFade();
  }
});

btnApproveOnce.addEventListener("click", () => void resolveCurrentApproval("approve", "once"));
btnApproveRule.addEventListener("click", () => void resolveCurrentApproval("approve", "rule"));
btnDeny.addEventListener("click", () => void resolveCurrentApproval("deny", "once"));

inputEl.addEventListener("input", () => {
  inputEl.style.height = "auto";
  inputEl.style.height = `${Math.min(96, inputEl.scrollHeight)}px`;
  updateSendVisibility();
  reportSize();
});

inputEl.addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && !ev.shiftKey) {
    ev.preventDefault();
    void sendTextMessage();
  }
});

inputEl.addEventListener("paste", (ev) => {
  const items = Array.from(ev.clipboardData?.items ?? []);
  const imgItems = items.filter((it) => it.type.startsWith("image/"));
  if (imgItems.length === 0) return;
  ev.preventDefault();
  for (const item of imgItems) {
    const file = item.getAsFile();
    if (file) {
      void uploadAndStageBlob(file, file.name || "pasted.png");
    }
  }
});

chatSection.addEventListener("dragover", (ev) => {
  ev.preventDefault();
  chatSection.classList.add("drop-hover");
});

chatSection.addEventListener("dragleave", () => {
  chatSection.classList.remove("drop-hover");
});

chatSection.addEventListener("drop", (ev) => {
  ev.preventDefault();
  chatSection.classList.remove("drop-hover");
  const files = Array.from(ev.dataTransfer?.files ?? []).filter((f) =>
    f.type.startsWith("image/"),
  );
  for (const file of files) {
    void uploadAndStageBlob(file, file.name || "dropped.png");
  }
});

let pickerOpen = false;

btnUploadImage.addEventListener("click", () => {
  pickerOpen = true;
  window.gwaDesktop.setBlurGuard({ isUploading: true });
  fileInputEl.value = "";
  fileInputEl.click();
});

fileInputEl.addEventListener("cancel", () => {
  pickerOpen = false;
  window.gwaDesktop.setBlurGuard({ isUploading: false });
});

window.addEventListener("focus", () => {
  if (!pickerOpen) return;
  window.setTimeout(() => {
    if (pickerOpen && (!fileInputEl.files || fileInputEl.files.length === 0)) {
      pickerOpen = false;
      window.gwaDesktop.setBlurGuard({ isUploading: false });
    }
  }, 300);
});

fileInputEl.addEventListener("change", async () => {
  pickerOpen = false;
  try {
    const files = Array.from(fileInputEl.files ?? []);
    for (const file of files) {
      await uploadAndStageBlob(file, file.name || "upload.png");
    }
  } finally {
    window.gwaDesktop.setBlurGuard({ isUploading: false });
  }
});

btnCaptureScreen.addEventListener("click", async () => {
  clearNotice();
  const res = await window.gwaDesktop.captureScreen();
  if (!res.ok || !res.pngBase64) {
    showNotice(res.error || "截屏失败");
    return;
  }
  const bin = atob(res.pngBase64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  await uploadAndStageBlob(new Blob([bytes], { type: "image/png" }), "screenshot.png");
});

btnRecordVoice.addEventListener("click", async () => {
  if (recorder.isRecording()) {
    await stopRecordingAndSendVoice();
    return;
  }
  clearNotice();
  try {
    window.gwaDesktop.setBlurGuard({ isRecording: true });
    await recorder.start();
    recordSeconds = 0;
    recordTimerEl.textContent = "0s";
    recordTimerEl.classList.remove("hidden");
    btnCancelRecord.classList.remove("hidden");
    btnRecordVoice.classList.add("recording");
    updateSendVisibility();
    recordInterval = window.setInterval(() => {
      recordSeconds += 1;
      recordTimerEl.textContent = `${recordSeconds}s`;
    }, 1000);
  } catch (err) {
    window.gwaDesktop.setBlurGuard({ isRecording: false });
    showNotice(err instanceof Error ? err.message : String(err));
  }
});

btnCancelRecord.addEventListener("click", () => {
  if (recordInterval !== null) {
    window.clearInterval(recordInterval);
    recordInterval = null;
  }
  recorder.cancel();
  window.gwaDesktop.setBlurGuard({ isRecording: false });
  btnRecordVoice.classList.remove("recording");
  recordTimerEl.classList.add("hidden");
  btnCancelRecord.classList.add("hidden");
  updateSendVisibility();
});

btnSend.addEventListener("click", () => {
  void sendTextMessage();
});

window.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") {
    if (currentSnapshot?.popoverMode === "expanded") {
      void window.gwaDesktop.setPopoverMode("collapsed");
    } else if (currentSnapshot?.popoverMode === "bubble") {
      void window.gwaDesktop.dismissBubble(currentSnapshot.transientBubble?.id ?? null);
    }
  }
});

const ro = new ResizeObserver(() => reportSize());
ro.observe(shellEl);

async function boot(): Promise<void> {
  const initial = await window.gwaDesktop.getBootstrap();
  applySnapshot(initial);
  window.gwaDesktop.onStateUpdate(applySnapshot);
}

void boot();
