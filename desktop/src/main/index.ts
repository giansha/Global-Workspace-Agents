import path from "node:path";
import { app, protocol } from "electron";
import { isActivityRound, RECENT_ACTIVITY_LIMIT, type ActivityFeed } from "../shared/activity";
import type {
  ApprovalItem,
  PetManifest,
  PetState,
  ThemeManifest,
  UIConfig,
} from "../shared/types";
import { DualStateStore } from "../shared/state-machine";
import { DaemonController, normalizeCanonicalPath, type DaemonOptions } from "./daemon";
import { computeInstanceId, InstanceStore } from "./instance-store";
import { registerIpcHandlers } from "./ipc";
import { registerDesktopProtocol } from "./protocol";
import { TrayController } from "./tray";
import { resolvePreloadPath, WindowManager } from "./windows";

// Must be called before app.whenReady()
protocol.registerSchemesAsPrivileged([
  {
    scheme: "gwa-desktop",
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      stream: true,
      corsEnabled: true,
    },
  },
]);

if (process.platform === "linux") {
  app.commandLine.appendSwitch("enable-transparent-visuals");
  if (process.env.GWA_DESKTOP_SOFTWARE_GL === "1") {
    app.commandLine.appendSwitch("disable-gpu-compositing");
  }
}

interface ParsedCliArgs extends DaemonOptions {
  scale?: number;
}

function parseCliArgs(argv: string[]): ParsedCliArgs {
  const out: ParsedCliArgs = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--url" && argv[i + 1]) {
      out.url = argv[++i];
    } else if (arg.startsWith("--url=")) {
      out.url = arg.slice("--url=".length);
    } else if (arg === "--agent-home" && argv[i + 1]) {
      out.agentHome = argv[++i];
    } else if (arg.startsWith("--agent-home=")) {
      out.agentHome = arg.slice("--agent-home=".length);
    } else if (arg === "--port" && argv[i + 1]) {
      out.port = Number(argv[++i]);
    } else if (arg.startsWith("--port=")) {
      out.port = Number(arg.slice("--port=".length));
    } else if (arg === "--scale" && argv[i + 1]) {
      out.scale = Number(argv[++i]);
    } else if (arg.startsWith("--scale=")) {
      out.scale = Number(arg.slice("--scale=".length));
    } else if (arg === "--no-spawn") {
      out.noSpawn = true;
    }
  }
  return out;
}

const VALID_PET_STATES = new Set<PetState>([
  "idle",
  "thinking",
  "exploring",
  "talking",
  "proactive",
  "approval",
  "sleeping",
  "dragging",
]);

function normalizePetState(raw: unknown): PetState {
  if (typeof raw === "string" && VALID_PET_STATES.has(raw as PetState)) {
    return raw as PetState;
  }
  return "idle";
}

