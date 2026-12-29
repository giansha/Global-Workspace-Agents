import { ipcMain } from "electron";
import type { BlurGuardFlags, PopoverMode, Size } from "../shared/types";
import type { DualStateStore } from "../shared/state-machine";
import { captureCurrentDisplay } from "./capture";
import type { TrayController } from "./tray";
import type { WindowManager } from "./windows";

export interface IpcDeps {
  store: DualStateStore;
  windows: WindowManager;
  tray: TrayController;
  ackDialogue: (id: number) => Promise<void>;
  installPreset: (presetId: string) => Promise<{ ok: boolean; error?: string }>;
  refreshDaemonState: () => Promise<void>;
}

export function registerIpcHandlers(deps: IpcDeps): void {
  const { store, windows, tray } = deps;

  ipcMain.handle("gwa:getBootstrap", () => store.getSnapshot());

  ipcMain.on("gwa:startDrag", (_ev, pos: { screenX: number; screenY: number }) => {
    windows.startDrag(pos.screenX, pos.screenY);
  });

  ipcMain.on("gwa:moveDrag", (_ev, pos: { screenX: number; screenY: number }) => {
    windows.moveDrag(pos.screenX, pos.screenY);
  });

  ipcMain.on("gwa:endDrag", () => {
    windows.endDrag();
  });

  ipcMain.handle("gwa:toggleExpanded", () => {
    store.toggleExpanded();
  });

  ipcMain.handle("gwa:setPopoverMode", (_ev, mode: PopoverMode) => {
    store.setPopoverMode(mode);
  });

  ipcMain.on("gwa:resizePopover", (_ev, size: Size) => {
    windows.resizePopover(size);
  });

  ipcMain.handle("gwa:dismissBubble", async (_ev, ackId: number | null) => {
    store.dismissBubble();
    if (typeof ackId === "number") {
      await deps.ackDialogue(ackId);
    }
  });

  ipcMain.on("gwa:setBlurGuard", (_ev, flags: Partial<BlurGuardFlags>) => {
    windows.setBlurGuard(flags);
  });

  ipcMain.on("gwa:setPlayingAudio", (_ev, playing: boolean) => {
    store.setPlayingAudio(Boolean(playing));
  });

  ipcMain.handle("gwa:captureScreen", async () => {
    windows.setBlurGuard({ isCapturing: true });
    try {
      return await captureCurrentDisplay(windows);
    } finally {
      windows.setBlurGuard({ isCapturing: false });
    }
  });

  ipcMain.on("gwa:openContextMenu", () => {
    tray.popupContextMenu(store.getSnapshot());
  });

  ipcMain.handle(
    "gwa:stageDroppedImage",
    (_ev, file: { name: string; mimeType: string; base64: string }) => {
      store.pushStagedDrop(file);
    },
  );

  ipcMain.handle("gwa:consumeStagedDrops", () => store.consumeStagedDrops());

  ipcMain.handle("gwa:setAlwaysOnTop", (_ev, value: boolean) => {
    windows.setAlwaysOnTop(Boolean(value));
  });

  ipcMain.handle("gwa:setScale", (_ev, scale: number) => {
    windows.setScale(Number(scale) || 1.0);
  });

  ipcMain.handle("gwa:installPreset", async (_ev, presetId: string) => {
    return await deps.installPreset(presetId);
  });

  ipcMain.handle("gwa:refreshDaemonState", async () => {
    await deps.refreshDaemonState();
  });
}
