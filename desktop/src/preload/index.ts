import { contextBridge, ipcRenderer } from "electron";
import type {
  BlurGuardFlags,
  DesktopSnapshot,
  GWADesktopBridge,
  PopoverMode,
  ScreenCaptureResult,
  Size,
} from "../shared/types";

const bridge: GWADesktopBridge = {
  getBootstrap: () => ipcRenderer.invoke("gwa:getBootstrap") as Promise<DesktopSnapshot>,
  onStateUpdate: (listener) => {
    const handler = (_event: Electron.IpcRendererEvent, snapshot: DesktopSnapshot) => {
      listener(snapshot);
    };
    ipcRenderer.on("gwa:stateUpdate", handler);
    return () => {
      ipcRenderer.removeListener("gwa:stateUpdate", handler);
    };
  },
  startDrag: (screenX: number, screenY: number) => {
    ipcRenderer.send("gwa:startDrag", { screenX, screenY });
  },
  moveDrag: (screenX: number, screenY: number) => {
    ipcRenderer.send("gwa:moveDrag", { screenX, screenY });
  },
  endDrag: () => {
    ipcRenderer.send("gwa:endDrag");
  },
  toggleExpanded: () => ipcRenderer.invoke("gwa:toggleExpanded") as Promise<void>,
  setPopoverMode: (mode: PopoverMode) => ipcRenderer.invoke("gwa:setPopoverMode", mode) as Promise<void>,
  resizePopover: (size: Size) => {
    ipcRenderer.send("gwa:resizePopover", size);
  },
  dismissBubble: (ackId: number | null) =>
    ipcRenderer.invoke("gwa:dismissBubble", ackId) as Promise<void>,
  setBlurGuard: (flags: Partial<BlurGuardFlags>) => {
    ipcRenderer.send("gwa:setBlurGuard", flags);
  },
  setPlayingAudio: (playing: boolean) => {
    ipcRenderer.send("gwa:setPlayingAudio", playing);
  },
  captureScreen: () => ipcRenderer.invoke("gwa:captureScreen") as Promise<ScreenCaptureResult>,
  openContextMenu: () => {
    ipcRenderer.send("gwa:openContextMenu");
  },
  stageDroppedImage: (file) => ipcRenderer.invoke("gwa:stageDroppedImage", file) as Promise<void>,
  consumeStagedDrops: () =>
    ipcRenderer.invoke("gwa:consumeStagedDrops") as Promise<
      Array<{ name: string; mimeType: string; base64: string }>
    >,
  setAlwaysOnTop: (value: boolean) =>
    ipcRenderer.invoke("gwa:setAlwaysOnTop", value) as Promise<void>,
  setScale: (scale: number) => ipcRenderer.invoke("gwa:setScale", scale) as Promise<void>,
  installPreset: (presetId: string) =>
    ipcRenderer.invoke("gwa:installPreset", presetId) as Promise<{ ok: boolean; error?: string }>,
  refreshDaemonState: () => ipcRenderer.invoke("gwa:refreshDaemonState") as Promise<void>,
};

contextBridge.exposeInMainWorld("gwaDesktop", bridge);