async function main(): Promise<void> {
  const args = parseCliArgs(process.argv.slice(1));
  const instanceKey = args.url
    ? args.url.replace(/\/+$/, "")
    : normalizeCanonicalPath(args.agentHome || "./agent_home");
  const instanceId = computeInstanceId(instanceKey);

  await app.whenReady();

  const instanceStore = new InstanceStore(app.getPath("userData"), instanceId);
  if (!instanceStore.acquireInstanceLock()) {
    console.error(`GWA desktop instance already running for ${instanceKey}`);
    app.quit();
    return;
  }

  const prefs = instanceStore.loadPrefs();
  if (args.scale && Number.isFinite(args.scale) && args.scale > 0) {
    prefs.scale = args.scale;
    instanceStore.savePrefs({ scale: args.scale });
  }

  const daemon = new DaemonController(args);
  let daemonUrl = args.url?.replace(/\/+$/, "") ?? "";
  try {
    const conn = await daemon.ensureConnected();
    daemonUrl = conn.daemonUrl;
  } catch (err) {
    console.error("Failed to connect/start GWA daemon:", err);
    if (!args.url && !args.noSpawn) {
      instanceStore.releaseInstanceLock();
      app.exit(1);
      return;
    }
  }

  const rendererDir = path.join(__dirname, "..", "renderer");
  registerDesktopProtocol(rendererDir, () => daemonUrl);

  const store = new DualStateStore({
    daemonBaseUrl: "gwa-desktop://app/daemon",
    agentHome: daemon.resolvedAgentHome,
    scale: prefs.scale,
    alwaysOnTop: prefs.alwaysOnTop,
  });

  const windows = new WindowManager(store, instanceStore, resolvePreloadPath());

  const daemonFetch = async (subpath: string, init?: RequestInit): Promise<Response> => {
    return await fetch(`${daemonUrl}${subpath}`, init);
  };

  let activityRequest = 0;
  const refreshActivity = async (): Promise<void> => {
    if (!daemonUrl) return;
    const request = ++activityRequest;
    try {
      const resp = await daemonFetch("/api/activity?limit=" + RECENT_ACTIVITY_LIMIT, {
        signal: AbortSignal.timeout(4000),
      });
      if (request !== activityRequest) return;
      if (resp.status === 404) {
        store.markActivityUnsupported();
      } else if (resp.ok) {
        const feed = (await resp.json()) as ActivityFeed;
        if (request === activityRequest && Array.isArray(feed?.rounds)) {
          store.setActivityFeed({ ...feed, rounds: feed.rounds.filter(isActivityRound) });
        }
      }
    } catch {
      // The last known activity stays readable while the daemon reconnects.
    }
  };

  const refreshDaemonState = async (): Promise<void> => {
    if (!daemonUrl) return;
    void refreshActivity();
    try {
      const [petsResp, themesResp, uiResp, stateResp, apprResp] = await Promise.all([
        daemonFetch("/api/pets"),
        daemonFetch("/api/themes"),
        daemonFetch("/api/ui/config"),
        daemonFetch("/api/state"),
        daemonFetch("/api/approvals?status=pending"),
      ]);
      if (!petsResp.ok || !themesResp.ok || !uiResp.ok) {
        store.setOnline(false);
        return;
      }
      const petsData = (await petsResp.json()) as { pets: PetManifest[] };
      const themesData = (await themesResp.json()) as { themes: ThemeManifest[] };
      const uiData = (await uiResp.json()) as UIConfig;
      store.setCatalog(petsData.pets ?? [], themesData.themes ?? [], uiData);

      if (stateResp.ok) {
        const st = (await stateResp.json()) as { pet_state?: string };
        store.setServerPetState(normalizePetState(st.pet_state));
      }
      if (apprResp.ok) {
        const ap = (await apprResp.json()) as { approvals?: ApprovalItem[] };
        store.setPendingApprovals(ap.approvals ?? []);
      }
      store.setOnline(true);
    } catch {
      store.setOnline(false);
    }
  };

  const ackDialogue = async (id: number): Promise<void> => {
    try {
      await daemonFetch("/api/dialogue/ack", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ ids: [id] }),
      });
    } catch {
      // Best-effort ack
    }
  };

  const installPreset = async (presetId: string): Promise<{ ok: boolean; error?: string }> => {
    try {
      const resp = await daemonFetch("/api/pets/install-preset", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ preset: presetId, activate: true }),
      });
      if (!resp.ok) {
        const txt = await resp.text();
        return { ok: false, error: txt };
      }
      await refreshDaemonState();
      return { ok: true };
    } catch (err) {
      return { ok: false, error: String(err) };
    }
  };

  let sseAbort: AbortController | null = null;
  let shuttingDown = false;

  const quitApp = async (stopDaemon: boolean): Promise<void> => {
    if (shuttingDown) return;
    shuttingDown = true;
    sseAbort?.abort();
    tray.destroy();
    windows.destroyAll();
    if (stopDaemon) {
      await daemon.stopManagedDaemon();
    }
    instanceStore.releaseInstanceLock();
    app.quit();
  };

  const tray = new TrayController({
    onToggleChat: () => windows.focusPetAndToggle(),
    onShowApprovals: () => store.setPopoverMode("approval"),
    onToggleSleep: (sleeping) => {
      void daemonFetch(sleeping ? "/api/control/sleep" : "/api/control/wake", {
        method: "POST",
      }).then(() => refreshDaemonState());
    },
    onToggleMute: (muted) => {
      void daemonFetch(muted ? "/api/control/mute" : "/api/control/unmute", {
        method: "POST",
      }).then(() => refreshDaemonState());
    },
    onToggleAlwaysOnTop: (value) => windows.setAlwaysOnTop(value),
    onSetScale: (scale) => windows.setScale(scale),
    onSelectPet: (petId) => {
      void daemonFetch("/api/ui/config", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ active_pet: petId }),
      }).then(() => refreshDaemonState());
    },
    onInstallPreset: (presetId) => {
      void installPreset(presetId);
    },
    onSelectTheme: (themeId) => {
      void daemonFetch("/api/ui/config", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ active_theme: themeId }),
      }).then(() => refreshDaemonState());
    },
    onQuitUiOnly: () => {
      void quitApp(false);
    },
    onQuitAndStopDaemon: () => {
      void quitApp(true);
    },
  });

  registerIpcHandlers({
    store,
    windows,
    tray,
    ackDialogue,
    installPreset,
    refreshDaemonState,
  });

  store.subscribe((snapshot) => {
    windows.broadcast(snapshot);
    tray.update(snapshot);
  });

  tray.init(daemon.ownsDaemon);
  windows.createWindows();
  await refreshDaemonState();

  // Resilient single SSE subscription to GET /api/events
  const handleSseEvent = (eventType: string, payload: Record<string, unknown>): void => {
    if (eventType === "activity_updated") {
      if (isActivityRound(payload)) {
        store.upsertActivityRound(payload);
        if (payload.status !== "running") void refreshActivity();
      }
    } else if (eventType === "pet_state") {
      const nextState = normalizePetState(payload.state);
      store.setServerPetState(nextState);
      if (nextState !== "approval" && store.getSnapshot().pendingApprovals.length > 0) {
        void refreshDaemonState();
      }
    } else if (eventType === "ui_config_updated") {
      store.setUIConfig({
        active_pet: typeof payload.active_pet === "string" ? payload.active_pet : undefined,
        active_theme: typeof payload.active_theme === "string" ? payload.active_theme : undefined,
        muted: typeof payload.muted === "boolean" ? payload.muted : undefined,
        sleeping: typeof payload.sleeping === "boolean" ? payload.sleeping : undefined,
      });
      void refreshDaemonState();
    } else if (eventType === "proactive_message") {
      const content = typeof payload.content === "string" ? payload.content : "";
      const id = typeof payload.id === "number" ? payload.id : null;
      const audioUrl =
        typeof payload.audio_url === "string"
          ? `gwa-desktop://app/daemon${payload.audio_url}`
          : null;
      if (content) {
        store.showTransientBubble({ id, text: content, audioUrl, proactive: true });
      }
    } else if (eventType === "permission_requested") {
      const item: ApprovalItem = {
        id: String(payload.approval_id ?? payload.id ?? ""),
        tool_name: String(payload.tool_name ?? ""),
        args_json:
          typeof payload.args_json === "string"
            ? payload.args_json
            : JSON.stringify(payload.args ?? {}),
        channel: String(payload.channel ?? "chat"),
        status: "pending",
        reason: String(payload.reason ?? "Tool execution requires approval"),
      };
      if (item.id) {
        store.upsertPendingApproval(item);
      }
    } else if (eventType === "permission_resolved") {
      const id = String(payload.approval_id ?? payload.id ?? "");
      if (id) {
        store.removeApproval(id);
      }
    }
  };

  const startSseLoop = async (): Promise<void> => {
    const backoffs = [1000, 2000, 5000];
    let attempt = 0;
    while (!shuttingDown) {
      if (!daemonUrl) {
        await new Promise((r) => setTimeout(r, 1500));
        continue;
      }
      sseAbort = new AbortController();
      try {
        const resp = await fetch(`${daemonUrl}/api/events`, {
          headers: { accept: "text/event-stream" },
          signal: sseAbort.signal,
        });
        if (!resp.ok || !resp.body) {
          throw new Error(`SSE HTTP ${resp.status}`);
        }
        attempt = 0;
        store.setOnline(true);
        void refreshDaemonState();

        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let curEvent = "message";
        let dataLines: string[] = [];

        while (!shuttingDown) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split(/\r?\n/);
          buffer = lines.pop() ?? "";
          for (const line of lines) {
            if (line === "") {
              if (dataLines.length > 0) {
                const raw = dataLines.join("\n");
                try {
                  const parsed = JSON.parse(raw) as Record<string, unknown>;
                  handleSseEvent(curEvent, parsed);
                } catch {
                  // Ignore keep-alive / non-JSON SSE frames
                }
                curEvent = "message";
                dataLines = [];
              }
            } else if (line.startsWith("event:")) {
              curEvent = line.slice(6).trim();
            } else if (line.startsWith("data:")) {
              dataLines.push(line.slice(5).trim());
            }
          }
        }
        if (!shuttingDown) throw new Error("Daemon event stream closed");
      } catch {
        if (shuttingDown) break;
        store.setOnline(false);
        const delay = backoffs[Math.min(attempt, backoffs.length - 1)];
        attempt += 1;
        await new Promise((r) => setTimeout(r, delay));
      }
    }
  };

  void startSseLoop();

  app.on("before-quit", () => {
    instanceStore.releaseInstanceLock();
  });

  app.on("window-all-closed", () => {
    // Keep alive in tray unless quit explicitly
  });
}

void main();
