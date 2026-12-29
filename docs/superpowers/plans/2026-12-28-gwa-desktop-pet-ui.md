# Global Workspace Agents (GWA) v2.2 Desktop Pet UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a cross-platform (macOS / Windows / Linux) thin dual-window Electron floating desktop pet UI (`desktop/`) with minimalist dual-state chat/voice/image/screenshot/approval UX, curated MIT `dsh-whale` preset installer, managed multi-instance daemon lifecycle, and 3-layer automated verification (Python + Vitest + Xvfb Playwright `_electron` E2E).

**Architecture:** The Electron main process serves renderer assets over a privileged secure scheme (`gwa-desktop://app`), reverse-proxies `gwa-desktop://app/daemon/*` via `protocol.handle` + `net.fetch` to avoid Mixed Content / CORS issues, maintains one SSE `/api/events` subscription, and coordinates two frameless transparent `BrowserWindow`s (`petWin` + `popoverWin`). The Python backend adds minimal Stage 2 glue: loopback CORS, `POST /api/dialogue/ack` pet-state sync, `$AGENT_HOME/daemon.port` + `$AGENT_HOME/runtime.lock` multi-directory isolation, `gwa chat --agent-home`, `gwa pet install-preset dsh-whale`, and `gwa desktop`.

**Tech Stack:** Python 3.12 (FastAPI, Click, httpx, pytest), Node.js 22, TypeScript 5, Electron 33+, Vite 6, Vitest 2, Playwright (`_electron` under Linux `Xvfb` `DISPLAY=:99`).

**Spec:** `docs/superpowers/specs/2026-12-28-gwa-desktop-pet-ui-design.md`

## Global Constraints

- Platforms: macOS, Windows 10/11, Linux (X11 + Wayland/XWayland).
- Electron security: every `BrowserWindow` MUST set `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, `webSecurity: true`, and expose only a typed `contextBridge` API (`window.gwaDesktop`).
- Custom scheme: register `gwa-desktop` as privileged (`standard: true`, `secure: true`, `supportFetchAPI: true`, `stream: true`); serve renderer from `gwa-desktop://app/` and proxy daemon requests through `gwa-desktop://app/daemon/*` via `net.fetch`.
- Backend CORS: `gwa/runtime/server.py` allows ONLY `gwa-desktop://app` and `^https?://(127\.0\.0\.1|localhost)(:\d+)?$` (`allow_credentials=False`); reject `Origin: null` and remote origins.
- Audio recording: pure Web Audio API capture encoded in-process to 16 kHz mono 16-bit PCM RIFF WAV (`audio/wav`); zero `ffmpeg` dependency.
- MIT attribution: installed `dsh-whale` packs MUST contain verbatim `LICENSE.txt` from `PC2005-cloud/dsh-pet` and `"author": "PC2005-cloud (MIT)"` in `manifest.json`; do not commit upstream `.webm` binaries into this Git repository.
- Backward compatibility: all 123 existing Stage 1 Python tests must continue passing without regression.

## Review Focus

1. **Stale `runtime.lock` & `daemon.port` from crashed processes:** Dead PIDs must be cleanly reclaimed by `acquire_runtime_lock` and ignored by `_daemon_base_url` (falling back to `config.toml`), while live PIDs fail fast with actionable guidance. *(Tested in Task 1)*
2. **Partial upstream download failure in `install_pet_preset`:** If downloading any of the 8 `.webm` clips fails mid-way, the staging folder is cleaned up and any existing `$AGENT_HOME/pets/dsh-whale` remains untouched. *(Tested in Task 2)*
3. **Origin rejection & `gwa-desktop://app` static path traversal:** Backend CORS must reject `https://evil.example` and `null`, and the Electron protocol handler must reject `..` path traversal escaping `dist/renderer/`. *(Tested in Task 1 & Task 4)*
4. **Negative multi-monitor coordinates & tight screen edges in `computePopoverBounds`:** Secondary monitors with negative `workArea.x` (e.g., `-1920`) or pets flush against the bottom-right corner must flip side/top cleanly and remain strictly inside `workArea`. *(Tested in Task 3)*
5. **Approval preemption & outside-click persistence:** Incoming `permission_requested` preempts transient bubbles, refuses silent blur/outside-click dismissal, advances `1 / N` approval queues, and returns `pet_state` to resting state when resolved. *(Tested in Task 3 & Task 6)*

---

### Task 1: Runtime Port Discovery (`daemon.port`), Single-Engine Lock (`runtime.lock`), Loopback CORS, & Proactive Ack Sync

**Files:**
- Create: `gwa/runtime/lock.py`
- Modify: `gwa/runtime/server.py:198-235`, `gwa/runtime/server.py:410-420`
- Modify: `gwa/cli/harness_cmds.py:125-135`
- Modify: `gwa/cli/main.py:920-1045`
- Test: `tests/test_runtime_lock_and_cors.py`

