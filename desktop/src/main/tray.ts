import fs from "node:fs";
import path from "node:path";
import { Menu, Tray, nativeImage, type MenuItemConstructorOptions } from "electron";
import type { DesktopSnapshot } from "../shared/types";

export interface TrayCallbacks {
  onToggleChat: () => void;
  onShowApprovals: () => void;
  onToggleSleep: (sleeping: boolean) => void;
  onToggleMute: (muted: boolean) => void;
  onToggleAlwaysOnTop: (value: boolean) => void;
  onSetScale: (scale: number) => void;
  onSelectPet: (petId: string) => void;
  onInstallPreset: (presetId: string) => void;
  onSelectTheme: (themeId: string) => void;
  onQuitUiOnly: () => void;
  onQuitAndStopDaemon: () => void;
}

const SCALE_OPTIONS = [0.75, 1.0, 1.25, 1.5];

export class TrayController {
  private tray: Tray | null = null;
  private ownsDaemon = false;

  constructor(private readonly callbacks: TrayCallbacks) {}

  init(ownsDaemon: boolean): void {
    this.ownsDaemon = ownsDaemon;
    const iconPath = path.join(__dirname, "..", "..", "assets", "tray-icon.png");
    const icon = fs.existsSync(iconPath)
      ? nativeImage.createFromPath(iconPath)
      : nativeImage.createEmpty();
    try {
      this.tray = new Tray(icon);
      this.tray.setToolTip("Global Workspace Agents");
      this.tray.on("click", () => {
        this.callbacks.onToggleChat();
      });
    } catch {
      // Headless Linux Xvfb without StatusNotifierWatcher may not support Tray
      this.tray = null;
    }
  }

  buildMenu(snapshot: DesktopSnapshot): Menu {
    const items: MenuItemConstructorOptions[] = [
      {
        label: snapshot.popoverMode === "expanded" ? "收起对话" : "打开对话",
        click: () => this.callbacks.onToggleChat(),
      },
    ];

    if (snapshot.pendingApprovals.length > 0) {
      items.push({
        label: `待审批请求 (${snapshot.pendingApprovals.length})`,
        click: () => this.callbacks.onShowApprovals(),
      });
    }

    const petItems: MenuItemConstructorOptions[] = snapshot.pets.map((p) => ({
      label: p.name || p.id,
      type: "radio",
      checked: p.id === snapshot.ui.active_pet,
      click: () => this.callbacks.onSelectPet(p.id),
    }));
    if (petItems.length > 0) {
      petItems.push({ type: "separator" });
    }
    petItems.push({
      label: "安装预设：dsh-whale (MIT)",
      click: () => this.callbacks.onInstallPreset("dsh-whale"),
    });

    const themeItems: MenuItemConstructorOptions[] = snapshot.themes.map((t) => ({
      label: t.name || t.id,
      type: "radio",
      checked: t.id === snapshot.ui.active_theme,
      click: () => this.callbacks.onSelectTheme(t.id),
    }));

    items.push(
      { type: "separator" },
      {
        label: snapshot.ui.sleeping ? "唤醒 (Wake)" : "休眠模式 (Sleep)",
        click: () => this.callbacks.onToggleSleep(!snapshot.ui.sleeping),
      },
      {
        label: snapshot.ui.muted ? "取消静音 (Unmute)" : "静音 (Mute TTS)",
        click: () => this.callbacks.onToggleMute(!snapshot.ui.muted),
      },
      {
        label: "窗口置顶",
        type: "checkbox",
        checked: snapshot.alwaysOnTop,
        click: () => this.callbacks.onToggleAlwaysOnTop(!snapshot.alwaysOnTop),
      },
      {
        label: "缩放比例",
        submenu: SCALE_OPTIONS.map((s) => ({
          label: `${Math.round(s * 100)}%`,
          type: "radio" as const,
          checked: Math.abs(snapshot.scale - s) < 0.01,
          click: () => this.callbacks.onSetScale(s),
        })),
      },
      {
        label: "宠物皮肤",
        submenu: petItems,
      },
      {
        label: "外观主题",
        submenu: themeItems.length > 0 ? themeItems : [{ label: "default-light", enabled: false }],
      },
      { type: "separator" },
      {
        label: "退出桌宠（保持后台运行）",
        click: () => this.callbacks.onQuitUiOnly(),
      },
    );

    if (this.ownsDaemon) {
      items.push({
        label: "退出并停止后台 Daemon",
        click: () => this.callbacks.onQuitAndStopDaemon(),
      });
    }

    return Menu.buildFromTemplate(items);
  }

  update(snapshot: DesktopSnapshot): void {
    if (!this.tray) return;
    this.tray.setContextMenu(this.buildMenu(snapshot));
  }

  popupContextMenu(snapshot: DesktopSnapshot): void {
    this.buildMenu(snapshot).popup();
  }

  destroy(): void {
    this.tray?.destroy();
    this.tray = null;
  }
}
