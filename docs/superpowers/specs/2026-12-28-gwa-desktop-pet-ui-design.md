# Global Workspace Agents (GWA) v2.2 — Cross-Platform Floating Desktop Pet UI Design

**Date:** 2026-12-28  
**Status:** Approved  
**Target Branch:** `v2.2/desktop-pet-ui` (branched from `main` at Stage 1 `v2.1` completion)  
**Prerequisite:** Stage 1 Compact Agent Harness (`gwa` v2.1.0, merged on `main`)

---

## 1. Intent & Why

Stage 1 (`v2.1`) upgraded GWA into a compact, self-contained autonomous cognitive harness with unified tool permissions, MCP, `SKILL.md` skills, pet/theme asset registries, multimodal vision, and pluggable STT/TTS voice (including native DashScope `qwen3-tts-flash` + `qwen3.8-omni-flash`).

However, interacting with an autonomous cognitive agent purely through a terminal (`gwa chat`) hides its most distinctive quality: **presence**. An agent that keeps thinking, exploring, and deciding when to reach out feels fundamentally different when it lives unobtrusively on the user's desktop—breathing quietly while idle, bubbling when thinking, tapping the screen when it has something worth sharing, popping a concise confirmation card when it wants to run a sensitive tool, and accepting quick text, pasted images, screenshots, or voice messages with zero friction.