**Interfaces:**
- Consumes: `gwa.config.GWAConfig`, `gwa.config.load_config`, `gwa.cognition.engine.CognitiveEngine._sync_resting_pet_state`.
- Produces:
  - `gwa.runtime.lock.RuntimeLockError(RuntimeError)` with `.holder: dict[str, Any]`
  - `gwa.runtime.lock.is_pid_alive(pid: int) -> bool`
  - `gwa.runtime.lock.acquire_runtime_lock(agent_home: Path, mode: Literal["run", "daemon"], *, port: int | None = None, host: str | None = None) -> Path`
  - `gwa.runtime.lock.release_runtime_lock(agent_home: Path, *, pid: int | None = None) -> None`
  - `gwa.runtime.lock.write_daemon_port(agent_home: Path, host: str, port: int, *, pid: int | None = None) -> Path`
  - `gwa.runtime.lock.read_daemon_port(agent_home: Path) -> dict[str, Any] | None` (returns `None` if missing, invalid JSON, or recorded PID is dead)
  - `gwa.runtime.lock.remove_daemon_port(agent_home: Path, *, pid: int | None = None) -> None`
  - `gwa.runtime.server.create_app(config=None, engine=None, *, bind_host: str | None = None, bind_port: int | None = None) -> FastAPI`
  - `gwa chat [--url URL] [--agent-home PATH] [--watch] [--thinking]`

- [ ] **Step 1: Write failing tests in `tests/test_runtime_lock_and_cors.py`**

```python
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from gwa.cli.harness_cmds import _daemon_base_url
from gwa.cli.main import cli
from gwa.config import GWAConfig
from gwa.runtime.lock import (
    RuntimeLockError,
    acquire_runtime_lock,
    read_daemon_port,
    release_runtime_lock,
    remove_daemon_port,
    write_daemon_port,
)
from gwa.runtime.server import create_app


def test_runtime_lock_blocks_live_pid_and_reclaims_stale_pid(tmp_path: Path):
    acquire_runtime_lock(tmp_path, "daemon", host="127.0.0.1", port=8765)
    with pytest.raises(RuntimeLockError) as exc:
        acquire_runtime_lock(tmp_path, "run")
    assert exc.value.holder["mode"] == "daemon"
    assert exc.value.holder["port"] == 8765
    release_runtime_lock(tmp_path)
    assert not (tmp_path / "runtime.lock").exists()

    # Review Focus #1: stale dead PID is reclaimed automatically
    (tmp_path / "runtime.lock").write_text(
        json.dumps({"mode": "run", "pid": 99999999, "port": None}),
        encoding="utf-8",
    )
    acquire_runtime_lock(tmp_path, "run")
    data = json.loads((tmp_path / "runtime.lock").read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    release_runtime_lock(tmp_path)


def test_daemon_port_discovery_ignores_dead_pid_and_overrides_config(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path, daemon_host="127.0.0.1", daemon_port=8765)
    write_daemon_port(tmp_path, "127.0.0.1", 8799)
    assert read_daemon_port(tmp_path)["port"] == 8799
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8799"
    remove_daemon_port(tmp_path)
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8765"

    # Review Focus #1: stale daemon.port with dead PID falls back to config.toml
    (tmp_path / "daemon.port").write_text(
        json.dumps({"host": "127.0.0.1", "port": 8799, "pid": 99999999}),
        encoding="utf-8",
    )
    assert read_daemon_port(tmp_path) is None
    assert _daemon_base_url(cfg) == "http://127.0.0.1:8765"


@pytest.mark.asyncio
async def test_server_cors_lifespan_port_and_dialogue_ack_resets_pet_state(tmp_path: Path):
    cfg = GWAConfig(agent_home=tmp_path, daemon_host="127.0.0.1", daemon_port=8777)
    app = create_app(cfg, bind_host="127.0.0.1", bind_port=8777)
    async with app.router.lifespan_context(app):
        assert read_daemon_port(tmp_path)["port"] == 8777
        assert (tmp_path / "runtime.lock").is_file()

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Allowed origins
            r_app = await client.get("/api/health", headers={"Origin": "gwa-desktop://app"})
            assert r_app.headers.get("access-control-allow-origin") == "gwa-desktop://app"
            r_local = await client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"})
            assert r_local.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"

            # Review Focus #3: rejected origins
            r_evil = await client.get("/api/health", headers={"Origin": "https://evil.example"})
            assert "access-control-allow-origin" not in r_evil.headers
            r_null = await client.get("/api/health", headers={"Origin": "null"})
            assert "access-control-allow-origin" not in r_null.headers

            # Builder Call #3: /api/dialogue/ack syncs pet_state from proactive -> idle
            engine = app.state.engine
            entry = engine.store.append_dialogue("assistant", "proactive_outreach", "hey!", delivered=False)
            engine._emit_pet_state("proactive", f"dialogue:{entry.id}")
            assert engine.pet_state == "proactive"
            ack_r = await client.post("/api/dialogue/ack", json={"ids": [entry.id]})
            assert ack_r.status_code == 200
            assert engine.pet_state == "idle"

    assert not (tmp_path / "daemon.port").exists()
    assert not (tmp_path / "runtime.lock").exists()


def test_gwa_chat_accepts_agent_home_option(tmp_path: Path, monkeypatch):
    write_daemon_port(tmp_path, "127.0.0.1", 8812)
    captured: list[str] = []

    async def fake_run_daemon_chat(url: str, *, show_watch: bool, show_thinking: bool):
        captured.append(url)

    monkeypatch.setattr("gwa.cli.main._run_daemon_chat", fake_run_daemon_chat)
    res = CliRunner().invoke(cli, ["chat", "--agent-home", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert captured == ["http://127.0.0.1:8812"]
    remove_daemon_port(tmp_path)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_runtime_lock_and_cors.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'gwa.runtime.lock'`).

- [ ] **Step 3: Implement `gwa/runtime/lock.py` and integrate into `server.py`, `harness_cmds.py`, and `main.py`**

