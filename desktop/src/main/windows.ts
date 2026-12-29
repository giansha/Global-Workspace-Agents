import path from "node:path";
import { BrowserWindow, screen, type Display } from "electron";
import type { BlurGuardFlags, DesktopSnapshot, PopoverMode, Rect, Size } from "../shared/types";
import type { DualStateStore } from "../shared/state-machine";
import { clampToWorkArea, computePetSize, computePopoverBounds } from "./geometry";
import type { InstanceStore } from "./instance-store";

export class WindowManager {
  public petWin: BrowserWindow | null = null;
  public popoverWin: BrowserWindow | null = null;

  private dragOriginWindow: { x: number; y: number } | null = null;
  private dragOriginCursor: { x: number; y: number } | null = null;
  private savePosTimer: NodeJS.Timeout | null = null;
  private blurTimer: NodeJS.Timeout | null = null;
  private lastPopoverSize: Size = { width: 360, height: 150 };
  private blurFlags: BlurGuardFlags = {
    isRecording: false,
    isCapturing: false,
    isUploading: false,
  };

  constructor(
    private readonly store: DualStateStore,
    private readonly instanceStore: InstanceStore,
    private readonly preloadPath: string,
  ) {}

  createWindows(): void {
    const snap = this.store.getSnapshot();
    const prefs = this.instanceStore.loadPrefs();
    const petSize = computePetSize(
      snap.activePet?.default_size ?? { width: 160, height: 160 },
      prefs.scale,
    );

    const primary = screen.getPrimaryDisplay().workArea;
    const defaultX = primary.x + primary.width - petSize.width - 48;
    const defaultY = primary.y + primary.height - petSize.height - 48;
    const initialBounds = clampToWorkArea(
      {
        x: prefs.x ?? defaultX,
        y: prefs.y ?? defaultY,
        width: petSize.width,
        height: petSize.height,
      },
      this.getDisplayWorkArea({
        x: prefs.x ?? defaultX,
        y: prefs.y ?? defaultY,
        width: petSize.width,
        height: petSize.height,
      }),
    );

    const sharedWebPreferences: Electron.WebPreferences = {
      preload: this.preloadPath,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      backgroundThrottling: false,
    };

    this.petWin = new BrowserWindow({
      x: initialBounds.x,
      y: initialBounds.y,
      width: initialBounds.width,
      height: initialBounds.height,
      transparent: true,
      frame: false,
      resizable: false,
      hasShadow: false,
      skipTaskbar: true,
      alwaysOnTop: prefs.alwaysOnTop,
      backgroundColor: "#00000000",
      show: false,
      webPreferences: sharedWebPreferences,
    });

    this.popoverWin = new BrowserWindow({
      x: initialBounds.x,
      y: initialBounds.y,
      width: this.lastPopoverSize.width,
      height: this.lastPopoverSize.height,
      transparent: true,
      frame: false,
      resizable: false,
      hasShadow: false,
      skipTaskbar: true,
      alwaysOnTop: prefs.alwaysOnTop,
      backgroundColor: "#00000000",
      show: false,
      webPreferences: sharedWebPreferences,
    });

    for (const win of [this.petWin, this.popoverWin]) {
      win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
      win.webContents.on("will-navigate", (ev, targetUrl) => {
        if (!targetUrl.startsWith("gwa-desktop://app/")) {
          ev.preventDefault();
        }
      });
    }

    if (process.platform === "darwin") {
      this.petWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
      this.popoverWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
    }

    this.popoverWin.on("blur", () => {
      this.scheduleBlurCollapse();
    });

    this.petWin.on("focus", () => {
      if (this.blurTimer) {
        clearTimeout(this.blurTimer);
        this.blurTimer = null;
      }
    });

    this.petWin.once("ready-to-show", () => {
      this.petWin?.show();
    });

    void this.petWin.loadURL("gwa-desktop://app/pet.html");
    void this.popoverWin.loadURL("gwa-desktop://app/popover.html");
  }