Stage 2 builds a **thin, cross-platform (macOS / Windows / Linux) transparent floating desktop pet UI** (`desktop/`) inspired by [`PC2005-cloud/dsh-pet`](https://github.com/PC2005-cloud/dsh-pet) and the user's minimalist reference aesthetic, cleanly decoupled from GWA's Python cognitive runtime via Stage 1's HTTP/SSE and asset control planes.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Minimalist Dual-State Floating Experience:**
   - **Collapsed state:** Only the frameless transparent animated pet rests on the desktop (draggable, resizable, always-on-top toggleable). When GWA reaches out proactively or finishes a reply while collapsed, a single lightweight rounded speech bubble floats next to/above the pet and auto-fades unless hovered or playing audio.
   - **Expanded state:** Clicking the pet opens a compact, themeable floating card right beside the pet—pairing a scrollable recent dialogue strip (text, image thumbnails, audio replay pills) with a clean bottom composer (`说点什么…` + Image, Screenshot, and Voice icon buttons), collapsing cleanly on outside click or `Esc`.
   - **Priority Approval Card:** Pending tool permission requests (`permission_requested` SSE / `GET /api/approvals`) surface immediately in a dedicated confirmation card (`允许一次` / `记住规则` / `拒绝`) that does not silently auto-dismiss on outside click.
2. **Full Multimodal & Voice Companion Loop:**
   - Upload, paste (`Ctrl/Cmd+V`), or drag-and-drop images; capture desktop screenshots via Electron `desktopCapturer` (temporarily hiding pet/popover windows so they do not obscure the capture); record microphone audio in-process as universal 16 kHz mono 16-bit WAV (pure Web Audio API, zero `ffmpeg` requirement) and stream through `POST /api/voice/chat` with live transcript, streaming tokens, and automatic TTS audio playback (honoring `muted`).
3. **Declarative Skin & Theme Hot-Reload + `dsh-pet` Curated Preset:**
   - Render both transparent VP9 `.webm` animations (`<video autoplay loop muted playsinline>`) and `.gif` / `.webp` / `.png` / `.svg` sprites from Stage 1's `/api/pets/{id}/assets/...`, switching smoothly on live `pet_state` SSE events (`idle`, `thinking`, `exploring`, `talking`, `proactive`, `approval`, `sleeping`, plus local `dragging`).
   - Apply `/api/themes/{id}/css` dynamically with hot reload on `ui_config_updated` SSE.
   - Provide an on-demand curated preset installer (`gwa pet install-preset dsh-whale` + `POST /api/pets/install-preset` + tray/UI button) reusing 8 core MIT-licensed `.webm` clips (~3.3 MB total) from `PC2005-cloud/dsh-pet` with full MIT license attribution, plus offline `--from-dir` import from a local clone.
4. **Managed Daemon & Multi-Instance Support:**
   - Single-command launcher (`gwa desktop [--agent-home PATH] [--url URL] [--port PORT]`) that either attaches to an existing/remote/Docker daemon (`--url`) or automatically spawns and manages a local `gwa daemon` for the chosen `AGENT_HOME`.
   - Each `AGENT_HOME` directory represents one independent autonomous individual; multiple desktop pets can run concurrently with isolated window positions, scales, and tray entries.
5. **End-to-End Automated GUI Verification on Linux Xvfb:**
   - Verifiable locally in CI and headless Linux VMs via 3 layers: Python backend tests, Vitest renderer/geometry unit tests, and real Electron dual-window Playwright E2E tests running on `DISPLAY=:99` (`Xvfb`) with visual screenshots.

### Non-Goals
- No bulky IDE-style dashboard, full MCP/Skill code editor, or multi-persona switcher inside the pet UI (persona cards remain directory-based via `AGENT_HOME/SELF.md`; external agents and `gwa` CLI manage MCP/skills/rules).
- No Electron packaging/code-signing pipeline for Apple Notarization or Windows EV certificates in Stage 2 (developer/source launch via `gwa desktop` and `npm run build` / `electron-builder` unpacked targets are in scope; signed store installers are deferred).
- No bundling 50 MB+ of upstream `dsh-pet` media directly inside the GWA Git repository.
- No wake-word / always-listening background hotword detection (voice recording is explicitly user-triggered via click or push-to-talk).

### Anti-Goals (Failure Conditions Even If Code Compiles)
- **Desktop obstruction:** Invisible transparent regions around the pet blocking mouse clicks on underlying apps or desktop icons.
- **Unsecured localhost bridge:** Disabling `webSecurity`, enabling `nodeIntegration`, or adding wildcard `CORS: *` / `"null"` origin on the local daemon API (which would let arbitrary browser tabs control the user's local agent).
- **Codec breakage on DashScope / Whisper:** Sending browser-specific `audio/webm;codecs=opus` blobs that fail on DashScope `qwen3.8-omni-flash` or requiring users to install `ffmpeg`.
- **Killing background cognition by accident:** Closing the pet UI window silently terminating a user's external daemon without explicit user intent.

---

## 3. Constraints & Cross-Platform Realities

1. **Platforms:** macOS, Windows 10/11, and Linux (X11 + Wayland/XWayland).
2. **Electron Security Baseline:** Every `BrowserWindow` uses `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, and strict `preload` IPC allowlists.
3. **Custom Privileged App Origin & Same-Origin Proxy *(Builder Call #1)*:** Renderer files are served by Electron's main process over a custom privileged scheme (`gwa-desktop://app/...`, registered with `secure: true`, `standard: true`, `supportFetchAPI: true`, `stream: true`) instead of `file://` (`origin: null`). All daemon requests from the renderer target same-origin `gwa-desktop://app/daemon/*`, which Electron's main process streams directly to the configured `daemonUrl` via `protocol.handle` + `net.fetch`. This eliminates Mixed Content and Private Network Access blocks for both local loopback and non-loopback LAN/Tailscale/Docker plain `http://` `--url` targets while keeping `webSecurity: true` intact. In addition, `gwa/runtime/server.py` adds strict loopback `CORSMiddleware` (`http://127.0.0.1:*` / `http://localhost:*` and `gwa-desktop://app`) to support standalone Vite browser dev preview.
4. **Universal Audio Input Without `ffmpeg`:** Microphone audio is captured via Web Audio API (`AudioContext` + `AudioWorkletNode`, with `ScriptProcessorNode` fallback if needed), downsampled to 16 kHz mono 16-bit PCM, and wrapped in a standard RIFF `audio/wav` header in TypeScript (~50 LOC). This works identically with `DashScopeSTT` (`qwen3.8-omni-flash`), `OpenAICompatSTT` (Whisper), and local STT servers.
5. **Licensing:** Reused animations from `PC2005-cloud/dsh-pet` are MIT-licensed (`Copyright (c) 2026 PC2005-cloud`). Every installed `dsh-whale` preset directory MUST include a verbatim `LICENSE.txt` and attribution metadata in `manifest.json`.
6. **Backward Compatibility:** All 123 existing Stage 1 Python tests and every existing v2.0/v2.1 CLI and HTTP contract remain 100% intact.

---

## 4. Approaches Considered & Selected

### Option A (Selected): Lightweight Dual-Window Electron Client (`desktop/`) + Optional Managed Daemon + `dsh-whale` On-Demand Preset Installer
- **Summary:** Two lightweight frameless transparent `BrowserWindow`s coordinated by Electron's main process—a tight **Pet Window** (sized strictly to the pet sprite, zero transparent-hit-zone bleed) and a dynamic **Popover Window** (anchored beside/above the pet with display work-area clamping for speech bubble, dual-state chat card, and approval card). Renderer built in lightweight TypeScript + Vite + vanilla DOM/CSS (zero heavy framework overhead, native CSS theme injection). Launched via `gwa desktop` (auto-spawns or attaches to `gwa daemon`), with `gwa pet install-preset dsh-whale` fetching 8 MIT `.webm` clips on demand.
- **Trade-offs:** Requires Electron runtime (~120–180 MB local dependency in `desktop/node_modules`), identical to `dsh-pet`. In exchange, it delivers reliable cross-platform VP9 `.webm` alpha transparency, clean click-through, native `desktopCapturer` screenshots, system tray, multi-instance isolation, and verifiable headless Linux Xvfb E2E testing.

### Option B (Rejected): Single Large Transparent Electron Window
- **Summary:** Render both the pet and the floating chat/approval cards inside one oversized transparent `BrowserWindow`, toggling `setIgnoreMouseEvents(true, { forward: true })` via pointer hit-testing.
- **Why Rejected:** High-frequency hit-testing over transparent areas is notoriously brittle on Linux X11/Wayland and multi-DPI Windows setups, frequently intercepting clicks meant for underlying windows or lagging during drags.

### Option C (Rejected): Tauri (Rust + OS Native WebView)
- **Summary:** Smaller packaged binary (~10 MB) backed by macOS WKWebView, Windows WebView2, and Linux WebKitGTK.
- **Why Rejected:** macOS WKWebView does **not** natively support VP9 `.webm` alpha transparency (requiring an extra HEVC-with-alpha `.mov` transcoding pipeline like `dsh-pet`'s separate workflow), and desktop screenshot/audio capture APIs diverge sharply across OS WebViews. Directly conflicts with clean cross-platform reuse of `dsh-pet`'s `.webm` assets.

---

## 5. Architecture & Detailed Design

### 5.1 Repository Layout

```text
Global-Workspace-Agents/
├── gwa/
│   ├── assets/
│   │   ├── manager.py             # Existing AssetManager (unchanged contract)
│   │   └── presets.py             # NEW: curated preset registry + dsh-whale installer (HTTP & --from-dir)
│   ├── cli/
│   │   └── harness_cmds.py        # Additive: `gwa pet install-preset`, `gwa desktop`
│   └── runtime/
│       └── server.py              # Additive: strict loopback + gwa-desktop://app CORS, POST /api/pets/install-preset
├── desktop/                       # NEW: Thin Electron companion UI package (TypeScript + Vite)
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   ├── playwright.config.ts
│   ├── src/
│   │   ├── main/
│   │   │   ├── index.ts           # Entrypoint, CLI arg parsing, custom gwa-desktop://app protocol
│   │   │   ├── daemon.ts          # Attach or spawn managed `gwa daemon` + health check + graceful shutdown
│   │   │   ├── instance-store.ts  # Per-instance persisted prefs (x, y, scale, alwaysOnTop, dockSide)
│   │   │   ├── windows.ts         # Dual BrowserWindow lifecycle (petWin + popoverWin) & drag coordination
│   │   │   ├── geometry.ts        # Pure work-area clamping, popover anchor & edge-flip calculator
│   │   │   ├── capture.ts         # Screen capture via desktopCapturer (temporarily hides pet+popover)
│   │   │   ├── tray.ts            # Cross-platform system tray & right-click context menus
│   │   │   └── ipc.ts             # Strictly typed IPC handlers between preload and main
│   │   ├── preload/
│   │   │   └── index.ts           # contextBridge API (`window.gwaDesktop`)
│   │   ├── shared/
│   │   │   ├── types.ts           # Shared state, SSE event, UI config, and IPC contracts
│   │   │   └── state-machine.ts   # Pure dual-state UI controller & sprite state resolver
│   │   └── renderer/
│   │       ├── pet.html           # Pet Window markup
│   │       ├── pet.ts             # Sprite player (<video> / <img>), drag vs click, badge indicator
│   │       ├── pet.css            # Zero-chrome transparent pet layout
│   │       ├── popover.html       # Popover Window markup
│   │       ├── popover.ts         # Transient bubble, dual-state chat card, approval card, theme injector
│   │       ├── popover.css        # Base structural styles consuming --gwa-* CSS variables
│   │       ├── api-client.ts      # Typed HTTP + SSE client (/api/events, /api/chat, /api/voice/chat, etc.)
│   │       └── audio-recorder.ts  # Pure Web Audio API 16 kHz mono WAV recorder + playback manager
│   └── tests/
│       ├── unit/                  # Vitest unit tests (geometry, state-machine, wav-encoder, api-client)
│       └── e2e/                   # Playwright `_electron` real-window E2E tests under Xvfb
└── tests/
    └── test_desktop_presets_and_cors.py  # Python unit tests for presets, CORS, and `gwa desktop` arg resolution
```

---

### 5.2 Dual-Window Architecture & Geometry Coordinator

#### Pet Window (`petWin`)
- **Window flags:** `transparent: true`, `frame: false`, `resizable: false`, `hasShadow: false`, `skipTaskbar: true`, `alwaysOnTop: true` (configurable), `backgroundColor: '#00000000'`.
- **Sizing:** `width = round(manifest.default_size.width * scale)`, `height = round(manifest.default_size.height * scale)` (clamped to `[96, 360]`, default `scale = 1.0`, presets `0.75 / 1.0 / 1.25 / 1.5`). Because `petWin` tightly wraps the sprite, no invisible dead zone blocks surrounding desktop icons.
- **Drag vs. Click Semantics:**
  - Pointer down records start screen coordinates `(startX, startY)`.
  - Movement exceeding `5px` enters **drag mode**: pet sprite temporarily switches to `dragging` state (falling back to `idle` if the active pet pack has no `dragging` animation), main process moves `petWin` in lockstep with cursor and repositions `popoverWin` if visible, and persists final `(x, y)` on pointer up (debounced 250 ms).
  - Pointer up within `<= 5px` (left button) toggles the **Expanded Chat Card** (or opens the pending Approval Card if one is active).
  - Right-click opens the native Electron context menu (via IPC) with quick actions.
- **Linux Transparency Guard:** On Linux, pass `--enable-transparent-visuals` (and `--disable-gpu-compositing` only if needed via env flag `GWA_DESKTOP_SOFTWARE_GL=1`) and keep `backgroundColor: '#00000000'` so both composited desktops and Xvfb render cleanly.

#### Popover Window (`popoverWin`)
- **Window flags:** `transparent: true`, `frame: false`, `resizable: false`, `hasShadow: false`, `skipTaskbar: true`, `alwaysOnTop: true`, `show: false`, `backgroundColor: '#00000000'`.
- **Dynamic Size by Active Surface:**
  - **Collapsed:** hidden (`popoverWin.hide()`).
  - **Transient Speech Bubble:** compact auto-height (`width: 300px`, `height: 64..180px`, measured via ResizeObserver + IPC `resizePopover`).
  - **Priority Approval Card:** focused compact card (`width: 340px`, `height: 180..280px`).
  - **Expanded Dual-State Chat Card:** compact floating card matching the reference aesthetic (`width: 360px`, `height: 420px` when history is visible, or `128px` minimal composer height when dialogue is empty and expands smoothly as messages arrive).
- **Anchor & Work-Area Clamping (`geometry.ts`):**
  - Default placement for **Expanded Chat Card**: to the **right** of `petWin` with `12px` gap, vertically aligned to the pet's center-bottom (matching the user's reference screenshot). If insufficient horizontal space exists on the current display's `workArea`, automatically flips to the **left** of `petWin`.
  - Default placement for **Transient Speech Bubble** & **Approval Card**: centered **above** `petWin` (`10px` gap); if too close to the top edge of `workArea`, flips to the side (right or left) or below.
  - Final `(x, y)` is strictly clamped inside the active display's `screen.getDisplayMatching(petBounds).workArea` so the popover never clips off-screen on single or multi-monitor setups.
- **Focus & Auto-Collapse Rules:**
  - `popoverWin` losing focus (`blur` event, with a `150ms` grace window so clicking `petWin` or a native file/capture dialog doesn't flicker) collapses the **Expanded Chat Card** back to **Collapsed** (unless a file dialog, screenshot capture, voice recording, or active approval card is in progress).
  - Pressing `Esc` inside `popoverWin` collapses the Expanded Chat Card (or dismisses a transient speech bubble); it does **not** auto-deny a pending approval.

---

### 5.3 Minimalist Dual-State UI & Multimodal Flows

#### Sprite Player (`pet.ts`)
- Receives active `PetManifest` + `pet_state` from `main` (which maintains the single SSE subscription to `GET /api/events` and broadcasts normalized state updates to both windows—avoiding duplicate SSE connections).
- State precedence (highest to lowest):
  1. Local `dragging` (while pointer drag active)
  2. Server `approval` (pending approval count > 0)
  3. Server `sleeping`
  4. Server `talking` (streaming reply or playing TTS audio)
  5. Server `proactive` (unacknowledged proactive outreach)
  6. Server `exploring` / `thinking`
  7. Server `idle`
- **Format Handling:**
  - `.webm`: `<video autoplay loop muted playsinline>` with smooth dual-element swap (preload next clip's `loadeddata` before swapping visibility to prevent flicker between states).
  - `.gif` / `.webp` / `.png` / `.svg`: `<img>` element.
  - Missing state in `manifest.states` transparently falls back to `manifest.states.idle[0]`.
- **Subtle Visual Badges on Pet:**
  - Small corner dot when `approval` pending (amber pulsing indicator) or unread `proactive` message exists (accent dot) or `sleeping` (`Zzz` subtle badge), keeping the pet uncluttered.

#### Transient Speech Bubble (Collapsed Surface)
- Triggered when `proactive_message` arrives while collapsed (and not `sleeping`), or when a reply finishes after the user collapsed the card.
- Shows: message text (clamped to ~4 lines with ellipsis), `[▶]` audio replay button if `audio_url` is present (and auto-plays audio once if `!ui.muted`), and `[×]` dismiss button (calling `POST /api/dialogue/ack` for proactive messages).
- Clicking the bubble body promotes immediately to the **Expanded Dual-State Chat Card** (and acks proactive outreach).
- Auto-fades after `12s` unless pointer is hovering over the bubble or TTS audio is currently playing (timer resets after playback finishes).

#### Expanded Dual-State Chat Card (`popover.ts`)
- **Top Section — Compact History Strip:**
  - Hydrates last 20 messages from `GET /api/dialogue?limit=20` on expand (and updates live on SSE).
  - Displays user & assistant bubbles cleanly styled by `--gwa-*` theme variables:
    - Image attachments render clickable inline thumbnails (`GET /api/media/{id}`).
    - Audio attachments render compact play/pause waveform pills (`GET /api/media/{id}`) showing optional STT transcript.
    - Active System 1 tool calls show subtle collapsible status pills (e.g., `🔧 web_search…`).
    - When `dialogue` is empty on a brand-new agent, hides the history pane so the card renders as the ultra-clean single rounded composer from the user's reference screenshot (`说点什么…` + 3 icons).
- **Middle Section — Staged Attachments Bar (visible only when attachments staged):**
  - Thumbnail chips with `[×]` remove button for uploaded/pasted/captured images.
- **Bottom Section — Minimal Composer (Reference Aesthetic):**
  - Auto-growing borderless textarea (`placeholder: "说点什么…"` / `"Say something…"`). `Enter` sends, `Shift+Enter` inserts newline, `Ctrl/Cmd+V` intercepts clipboard images and uploads via `POST /api/media/upload`. Drag-and-drop image files onto either `popoverWin` or `petWin` stages them immediately (and opens the card if dropped on `petWin`).
  - Bottom action bar:
    - Left 3 monochrome icon buttons (matching reference screenshot):
      1. **Image (`🖼`)**: opens file picker (`png/jpg/webp/gif`) → `POST /api/media/upload`.
      2. **Screenshot (`📷`)**: triggers IPC `captureScreen()` → main process temporarily hides `petWin` + `popoverWin`, waits 120 ms for compositor repaint, captures the display containing `petWin` via `desktopCapturer.getSources({ types: ['screen'], thumbnailSize })`, restores windows, and stages the PNG via `POST /api/media/upload`. (On macOS without Screen Recording permission, shows a concise actionable inline notice instead of crashing.)
      3. **Voice (`🎤`)**: click to start/stop recording (visual pulsing red ring + elapsed seconds timer; click `[×]` to cancel). On stop, encodes captured PCM to 16 kHz mono WAV and posts multipart `file` + staged `attachment_ids` + `speak=true` to `POST /api/voice/chat`. Streams `transcript` → `token` → `audio_ready` (auto-playing via HTML `<audio>` unless `muted`) → `done`. If daemon returns HTTP `501` (STT disabled), displays the backend's actionable configuration hint cleanly in the card.
    - Right subtle send button (appears/activates when text or attachment is ready) + compact mute/sleep status indicators in top-right micro-header when expanded.

#### Priority Permission Approval Card
- Driven by `permission_requested` SSE events and initial `GET /api/approvals?status=pending` sync on startup/reconnect.
- Automatically raises `popoverWin` in Approval mode (even if collapsed, and temporarily overlays above the Expanded Chat Card if open).
- Displays:
  - Header: `工具执行确认` + queue badge (`1 / N` if multiple pending) + channel tag (`对话` / `自主后台`).
  - Tool name (monospace) + concise formatted argument preview (e.g., `command: pytest tests/ -q` or truncated JSON `<= 240 chars`) + policy reason.
  - 3 buttons calling `POST /api/approvals/{id}/resolve`:
    - `允许一次` → `{ decision: "approve", remember: "once", resolved_by: "desktop" }`
    - `记住规则` → `{ decision: "approve", remember: "rule", resolved_by: "desktop" }`
    - `拒绝` → `{ decision: "deny", remember: "once", resolved_by: "desktop" }`
- Resolving advances to the next pending approval or restores the previous surface cleanly.

#### Dynamic CSS Theme Injection
- On startup and whenever `ui_config_updated` SSE reports a new `active_theme`, renderer fetches `GET /api/themes/{id}/css` and replaces `<style id="gwa-theme-style">` in `popoverWin` (falling back safely to built-in default light CSS variables if fetch fails).
- Built-in Stage 1 themes (`default-light` and `default-dark`) work immediately out of the box, and any custom CSS theme installed by an external agent via `gwa theme install/set` takes effect live without restarting the desktop app.

---

### 5.4 Managed Daemon Lifecycle, Multi-Instance & System Tray

#### Launch CLI (`gwa desktop`)
Additive Click command in `gwa/cli/harness_cmds.py`:
```bash
gwa desktop [--agent-home PATH] [--url URL] [--port PORT] [--scale FLOAT] [--no-spawn]
```
- **Resolution order for Electron app:**
  1. `GWA_DESKTOP_DIR` env var (if set)
  2. `<repo_root>/desktop` (editable/source checkout)
  - Verifies `node_modules/electron` and built `dist/` exist; if missing, prints a clear 2-line setup instruction (`cd desktop && npm install && npm run build`) with non-zero exit code.
- **Managed vs. Attached Daemon & Multi-Instance Port Discovery *(Builder Call #2)* (`desktop/src/main/daemon.ts`):**
  - **Runtime Port File (`$AGENT_HOME/daemon.port`):** `gwa/runtime/server.py` writes `$AGENT_HOME/daemon.port` (`{"host": "...", "port": 8765, "pid": 12345}`) on lifespan startup and removes it on clean shutdown (only if `pid` matches current process). `_daemon_base_url()` in `gwa/cli/harness_cmds.py` checks `$AGENT_HOME/daemon.port` first (if present and local PID is alive) before falling back to `config.toml` `daemon_host:daemon_port`, keeping CLI live sync (`gwa chat`, `gwa pet set`, `gwa theme set`, `gwa perm approve`) accurate even when an agent runs on an auto-selected port.
  - **Attached mode (`--url http://host:port` or `--no-spawn`):** Connects directly to the specified URL without spawning Python (via main's `gwa-desktop://app/daemon/*` proxy, supporting loopback, `https://`, and LAN/Tailscale/Docker plain `http://`). If unreachable, shows a subtle offline indicator on the pet/tray and retries `/api/health` with exponential backoff (`1s → 2s → 5s`).
  - **Managed mode (default when `--agent-home` given and `--url` omitted):**
    1. Resolves canonical `agentHome`. First checks `$AGENT_HOME/daemon.port`: if reachable and `GET /api/inspect` confirms the same resolved `agent_home`, attaches cleanly (`ownsDaemon = false`).
    2. Otherwise checks the configured `daemon_port` (from `--port` or `config.toml`, default `8765`):
       - If healthy AND `GET /api/inspect` matches `agentHome`, attaches (`ownsDaemon = false`).
       - If occupied by a **different** `agent_home` (or another service) and `--port` was not explicitly forced, automatically probes and selects the next free loopback port (`8766`, `8767`, …) so launching two different `AGENT_HOME` directories requires zero manual port flags! (If `--port` *was* explicitly passed and is occupied by another agent/service, fails fast with an actionable error.)
    3. Spawns `gwa daemon --agent-home <agentHome> --host 127.0.0.1 --port <selectedPort>` with stdout/stderr redirected to `<agentHome>/logs/daemon-desktop.log` (`ownsDaemon = true`), polling `/api/health` up to `15s`.
- **Multi-Instance Isolation (`instance-store.ts`):**
  - Computes deterministic `instanceId = sha256(agentHome || daemonUrl).slice(0, 12)`.
  - Stores window position `(x, y)`, `scale`, and `alwaysOnTop` in `<electronUserData>/instances/<instanceId>.json`.
  - Does **not** enforce a global Electron single-instance lock across different `instanceId`s—so running two different `AGENT_HOME` directories smoothly launches two independent floating pets on the same desktop with zero port collisions.
  - Per-instance duplicate guard: uses a lightweight lockfile `<electronUserData>/instances/<instanceId>.lock` (PID-checked) so accidentally launching the *exact same* `AGENT_HOME` twice warns cleanly instead of spawning duplicate windows.
- **System Tray & Context Menu (`tray.ts`):**
  - Left-click tray icon toggles the Expanded Chat Card (or brings the pet to front if buried).
  - Menu items (shared by tray menu & pet right-click menu):
    - `打开 / 收起对话`
    - `待审批请求 (N)` (visible when `N > 0`)
    - Separator
    - `休眠模式 (Sleep)` / `唤醒 (Wake)` → `POST /api/control/sleep|wake`
    - `静音 (Mute TTS)` / `取消静音` → `POST /api/control/mute|unmute`
    - `窗口置顶` (checkbox)
    - `缩放比例` submenu (`75%`, `100%`, `125%`, `150%`)
    - `宠物皮肤` submenu (lists `GET /api/pets`, checkmark on `active_pet`, click calls `PUT /api/ui/config`; plus `安装预设：dsh-whale (MIT)` calling `POST /api/pets/install-preset`)
    - `外观主题` submenu (lists `GET /api/themes`, checkmark on `active_theme`, click calls `PUT /api/ui/config`)
    - Separator
    - `退出桌宠（保持后台运行）` — exits Electron without killing daemon
    - `退出并停止后台 Daemon` — shown only when `ownsDaemon === true`; sends `SIGTERM` to managed child (with `3s` grace before `SIGKILL`) then exits.

---

### 5.5 Curated `dsh-whale` Preset & Additive Backend Glue

#### Curated `dsh-whale` Preset (`gwa/assets/presets.py`)
Reuses 8 MIT-licensed VP9 alpha `.webm` clips (~3.3 MB total) from `PC2005-cloud/dsh-pet` (`main` branch, pinned to a known commit SHA or default `main` with URL-encoded paths):

| GWA `pet_state` | Upstream `dsh-pet/assets/webm/` File | Local Filename in `animations/` | Approx Size |
| --- | --- | --- | --- |
| `idle` | `待机呼吸休闲.webm` | `idle.webm` | 441 KB |
| `thinking` | `工作状态-思考冒泡.webm` | `thinking.webm` | 408 KB |
| `exploring` | `工作状态-忙碌点按.webm` | `exploring.webm` | 475 KB |
| `talking` | `工作状态-雀跃庆祝.webm` | `talking.webm` | 488 KB |
| `proactive` | `原地敲击桌面互动.webm` | `proactive.webm` | 403 KB |
| `approval` | `工作状态-垂头叹气冒汗.webm` | `approval.webm` | 199 KB |
| `sleeping` | `原地小憩沉眠.webm` | `sleeping.webm` | 433 KB |
| `dragging` | `被鼠标拖拽悬空反馈.webm` | `dragging.webm` | 464 KB |

- **Installation Flow (`install_pet_preset`):**
  1. Stages downloads/copies into a temporary directory under `$AGENT_HOME/pets/.staging-<uuid>/`.
  2. Downloads (via `httpx.AsyncClient` / `httpx.Client` with retries and timeout) OR copies from `--from-dir <local-dsh-pet-path>` (looking under `<dir>/dsh-pet/assets/webm/` or `<dir>/assets/webm/`).
  3. Writes `LICENSE.txt` (verbatim MIT license text from `PC2005-cloud/dsh-pet`) and `manifest.json` (`id: "dsh-whale"`, `name: "DSH Whale Companion"`, `author: "PC2005-cloud (MIT)"`, `default_size: {"width": 180, "height": 180}`, `states: { ... }`).
  4. Validates the staged pack via `AssetManager.validate_pet_dir()`.
  5. Atomically moves into `$AGENT_HOME/pets/dsh-whale` (replacing existing if `overwrite=True`), optionally activates it (`--set` / `activate=True`), and emits `ui_config_updated` when invoked via API.
- **CLI & HTTP Surface:**
  - `gwa pet install-preset <preset_id> [--from-dir PATH] [--set] [--agent-home PATH] [--json]`
  - `POST /api/pets/install-preset` with JSON `{ "preset": "dsh-whale", "activate": true }` → returns `{ "installed": true, "pet": <PetManifest>, "ui": <UIConfig> }` (HTTP 400 on unknown preset, HTTP 502 on upstream fetch failure).

#### Strict Loopback + Desktop CORS & Proactive Ack Sync (`gwa/runtime/server.py`)
1. Add FastAPI `CORSMiddleware`:
   - `allow_origins=["gwa-desktop://app"]`
   - `allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$"`
   - `allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"]`
   - `allow_headers=["Content-Type", "Authorization", "Last-Event-ID"]`
   - `allow_credentials=False`
   This permits local Vite dev preview (`http://localhost:5173`) and Electron direct requests while blocking arbitrary remote websites and `"null"` origins.
2. **Proactive Ack `pet_state` Sync *(Builder Call #3)*:** `POST /api/dialogue/ack` invokes `resolved_engine._sync_resting_pet_state("dialogue_acked")` after marking messages acknowledged, so dismissing a proactive speech bubble immediately transitions the pet sprite out of `proactive` back to `idle` (or `approval` / `sleeping`).
3. **Runtime Port Discovery & Single-Engine Lock (`daemon.port` + `runtime.lock`):**
   - FastAPI lifespan writes `$AGENT_HOME/daemon.port` on startup and removes it on clean shutdown (matching PID). Both `_daemon_base_url()` in `gwa/cli/harness_cmds.py` and `desktop/src/main/daemon.ts` read `daemon.port` first before falling back to `config.toml` `daemon_host:daemon_port`.
   - `gwa chat` gains an additive `--agent-home PATH` option: when `--url` is omitted, `gwa chat` resolves the target daemon URL via `$AGENT_HOME/daemon.port` (or `config.toml` fallback), keeping foreground terminal chat seamlessly aligned with multi-directory `gwa daemon` / `gwa desktop` instances.
   - Both embedded `gwa run` and `gwa daemon` acquire a PID-checked `$AGENT_HOME/runtime.lock` (`{"mode": "run"|"daemon", "pid": ..., "port": ...}`) while running and release it on clean exit. If an active engine already holds the lock for the same `AGENT_HOME`, a second `gwa run` or `gwa daemon` fails fast with a clear actionable error (e.g., suggesting `gwa chat --agent-home <dir>` or `gwa desktop --agent-home <dir>` when a daemon is already active), preventing split-brain writes to `state.db`. Stale locks from dead PIDs are safely reclaimed.

---

### 5.6 Testing & Verification Strategy (3 Layers)

1. **Layer 1 — Python Backend Tests (`tests/test_desktop_presets_and_cors.py`):**
   - Verify `CORSMiddleware` allows `Origin: gwa-desktop://app` and `Origin: http://127.0.0.1:5173`, and rejects `Origin: https://evil.example` and `Origin: null`.
   - Verify `dsh-whale` preset installer via mocked `httpx` transport AND offline `--from-dir` import: confirms `manifest.json` passes `AssetManager.validate_pet_dir()`, `LICENSE.txt` exists, atomic staging cleans up on partial failure, and `POST /api/pets/install-preset` + `gwa pet install-preset --json` work end-to-end.
   - Verify `gwa desktop --help` and dry-run argument resolution.
2. **Layer 2 — TypeScript Unit Tests (`desktop/tests/unit/`, Vitest):**
   - `geometry.test.ts`: anchor placement (right default, left flip at right screen edge, top bubble flip at top edge, multi-monitor work-area clamping).
   - `state-machine.test.ts`: dual-state transitions (`collapsed ↔ bubble ↔ expanded`), `approval` preemption and queue advancement, `dragging` priority over server `pet_state`, missing-state fallback to `idle`.
   - `wav-encoder.test.ts`: RIFF/WAVE header correctness, 16 kHz mono 16-bit PCM byte length & little-endian sample encoding.
3. **Layer 3 — Real Electron E2E Tests (`desktop/tests/e2e/`, Playwright `_electron` on Xvfb `DISPLAY=:99`):**
   - Spins up a real local FastAPI `gwa` server (backed by `GWEngine` with mocked LLM + mocked STT/TTS providers so CI stays fast and deterministic).
   - Launches the compiled Electron app pointing at `--url http://127.0.0.1:<ephemeral_port>` with `--no-spawn`.
   - Verifies all real desktop workflows:
     1. Dual windows initialize (`petWin` visible, `popoverWin` hidden), pet renders active sprite (`default-orb` SVG, and switches to `<video>` when a `.webm` pet pack is activated).
     2. Clicking `petWin` opens `popoverWin` in Expanded Dual-State Chat Card mode; sending text streams SSE tokens and renders persisted history; clicking outside collapses `popoverWin`.
     3. Image upload via file chooser & screenshot capture via Electron `desktopCapturer` both attach thumbnails and send `attachment_ids` to `POST /api/chat`.
     4. Voice recording (with injected test PCM buffer / fake audio stream) produces valid WAV uploaded to `POST /api/voice/chat`, displaying transcript, streaming reply, and receiving `audio_ready`.
     5. Triggering a proactive message while collapsed displays the transient speech bubble; clicking dismiss calls `/api/dialogue/ack`.
     6. Triggering a `permission_requested` event pops the Priority Approval Card; clicking `记住规则` calls `/api/approvals/{id}/resolve` with `decision="approve", remember="rule"` and clears the card.
     7. Switching theme (`default-light` → `default-dark`) via `/api/ui/config` hot-reloads CSS variables in `popoverWin` live.
     8. Captures screenshots of Collapsed Pet, Expanded Chat Card (Light & Dark), Proactive Bubble, and Approval Card into `desktop/tests/e2e/screenshots/` (gitignored) for visual inspection.

---

## 6. What's Left to the Builder

- Exact SVG icon paths for the 3 minimal composer buttons (image, screenshot, mic), play/pause audio pill, and tray icon artwork (`desktop/assets/tray-icon.png` / template icon for macOS).
- Exact Vite build configuration and Electron Forge/Builder metadata (no code-signing required in Stage 2).
- Choice of `AudioWorklet` vs `ScriptProcessorNode` (or automatic fallback) inside `audio-recorder.ts` to ensure zero-glitch recording across Electron Chromium versions and headless Xvfb test environments.
- Exact CSS animation timings (bubble fade-in/out curves, recording pulse ring, pet hover micro-lift) within the `--gwa-*` theme variable contract.
- Exact GitHub commit SHA pinning or branch URL for `dsh-whale` downloads in `gwa/assets/presets.py` (with clean retry/error handling).

---

## 7. Stage 2 Acceptance Criteria

1. `gwa desktop` launches a frameless, transparent floating pet on macOS / Windows / Linux, automatically starting or attaching to `gwa daemon`, and supports running two distinct `AGENT_HOME` pets concurrently.
2. Minimalist Dual-State UX works smoothly: collapsed pet + transient proactive/reply bubble + click-to-expand compact floating card (scrollable history + `说点什么…` + Image / Screenshot / Voice icons) + priority permission approval card.
3. Voice input captures universal 16 kHz mono WAV without `ffmpeg`, flows end-to-end through `POST /api/voice/chat` (including live DashScope `qwen3.8-omni-flash` + `qwen3-tts-flash`), and auto-plays replies unless muted.
4. `gwa pet install-preset dsh-whale --set` (and `POST /api/pets/install-preset`) cleanly installs the 8 curated MIT `.webm` animations with verbatim `LICENSE.txt` and renders smoothly with alpha transparency in Electron.
5. Theme packs (`default-light`, `default-dark`, custom CSS themes) hot-reload immediately on `ui_config_updated` SSE.
6. All 3 test layers pass: Python tests (`pytest tests/ -q`), TypeScript unit tests (`npm test`), and real Electron Playwright E2E tests under Xvfb (`xvfb-run` / `DISPLAY=:99`) with visually verified screenshots.