- In `gwa/runtime/lock.py`: implement `is_pid_alive(pid)` (POSIX `os.kill(pid, 0)` with `ProcessLookupError`/`PermissionError` handling, `pid > 0`), atomic JSON write (`tmp` + `os.replace`) for `runtime.lock` and `daemon.port`, PID-checked release/removal, and actionable `RuntimeLockError` message suggesting `gwa chat --agent-home <path>` / `gwa desktop --agent-home <path>` when locked by a daemon.
- In `gwa/runtime/server.py`:
  - Add `CORSMiddleware` with `allow_origins=["gwa-desktop://app"]`, `allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$"`, `allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"]`, `allow_headers=["Content-Type", "Authorization", "Last-Event-ID"]`, `allow_credentials=False`.
  - Extend `create_app(..., bind_host: str | None = None, bind_port: int | None = None)`: during `lifespan`, acquire `runtime.lock` (mode `"daemon"`, effective host/port) and write `daemon.port` on startup; release both in `finally`.
  - In `POST /api/dialogue/ack`, call `resolved_engine._sync_resting_pet_state("dialogue_acked")` after `ack_dialogue`.
- In `gwa/cli/harness_cmds.py`: update `_daemon_base_url(cfg)` to check `read_daemon_port(cfg.agent_home.expanduser())` first, normalizing `0.0.0.0`/`::`/empty host to `127.0.0.1`.
- In `gwa/cli/main.py`:
  - Pass `bind_host=bind_host, bind_port=bind_port` to `create_app()` in `daemon_cmd`.
  - Acquire/release `runtime.lock` (mode `"run"`) inside `_run_embedded`, printing a friendly message and exiting with code `1` on `RuntimeLockError`.
  - Add `--agent-home` option to `chat_cmd` (`--url` defaults to `None`; when omitted, resolve via `_daemon_base_url(load_config(agent_home=agent_home))`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_runtime_lock_and_cors.py tests/test_harness_integration_api.py tests/test_harness_cli.py -q`
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add gwa/runtime/lock.py gwa/runtime/server.py gwa/cli/harness_cmds.py gwa/cli/main.py tests/test_runtime_lock_and_cors.py
git commit -m "feat(runtime): add daemon.port discovery, runtime.lock guard, loopback CORS, and ack state sync"
```

---

### Task 2: Curated `dsh-whale` MIT Pet Preset Installer, API, & `gwa desktop` CLI Launcher

**Files:**
- Create: `gwa/assets/presets.py`
- Modify: `gwa/runtime/server.py` (add `POST /api/pets/install-preset`)
- Modify: `gwa/cli/harness_cmds.py` (add `gwa pet install-preset` and `gwa desktop`)
- Test: `tests/test_desktop_presets_and_cli.py`

**Interfaces:**
- Consumes: `gwa.assets.manager.AssetManager` (`validate_pet_dir`, `set_active_pet`, `get_ui_config`), `gwa.cli.harness_cmds._daemon_base_url`, `gwa.cli.harness_cmds._notify_daemon`.
- Produces:
  - `gwa.assets.presets.PET_PRESETS: dict[str, PetPresetSpec]` containing `"dsh-whale"` with the exact 8 upstream `dsh-pet/assets/webm/*.webm` mappings from Spec §5.5 and verbatim MIT license text (`Copyright (c) 2026 PC2005-cloud`).
  - `gwa.assets.presets.install_pet_preset(asset_manager: AssetManager, preset_id: str, *, from_dir: Path | None = None, activate: bool = False, overwrite: bool = True, http_client: httpx.Client | None = None) -> tuple[PetManifest, UIConfig]`
  - `POST /api/pets/install-preset` accepting `{"preset": str, "activate": bool = True}` → `{"installed": True, "pet": dict, "ui": dict}` (400 unknown preset, 502 fetch failure).
  - `gwa pet install-preset <preset_id> [--from-dir PATH] [--set] [--agent-home PATH] [--json]`
  - `gwa desktop [--agent-home PATH] [--url URL] [--port PORT] [--scale FLOAT] [--no-spawn]`
  - `gwa.cli.harness_cmds.resolve_desktop_dir() -> Path | None` (checks `GWA_DESKTOP_DIR`, then `<repo_root>/desktop`).

- [ ] **Step 1: Write failing tests in `tests/test_desktop_presets_and_cli.py`**

```python
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from gwa.assets.manager import AssetManager
from gwa.assets.presets import PET_PRESETS, PresetFetchError, install_pet_preset
from gwa.cli.main import cli
from gwa.config import GWAConfig
from gwa.runtime.server import create_app
from gwa.storage.db import StateStore


def _make_local_dsh_pet_dir(root: Path) -> Path:
    webm_dir = root / "dsh-pet" / "assets" / "webm"
    webm_dir.mkdir(parents=True)
    for upstream_name in PET_PRESETS["dsh-whale"].state_files.values():
        (webm_dir / upstream_name).write_bytes(b"\x1a\x45\xdf\xa3fakewebm")
    return root


def test_install_dsh_whale_from_dir_and_validates_license(tmp_path: Path):
    src = _make_local_dsh_pet_dir(tmp_path / "src_dsh")
    home = tmp_path / "agent"
    cfg = GWAConfig(agent_home=home)
    store = StateStore(home / "state.db")
    store.initialize()
    mgr = AssetManager(cfg, store)

    pet, ui = install_pet_preset(mgr, "dsh-whale", from_dir=src, activate=True)
    assert pet.id == "dsh-whale"
    assert "PC2005-cloud" in pet.author
    assert ui.active_pet == "dsh-whale"
    license_text = (home / "pets" / "dsh-whale" / "LICENSE.txt").read_text(encoding="utf-8")
    assert "MIT License" in license_text and "PC2005-cloud" in license_text
    assert set(pet.states.keys()) == {
        "idle", "thinking", "exploring", "talking", "proactive", "approval", "sleeping", "dragging"
    }


def test_install_dsh_whale_http_failure_cleans_staging_and_preserves_existing(tmp_path: Path):
    # Review Focus #2: partial download failure must leave zero staging dirs or corrupt pack
    home = tmp_path / "agent"
    cfg = GWAConfig(agent_home=home)
    store = StateStore(home / "state.db")
    store.initialize()
    mgr = AssetManager(cfg, store)

    calls = 0

    def failing_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 3:
            return httpx.Response(200, content=b"\x1a\x45\xdf\xa3ok")
        return httpx.Response(500, text="upstream boom")

    client = httpx.Client(transport=httpx.MockTransport(failing_handler))
    with pytest.raises(PresetFetchError):
        install_pet_preset(mgr, "dsh-whale", http_client=client)

    pets_dir = home / "pets"
    assert not (pets_dir / "dsh-whale").exists()
    assert not list(pets_dir.glob(".staging-*"))


@pytest.mark.asyncio
async def test_api_install_preset_and_cli_desktop_missing_build_hint(tmp_path: Path, monkeypatch):
    src = _make_local_dsh_pet_dir(tmp_path / "src_dsh")
    home = tmp_path / "agent"

    # CLI offline install-preset --json
    res = CliRunner().invoke(
        cli,
        ["pet", "install-preset", "dsh-whale", "--from-dir", str(src), "--set", "--agent-home", str(home), "--json"],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["ok"] is True and payload["data"]["pet"]["id"] == "dsh-whale"

    # API unknown preset returns HTTP 400
    app = create_app(GWAConfig(agent_home=home))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            r400 = await client.post("/api/pets/install-preset", json={"preset": "nonexistent"})
            assert r400.status_code == 400

    # `gwa desktop` prints actionable setup instructions if desktop dir has no built dist/
    empty_desk = tmp_path / "empty_desktop"
    empty_desk.mkdir()
    monkeypatch.setenv("GWA_DESKTOP_DIR", str(empty_desk))
    dres = CliRunner().invoke(cli, ["desktop", "--agent-home", str(home)])
    assert dres.exit_code != 0
    assert "npm install" in dres.output and "npm run build" in dres.output
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_desktop_presets_and_cli.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'gwa.assets.presets'`).