  broadcast(snapshot: DesktopSnapshot): void {
    this.syncPetSize(snapshot);
    this.syncPopoverVisibility(snapshot);
    for (const win of [this.petWin, this.popoverWin]) {
      if (win && !win.isDestroyed() && !win.webContents.isDestroyed()) {
        win.webContents.send("gwa:stateUpdate", snapshot);
      }
    }
  }

  setBlurGuard(flags: Partial<BlurGuardFlags>): void {
    this.blurFlags = { ...this.blurFlags, ...flags };
  }

  setAlwaysOnTop(value: boolean): void {
    this.store.setAlwaysOnTop(value);
    this.instanceStore.savePrefs({ alwaysOnTop: value });
    this.petWin?.setAlwaysOnTop(value);
    this.popoverWin?.setAlwaysOnTop(value);
  }

  setScale(scale: number): void {
    this.store.setScale(scale);
    this.instanceStore.savePrefs({ scale });
    this.syncPetSize(this.store.getSnapshot());
  }

  startDrag(screenX: number, screenY: number): void {
    if (!this.petWin || this.petWin.isDestroyed()) return;
    const b = this.petWin.getBounds();
    this.dragOriginWindow = { x: b.x, y: b.y };
    this.dragOriginCursor = { x: screenX, y: screenY };
    this.store.setDragging(true);
  }

  moveDrag(screenX: number, screenY: number): void {
    if (!this.petWin || this.petWin.isDestroyed() || !this.dragOriginWindow || !this.dragOriginCursor) {
      return;
    }
    const dx = Math.round(screenX - this.dragOriginCursor.x);
    const dy = Math.round(screenY - this.dragOriginCursor.y);
    const snapshot = this.store.getSnapshot();
    const raw: Rect = {
      x: this.dragOriginWindow.x + dx,
      y: this.dragOriginWindow.y + dy,
      // On fractional DPI, getBounds() can round outward after every move.
      // Always use the configured size so that rounding cannot accumulate.
      ...this.configuredPetSize(snapshot),
    };
    // Allow crossing monitor bezels freely during drag; final bounds are clamped on drop
    this.petWin.setBounds(raw);
    this.repositionPopover(snapshot.popoverMode);
  }

  endDrag(): void {
    this.dragOriginWindow = null;
    this.dragOriginCursor = null;
    this.store.setDragging(false);
    if (!this.petWin || this.petWin.isDestroyed()) return;
    const snapshot = this.store.getSnapshot();
    const target = { ...this.petWin.getBounds(), ...this.configuredPetSize(snapshot) };
    const clamped = clampToWorkArea(target, this.getDisplayWorkArea(target));
    this.petWin.setBounds(clamped);
    this.repositionPopover(snapshot.popoverMode);
    if (this.savePosTimer) clearTimeout(this.savePosTimer);
    this.savePosTimer = setTimeout(() => {
      this.instanceStore.savePrefs({ x: clamped.x, y: clamped.y });
    }, 250);
  }

  resizePopover(size: Size): void {
    const width = Math.max(220, Math.min(460, Math.round(size.width)));
    const height = Math.max(64, Math.min(540, Math.round(size.height)));
    if (width === this.lastPopoverSize.width && height === this.lastPopoverSize.height) {
      return;
    }
    this.lastPopoverSize = { width, height };
    this.repositionPopover(this.store.getSnapshot().popoverMode);
  }

  getPetDisplay(): Display {
    if (this.petWin && !this.petWin.isDestroyed()) {
      return screen.getDisplayMatching(this.petWin.getBounds());
    }
    return screen.getPrimaryDisplay();
  }

  async withWindowsHidden<T>(fn: () => Promise<T>): Promise<T> {
    const petVisible = Boolean(this.petWin && !this.petWin.isDestroyed() && this.petWin.isVisible());
    const popVisible = Boolean(
      this.popoverWin && !this.popoverWin.isDestroyed() && this.popoverWin.isVisible(),
    );
    if (petVisible) this.petWin?.hide();
    if (popVisible) this.popoverWin?.hide();
    await new Promise((r) => setTimeout(r, 120));
    try {
      return await fn();
    } finally {
      if (petVisible && this.petWin && !this.petWin.isDestroyed()) {
        this.petWin.showInactive();
      }
      if (popVisible && this.popoverWin && !this.popoverWin.isDestroyed()) {
        this.popoverWin.show();
      }
    }
  }