- [ ] **Step 3: Implement `gwa/assets/presets.py`, `POST /api/pets/install-preset`, `gwa pet install-preset`, and `gwa desktop`**

- In `gwa/assets/presets.py`: define `PetPresetSpec`, `PresetFetchError`, `PET_PRESETS["dsh-whale"]` with the exact 8 upstream `.webm` paths, URL-encoded GitHub raw download (`https://raw.githubusercontent.com/PC2005-cloud/dsh-pet/main/dsh-pet/assets/webm/{quote(name)}`), atomic staging under `$AGENT_HOME/pets/.staging-<uuid>` with `try/finally` cleanup, `AssetManager.validate_pet_dir()`, and `os.replace`/swap into `$AGENT_HOME/pets/dsh-whale`.
- In `gwa/runtime/server.py`: add `PetPresetInstallRequest(BaseModel)` and `POST /api/pets/install-preset` running `install_pet_preset` via `asyncio.to_thread` (returning 400 on `ValueError`, 502 on `PresetFetchError`), emitting `ui_config_updated` when `activate=True`.
- In `gwa/cli/harness_cmds.py`: add `pet install-preset` subcommand (with `--from-dir`, `--set`, `--agent-home`, `--json` and daemon reload notify) and `desktop` command launching Electron (`npx electron .` / `node_modules/.bin/electron .`) with forwarded `--agent-home`, `--url`, `--port`, `--scale`, `--no-spawn` flags.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_desktop_presets_and_cli.py tests/test_assets_and_workspace.py -q`
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```bash
git add gwa/assets/presets.py gwa/runtime/server.py gwa/cli/harness_cmds.py tests/test_desktop_presets_and_cli.py
git commit -m "feat(pets): add dsh-whale MIT preset installer, API endpoint, and gwa desktop CLI launcher"
```

---

### Task 3: Electron + Vite TypeScript Scaffolding, Pure Geometry Coordinator, Dual-State Machine, & WAV Encoder

**Files:**
- Create: `desktop/package.json`
- Create: `desktop/tsconfig.json`
- Create: `desktop/vite.config.ts`
- Create: `desktop/src/shared/types.ts`
- Create: `desktop/src/shared/state-machine.ts`
- Create: `desktop/src/main/geometry.ts`
- Create: `desktop/src/renderer/audio-recorder.ts`
- Test: `desktop/tests/unit/geometry.test.ts`
- Test: `desktop/tests/unit/state-machine.test.ts`
- Test: `desktop/tests/unit/wav-encoder.test.ts`

**Interfaces:**
- Consumes: Stage 1 HTTP/SSE JSON payloads (`PetManifest`, `ThemeManifest`, `UIConfig`, `DialogueEntry`, `PermissionApproval`, `pet_state` strings).
- Produces:
  - `desktop/src/shared/types.ts`: `PetState`, `PopoverMode = "collapsed" | "bubble" | "expanded" | "approval"`, `Rect`, `PetManifest`, `ThemeManifest`, `UIConfig`, `ApprovalItem`, `DialogueMessage`, `DesktopSnapshot`, `GWADesktopBridge` (preload contract).
  - `desktop/src/main/geometry.ts`:
    - `computePetSize(manifestSize: { width: number; height: number }, scale: number): { width: number; height: number }` (clamped `[96, 360]`)
    - `clampToWorkArea(rect: Rect, workArea: Rect): Rect`
    - `computePopoverBounds(petBounds: Rect, popoverSize: { width: number; height: number }, mode: Exclude<PopoverMode, "collapsed">, workArea: Rect): Rect`
  - `desktop/src/shared/state-machine.ts`:
    - `resolveEffectivePetState(input: { dragging: boolean; pendingApprovalCount: number; sleeping: boolean; serverState: PetState; playingAudio: boolean }): PetState`
    - `resolveSpriteAsset(manifest: PetManifest | null, state: PetState): { relPath: string; isVideo: boolean } | null`
    - `DualStateStore`: pure reducer/event-driven store managing `popoverMode`, `transientBubble`, `pendingApprovals`, `shouldDismissOnBlur(inProgressFlags)` (never dismisses `"approval"`, never dismisses while recording/capturing/uploading).
  - `desktop/src/renderer/audio-recorder.ts`:
    - `downsampleFloat32(samples: Float32Array, srcRate: number, targetRate?: number): Float32Array`
    - `encodeMonoWav16k(samples: Float32Array, sampleRate?: number): ArrayBuffer`
    - `WavMicrophoneRecorder` class (`start()`, `stop(): Promise<Blob>`, `cancel()`, `isRecording()`).

- [ ] **Step 1: Scaffold `desktop/package.json`, `desktop/tsconfig.json`, `desktop/vite.config.ts`, and install npm dependencies**

- `desktop/package.json` includes scripts: `build:main` (`tsc -p tsconfig.main.json`), `build:renderer` (`vite build`), `build` (`npm run build:main && npm run build:renderer`), `dev`, `test` (`vitest run`), `test:e2e` (`playwright test`), `start` (`electron dist/main/index.js`).
- Dependencies: `electron` (devDependency), `typescript`, `vite`, `vitest`, `@playwright/test`, `@types/node`.
- Run: `npm install` in `desktop/`.

- [ ] **Step 2: Write failing Vitest unit tests (`geometry.test.ts`, `state-machine.test.ts`, `wav-encoder.test.ts`)**

- `geometry.test.ts`:
  - Expanded card defaults to right of pet (`pet.x + pet.width + 12`), flips to left when right edge overflows `workArea`.
  - Bubble/approval defaults centered above pet (`pet.y - height - 10`), flips cleanly when top edge overflows `workArea`.
  - **Review Focus #4:** Secondary monitor with negative `workArea = { x: -1920, y: 0, width: 1920, height: 1080 }` and pet flush at bottom-right corner (`x: -160, y: 920`) stays strictly within `[-1920, 0] × [0, 1080]` with finite integers.
  - `computePetSize` clamps scaled dimensions to `[96, 360]`.
- `state-machine.test.ts`:
  - Precedence: `dragging > approval > sleeping > talking (or playingAudio) > proactive > exploring/thinking > idle`.
  - `resolveSpriteAsset` falls back to `states.idle[0]` when requested state missing, detects `.webm` as `isVideo: true` and `.svg`/`.gif` as `isVideo: false`.
  - **Review Focus #5:** `permission_requested` preempts active `"bubble"` to `"approval"`; `shouldDismissOnBlur` returns `false` in `"approval"` mode and `false` while `isRecording || isCapturing || isUploading`; resolving the last approval restores `"collapsed"` (or previous expanded mode).
- `wav-encoder.test.ts`:
  - `encodeMonoWav16k(new Float32Array(1600), 16000)` produces `44 + 3200 = 3244` bytes starting with ASCII `"RIFF"` and `"WAVE"`, format `1` (PCM), channels `1`, sampleRate `16000`, bitsPerSample `16`.
  - `downsampleFloat32` from `48000` to `16000` reduces length by factor of 3 cleanly.

- [ ] **Step 3: Run tests to verify they fail**

Run: `npm --prefix desktop test`
Expected: FAIL (modules not yet implemented).

- [ ] **Step 4: Implement `types.ts`, `geometry.ts`, `state-machine.ts`, and `audio-recorder.ts`**

- Keep `geometry.ts` and `state-machine.ts` 100% pure (zero Electron/DOM imports) so Vitest runs in milliseconds.
- In `audio-recorder.ts`, implement pure `downsampleFloat32` and `encodeMonoWav16k`, plus `WavMicrophoneRecorder` using `navigator.mediaDevices.getUserMedia({ audio: true })` + `AudioContext` (`AudioWorkletNode` with `ScriptProcessorNode` fallback) and optional test injection hook (`window.__GWA_TEST_PCM__`) for deterministic Xvfb E2E testing.

- [ ] **Step 5: Run Vitest unit tests to verify they pass**

Run: `npm --prefix desktop test`
Expected: ALL PASS.

- [ ] **Step 6: Commit**

```bash
git add desktop/package.json desktop/package-lock.json desktop/tsconfig.json desktop/tsconfig.main.json desktop/vite.config.ts desktop/src/shared/ desktop/src/main/geometry.ts desktop/src/renderer/audio-recorder.ts desktop/tests/unit/
git commit -m "feat(desktop): scaffold Electron/Vite app and implement geometry, dual-state machine, and WAV encoder"
```

---

### Task 4: Electron Main Process — Custom `gwa-desktop://app` Protocol + Daemon Proxy, Managed Daemon & Multi-Instance, Dual Windows, Capture, Tray & IPC

**Files:**
- Create: `desktop/src/main/instance-store.ts`
- Create: `desktop/src/main/daemon.ts`
- Create: `desktop/src/main/protocol.ts`
- Create: `desktop/src/main/windows.ts`
- Create: `desktop/src/main/capture.ts`
- Create: `desktop/src/main/tray.ts`
- Create: `desktop/src/main/ipc.ts`
- Create: `desktop/src/main/index.ts`
- Create: `desktop/src/preload/index.ts`
- Create: `desktop/assets/tray-icon.png` (clean minimal monochrome 32×32 PNG generated programmatically)
- Test: `desktop/tests/unit/main-core.test.ts`

**Interfaces:**
- Consumes: `geometry.ts`, `state-machine.ts`, `types.ts`, backend `/api/health`, `/api/inspect`, `/api/events`, `/api/approvals`, `/api/pets`, `/api/themes`, `/api/ui/config`, `/api/control/*`, `/api/pets/install-preset`.
- Produces:
  - `desktop/src/main/protocol.ts`:
    - `resolveStaticRendererPath(rendererDir: string, pathname: string): string | null` (rejects `..` / escaping symlinks)
    - `registerDesktopProtocol(rendererDir: string, getDaemonUrl: () => string): void` handling `gwa-desktop://app/daemon/*` via `net.fetch` streaming proxy and `gwa-desktop://app/*` static file serving.
  - `desktop/src/main/instance-store.ts`:
    - `computeInstanceId(key: string): string` (`sha256(key).slice(0, 12)`)
    - `InstanceStore` class: `loadPrefs()`, `savePrefs(patch)`, `acquireInstanceLock()`, `releaseInstanceLock()`.
  - `desktop/src/main/daemon.ts`:
    - `DaemonController` class: `ensureConnected(): Promise<{ daemonUrl: string; ownsDaemon: boolean }>`, `stopManagedDaemon(): Promise<void>`, reading `$AGENT_HOME/daemon.port`, verifying identity via `GET /api/inspect`, auto-selecting free loopback port when default port is occupied by another `AGENT_HOME`, and spawning `gwa daemon` when needed.
  - `desktop/src/preload/index.ts`: exposes typed `window.gwaDesktop` (`getBootstrap`, `onStateUpdate`, `startDrag`, `moveDrag`, `endDrag`, `toggleExpanded`, `setPopoverMode`, `resizePopover`, `dismissBubble`, `captureScreen`, `openContextMenu`, `setAlwaysOnTop`, `setScale`, `installPreset`).