  focusPetAndToggle(): void {
    if (this.petWin && !this.petWin.isDestroyed()) {
      if (!this.petWin.isVisible()) this.petWin.show();
      this.petWin.moveTop();
    }
    this.store.toggleExpanded();
  }

  destroyAll(): void {
    if (this.savePosTimer) clearTimeout(this.savePosTimer);
    if (this.blurTimer) clearTimeout(this.blurTimer);
    for (const win of [this.popoverWin, this.petWin]) {
      if (win && !win.isDestroyed()) {
        win.removeAllListeners();
        win.destroy();
      }
    }
    this.petWin = null;
    this.popoverWin = null;
  }

  private getDisplayWorkArea(rect: Rect): Rect {
    const disp = screen.getDisplayMatching(rect);
    return disp.workArea;
  }

  private configuredPetSize(snapshot: DesktopSnapshot): Size {
    return computePetSize(
      snapshot.activePet?.default_size ?? { width: 160, height: 160 },
      snapshot.scale,
    );
  }

  private syncPetSize(snapshot: DesktopSnapshot): void {
    if (!this.petWin || this.petWin.isDestroyed()) return;
    const target = this.configuredPetSize(snapshot);
    const cur = this.petWin.getBounds();
    if (cur.width !== target.width || cur.height !== target.height) {
      const next = clampToWorkArea(
        { x: cur.x, y: cur.y, width: target.width, height: target.height },
        this.getDisplayWorkArea(cur),
      );
      this.petWin.setBounds(next);
      this.repositionPopover(snapshot.popoverMode);
    }
  }

  private syncPopoverVisibility(snapshot: DesktopSnapshot): void {
    if (!this.popoverWin || this.popoverWin.isDestroyed()) return;
    const mode = snapshot.popoverMode;
    if (mode === "collapsed") {
      if (this.popoverWin.isVisible()) {
        this.popoverWin.hide();
      }
      return;
    }

    // Set sensible baseline width per mode before ResizeObserver refines height
    if (mode === "bubble" && this.lastPopoverSize.width > 320) {
      this.lastPopoverSize = { width: 300, height: 100 };
    } else if (mode === "approval") {
      this.lastPopoverSize = { width: 340, height: Math.max(210, this.lastPopoverSize.height) };
    } else if (mode === "expanded" && this.lastPopoverSize.width < 340) {
      this.lastPopoverSize = { width: 360, height: 148 };
    }

    this.repositionPopover(mode);
    if (!this.popoverWin.isVisible()) {
      if (mode === "expanded" || mode === "approval") {
        this.popoverWin.show();
        this.popoverWin.focus();
      } else {
        this.popoverWin.showInactive();
      }
    }
  }

  private repositionPopover(mode: PopoverMode): void {
    if (
      mode === "collapsed" ||
      !this.petWin ||
      this.petWin.isDestroyed() ||
      !this.popoverWin ||
      this.popoverWin.isDestroyed()
    ) {
      return;
    }
    const petBounds = this.petWin.getBounds();
    const workArea = this.getDisplayWorkArea(petBounds);
    const target = computePopoverBounds(petBounds, this.lastPopoverSize, mode, workArea);
    this.popoverWin.setBounds(target);
  }

  private scheduleBlurCollapse(): void {
    if (this.blurTimer) clearTimeout(this.blurTimer);
    this.blurTimer = setTimeout(() => {
      this.blurTimer = null;
      if (!this.store.shouldDismissOnBlur(this.blurFlags)) {
        return;
      }
      const petFocused = Boolean(this.petWin && !this.petWin.isDestroyed() && this.petWin.isFocused());
      const popFocused = Boolean(
        this.popoverWin && !this.popoverWin.isDestroyed() && this.popoverWin.isFocused(),
      );
      if (!petFocused && !popFocused) {
        this.store.setPopoverMode("collapsed");
      }
    }, 150);
  }
}

export function resolvePreloadPath(): string {
  return path.join(__dirname, "..", "preload", "index.js");
}