- [ ] **Step 1: Write failing unit tests in `desktop/tests/unit/main-core.test.ts`**

- Test `resolveStaticRendererPath`: resolves `/pet.html` and `/assets/pet.js` cleanly; **Review Focus #3:** rejects `/../main/index.js`, `/%2e%2e/package.json`, and absolute path escapes (returns `null`).
- Test `InstanceStore`: deterministic 12-char `instanceId`, saves/loads `{ x, y, scale, alwaysOnTop }`, blocks live PID duplicate lock and reclaims stale PID lock.
- Test `DaemonController` port discovery helper (`pickFreeLoopbackPort` + `matchesAgentHome`): attaches to existing daemon when `inspect.agent_home` matches, picks next free port when occupied by a different `agent_home`, and fails fast if `--port` was explicitly forced and occupied by another agent.

- [ ] **Step 2: Run Vitest to verify new tests fail**

Run: `npm --prefix desktop test`
Expected: FAIL (`main-core.test.ts` missing exports).

- [ ] **Step 3: Implement `protocol.ts`, `instance-store.ts`, `daemon.ts`, `windows.ts`, `capture.ts`, `tray.ts`, `ipc.ts`, `preload/index.ts`, and `index.ts`**

- `windows.ts`: creates `petWin` and `popoverWin` with all security flags (`contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, `webSecurity: true`, `transparent: true`, `frame: false`, `backgroundColor: '#00000000'`); implements 150 ms blur grace timer respecting `shouldDismissOnBlur` (never hides during approval/recording/capture/upload); repositions `popoverWin` via `computePopoverBounds` whenever `petWin` moves or `popoverWin` resizes.
- `index.ts`: parses `--url`, `--agent-home`, `--port`, `--scale`, `--no-spawn`; registers privileged `gwa-desktop` scheme before `app.whenReady()`; maintains a single resilient SSE client (`GET /api/events` with reconnect backoff `1s -> 2s -> 5s`) updating `DualStateStore` and pushing snapshots to both windows; registers Linux `--enable-transparent-visuals`.
- `capture.ts`: hides `petWin` + `popoverWin`, waits 120 ms, captures display matching `petWin` via `desktopCapturer.getSources({ types: ['screen'], thumbnailSize })`, restores windows in `finally`, returns base64 PNG + dimensions (or structured error on macOS Screen Recording denial).
- `tray.ts`: builds shared menu for system tray & pet right-click (toggle chat, pending approvals count, sleep/wake, mute/unmute, always-on-top, scale presets, pet skins submenu + 1-click `dsh-whale (MIT)` install, themes submenu, quit UI only vs quit & stop managed daemon).

- [ ] **Step 4: Run Vitest & TypeScript main compile check**

Run: `npm --prefix desktop test && npm --prefix desktop run build:main`
Expected: ALL unit tests PASS and `dist/main/` + `dist/preload/` compile with zero TS errors.

- [ ] **Step 5: Commit**

```bash
git add desktop/src/main/ desktop/src/preload/ desktop/assets/ desktop/tests/unit/main-core.test.ts
git commit -m "feat(desktop): add Electron main process, secure proxy protocol, managed daemon, dual windows, capture, and tray"
```

---

### Task 5: Minimalist Dual-State Renderers — Transparent Pet Sprite Canvas & Themeable Popover UI

**Files:**
- Create: `desktop/src/renderer/api-client.ts`
- Create: `desktop/src/renderer/pet.html`
- Create: `desktop/src/renderer/pet.css`
- Create: `desktop/src/renderer/pet.ts`
- Create: `desktop/src/renderer/popover.html`
- Create: `desktop/src/renderer/popover.css`
- Create: `desktop/src/renderer/popover.ts`
- Modify: `desktop/vite.config.ts` (multi-entry `pet.html` + `popover.html`)

**Interfaces:**
- Consumes: `window.gwaDesktop` (`GWADesktopBridge`), `gwa-desktop://app/daemon/api/*` (or Vite dev fallback URL), `audio-recorder.ts`, `shared/state-machine.ts`.
- Produces:
  - Built renderer assets under `desktop/dist/renderer/` (`pet.html`, `popover.html`, JS/CSS bundles).
  - Clean `data-testid` attributes on interactive elements (`pet-root`, `pet-video`, `pet-img`, `pet-badge`, `popover-bubble`, `popover-bubble-text`, `popover-bubble-dismiss`, `popover-chat`, `chat-history`, `chat-input`, `btn-upload-image`, `btn-capture-screen`, `btn-record-voice`, `btn-send`, `attachment-strip`, `approval-card`, `btn-approve-once`, `btn-approve-rule`, `btn-deny`) for reliable Playwright E2E selectors.

- [ ] **Step 1: Implement `desktop/src/renderer/api-client.ts`**

- Typed helper over `baseUrl` (`gwa-desktop://app/daemon` in Electron; configurable for Vite preview):
  - `getDialogue(limit)`, `ackDialogue(ids)`, `uploadMedia(blob, filename)`
  - `streamChat({ message, attachmentIds, speak }, handlers)` (parses SSE `token`, `tool_call`, `tool_result`, `permission_requested`, `audio_ready`, `voice_error`, `done`, `error`)
  - `streamVoiceChat({ wavBlob, attachmentIds, speak, language }, handlers)` (multipart POST to `/api/voice/chat` parsing SSE `transcript`, `token`, `audio_ready`, `voice_error`, `done`, `error`)
  - `resolveApproval(id, decision, remember)`
  - `getThemeCss(themeId)`

- [ ] **Step 2: Implement Pet Window renderer (`pet.html`, `pet.css`, `pet.ts`)**

- Zero-chrome transparent body (`background: transparent; overflow: hidden; user-select: none`).
- Dual-slot `<video autoplay loop muted playsinline>` for flicker-free `.webm` state transitions + `<img>` fallback for `.gif`/`.webp`/`.png`/`.svg`.
- Pointer drag detection (`> 5px` threshold calls `startDrag`/`moveDrag`/`endDrag`, `<= 5px` left-click calls `toggleExpanded`, right-click calls `openContextMenu`), plus drag-and-drop image file staging onto pet.
- Subtle corner indicator dot for `approval` (amber pulse), `proactive` (accent), `sleeping` (`Zzz`), or `offline` (muted dot).

- [ ] **Step 3: Implement Popover Window renderer (`popover.html`, `popover.css`, `popover.ts`)**

- Dynamic `<style id="gwa-theme-style">` updated whenever `active_theme` changes, consuming `--gwa-bubble-bg`, `--gwa-bubble-fg`, `--gwa-bubble-border`, `--gwa-bubble-radius`, `--gwa-accent`, `--gwa-font-family`, `--gwa-surface-alt`, `--gwa-bubble-shadow`, `--gwa-muted-fg`.
- **Transient Speech Bubble (`mode === "bubble"`):** single rounded `.gwa-bubble` showing clamped text, optional `[▶]` audio button, `[×]` dismiss button (acks proactive dialogue), hover pauses 12 s auto-fade, click body expands to chat card.
- **Expanded Dual-State Chat Card (`mode === "expanded"`):**
  - Clean layout matching the user's reference screenshot: collapsible top history list (hidden when 0 messages so fresh state is pure minimal composer card), attachment thumbnail strip, auto-growing `说点什么…` textarea (`Enter` send, `Shift+Enter` newline, `Ctrl/Cmd+V` clipboard image upload, drag-and-drop image upload), bottom bar with 3 crisp monochrome SVG icons (Image, Screenshot, Voice mic with recording timer) + subtle send button.
  - Inline audio playback manager honoring `ui.muted` (auto-plays `audio_ready` / proactive `audio_url` when unmuted, notifies main `playingAudio` state so pet animates `talking`).
- **Priority Approval Card (`mode === "approval"`):** shows queue counter (`1 / N`), channel pill, monospace tool name, compact formatted arguments preview, reason, and 3 explicit buttons (`允许一次`, `记住规则`, `拒绝`).
- `ResizeObserver` reports content height via `window.gwaDesktop.resizePopover({ width, height })` so the transparent Electron popover hugs the active surface tightly.

- [ ] **Step 4: Build full Electron + renderer bundle and verify zero TS/Vite errors**

Run: `npm --prefix desktop run build`
Expected: PASS; `desktop/dist/main/index.js`, `desktop/dist/preload/index.js`, `desktop/dist/renderer/pet.html`, and `desktop/dist/renderer/popover.html` all produced cleanly.

- [ ] **Step 5: Commit**

```bash
git add desktop/vite.config.ts desktop/src/renderer/
git commit -m "feat(desktop): implement transparent pet sprite player and minimalist dual-state popover UI"
```

---

### Task 6: Real Electron Dual-Window Playwright E2E Suite under Xvfb (`DISPLAY=:99`), Visual Verification & Docs

**Files:**
- Create: `desktop/playwright.config.ts`
- Create: `desktop/tests/e2e/mock_daemon.py` (spins up a real FastAPI `gwa` app on an ephemeral loopback port with deterministic mocked `LLMClient` + mocked `STTProvider`/`TTSProvider` + control helper endpoint `/test/trigger-proactive` and `/test/trigger-approval` for clean E2E testing)
- Create: `desktop/tests/e2e/desktop-pet.spec.ts`
- Modify: `.gitignore` (ignore `desktop/node_modules/`, `desktop/dist/`, `desktop/tests/e2e/screenshots/`, `desktop/test-results/`)
- Modify: `docs/EXTERNAL_AGENTS.md` (add `gwa pet install-preset dsh-whale` and `gwa desktop` usage note)

**Interfaces:**
- Consumes: built `desktop/dist/main/index.js`, `gwa.runtime.server.create_app`, Playwright `_electron.launch`.
- Produces: full automated Electron E2E test suite runnable via `DISPLAY=:99 npm --prefix desktop run test:e2e` (or `xvfb-run -a npm --prefix desktop run test:e2e`) plus visual screenshots for review.

- [ ] **Step 1: Add `.gitignore` entries and `desktop/playwright.config.ts`**

- Configure Playwright with single worker (`workers: 1`), `timeout: 60_000`, targeting `desktop/tests/e2e/`.

- [ ] **Step 2: Write `desktop/tests/e2e/mock_daemon.py` and `desktop/tests/e2e/desktop-pet.spec.ts`**

Cover all 7 real desktop flows + visual screenshots:
1. Launch Electron app (`_electron.launch` with `--url http://127.0.0.1:<port> --no-spawn --no-sandbox` under Xvfb); verify `petWin` is visible and renders `[data-testid="pet-img"]` (`default-orb` SVG) while `popoverWin` starts hidden. Capture `01-pet-collapsed.png`.
2. Click `[data-testid="pet-root"]` → `popoverWin` becomes visible in `"expanded"` mode with `[data-testid="chat-input"]` (`说点什么…`) and 3 icon buttons. Capture `02-expanded-empty-light.png`.
3. Send text message → verify streaming reply renders in `[data-testid="chat-history"]` and persists. Upload PNG via `[data-testid="btn-upload-image"]` file chooser + trigger `[data-testid="btn-capture-screen"]` screenshot capture → verify thumbnails appear in `[data-testid="attachment-strip"]` and submit cleanly. Capture `03-expanded-chat-light.png`.
4. Trigger voice chat via `[data-testid="btn-record-voice"]` (using injected `window.__GWA_TEST_PCM__` buffer so WAV encoding + multipart `POST /api/voice/chat` runs live without hardware mic) → verify transcript, reply text, and audio playback pill render.
5. Collapse popover (`Escape`), trigger proactive outreach via mock daemon → verify `[data-testid="popover-bubble"]` appears with proactive text, capture `04-proactive-bubble.png`, click `[data-testid="popover-bubble-dismiss"]`, verify `/api/dialogue/ack` returns pet to `idle`.
6. **Review Focus #5:** Trigger pending `permission_requested` while collapsed → verify `[data-testid="approval-card"]` appears, blur does not dismiss it, capture `05-approval-card.png`, click `[data-testid="btn-approve-rule"]` → verify approval resolves with `decision="approve", remember="rule"` and card closes.
7. Switch theme to `default-dark` via `PUT /api/ui/config`, expand chat card → verify computed `--gwa-bubble-bg` updates live to dark theme color, capture `06-expanded-dark.png`.

- [ ] **Step 3: Run full 3-layer verification suite and inspect E2E screenshots visually**

Run:
1. `python3 -m pytest tests/ -q` (all Python tests: 123 existing + new Task 1 & Task 2 tests)
2. `npm --prefix desktop test` (all Vitest unit tests)
3. `npm --prefix desktop run build`
4. `xvfb-run -a npm --prefix desktop run test:e2e` (all Playwright `_electron` E2E tests)
5. Visually inspect the generated PNG screenshots in `desktop/tests/e2e/screenshots/` via `view_file` to verify layout, spacing, shadows, contrast, and alignment; fix any visual polish defects found.

- [ ] **Step 4: Update `docs/EXTERNAL_AGENTS.md` and commit**

```bash
git add .gitignore desktop/playwright.config.ts desktop/tests/e2e/ docs/EXTERNAL_AGENTS.md
git commit -m "test(desktop): add Xvfb Playwright Electron E2E suite and update external agent docs"
```
