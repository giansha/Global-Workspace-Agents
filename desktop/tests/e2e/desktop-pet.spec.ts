import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import zlib from "node:zlib";
import { _electron as electron, expect, test, type ElectronApplication, type Page } from "@playwright/test";

const DESKTOP_ROOT = path.resolve(__dirname, "..", "..");
const REPO_ROOT = path.resolve(DESKTOP_ROOT, "..");
const SCREENSHOTS_DIR = path.join(__dirname, "screenshots");

function makeTinyPng(width: number, height: number): Buffer {
  const row = Buffer.alloc(1 + width * 3);
  row[0] = 0;
  for (let x = 0; x < width; x++) {
    row[1 + x * 3] = 59;
    row[2 + x * 3] = 130;
    row[3 + x * 3] = 246;
  }
  const raw = Buffer.concat(Array.from({ length: height }, () => row));
  const chunk = (type: string, data: Buffer) => {
    const len = Buffer.alloc(4);
    len.writeUInt32BE(data.length, 0);
    const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
    const crc = Buffer.alloc(4);
    crc.writeUInt32BE(zlib.crc32(body) >>> 0, 0);
    return Buffer.concat([len, body, crc]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = 2;
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", zlib.deflateSync(raw)),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

function getFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      if (!addr || typeof addr === "string") {
        srv.close(() => reject(new Error("Failed to get free port")));
        return;
      }
      const port = addr.port;
      srv.close(() => resolve(port));
    });
  });
}

async function waitForHealth(baseUrl: string, timeoutMs: number = 15_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(`${baseUrl}/api/health`);
      if (resp.ok) return;
    } catch {
      // retry
    }
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`Timed out waiting for mock daemon at ${baseUrl}`);
}

async function findWindows(app: ElectronApplication): Promise<{ petPage: Page; popoverPage: Page }> {
  const deadline = Date.now() + 15_000;
  while (Date.now() < deadline) {
    const pages = app.windows();
    const petPage = pages.find((p) => p.url().includes("pet.html"));
    const popoverPage = pages.find((p) => p.url().includes("popover.html"));
    if (petPage && popoverPage) {
      await petPage.waitForLoadState("domcontentloaded");
      await popoverPage.waitForLoadState("domcontentloaded");
      return { petPage, popoverPage };
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error("Timed out waiting for dual Electron windows (pet.html + popover.html)");
}

test.describe("GWA Desktop Pet Dual-Window E2E", () => {
  let tmpDir: string;
  let daemonProc: ChildProcess;
  let daemonUrl: string;
  let electronApp: ElectronApplication;

  test.beforeAll(async () => {
    fs.mkdirSync(SCREENSHOTS_DIR, { recursive: true });
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "gwa-e2e-"));
    const agentHome = path.join(tmpDir, "agent_home");
    const port = await getFreePort();
    daemonUrl = `http://127.0.0.1:${port}`;

    daemonProc = spawn(
      "python3",
      [path.join(__dirname, "mock_daemon.py"), "--agent-home", agentHome, "--port", String(port)],
      {
        cwd: REPO_ROOT,
        stdio: ["ignore", "pipe", "pipe"],
        env: { ...process.env, PYTHONPATH: REPO_ROOT },
      },
    );
    daemonProc.stderr?.on("data", (chunk) => process.stderr.write(`[mock-daemon] ${chunk}`));
    await waitForHealth(daemonUrl);

    const userDataDir = path.join(tmpDir, "electron_user_data");
    electronApp = await electron.launch({
      args: [
        path.join(DESKTOP_ROOT, "dist/main/index.js"),
        "--url",
        daemonUrl,
        "--no-spawn",
        "--no-sandbox",
        `--user-data-dir=${userDataDir}`,
      ],
      cwd: DESKTOP_ROOT,
      env: {
        ...process.env,
        DISPLAY: process.env.DISPLAY || ":99",
        GWA_DESKTOP_SOFTWARE_GL: "1",
      },
    });
  });

  test.afterAll(async () => {
    if (electronApp) {
      await electronApp.close();
    }
    if (daemonProc && daemonProc.exitCode === null) {
      daemonProc.kill("SIGTERM");
    }
    if (tmpDir) {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  test("moving the pet keeps its configured size", async () => {
    const { petPage } = await findWindows(electronApp);
    const petRoot = petPage.getByTestId("pet-root");
    await expect(petPage.getByTestId("pet-img")).toBeVisible();
    const readBounds = () => electronApp.evaluate(({ BrowserWindow }) => {
      const pet = BrowserWindow.getAllWindows().find((window) => window.webContents.getURL().endsWith("/pet.html"));
      if (!pet) throw new Error("Pet window is missing");
      return pet.getBounds();
    });
    const before = await readBounds();
    const start = { x: before.x + Math.floor(before.width / 2), y: before.y + Math.floor(before.height / 2) };
    try {
      await petPage.evaluate(({ x, y }) => window.gwaDesktop.startDrag(x, y), start);
      await expect(petRoot).toHaveAttribute("data-state", "dragging");
      await petPage.evaluate(async ({ x, y }) => {
        for (let offset = 1; offset <= 48; offset++) {
          window.gwaDesktop.moveDrag(x - offset, y - Math.floor(offset / 3));
          await window.gwaDesktop.getBootstrap();
        }
      }, start);
      const held = await readBounds();
      expect(held.x).toBeLessThan(before.x);
      // Native bounds at fractional DPI may differ by one DIP.
      expect(Math.abs(held.width - before.width)).toBeLessThanOrEqual(1);
      expect(Math.abs(held.height - before.height)).toBeLessThanOrEqual(1);
      await expect(petRoot).toHaveCSS("transform", "none");
    } finally {
      await petPage.evaluate(() => window.gwaDesktop.endDrag());
    }
    await expect(petRoot).toHaveAttribute("data-state", "idle");
  });

  test("activity bubbles follow a real daemon cycle and show saved rounds", async () => {
    const { petPage, popoverPage } = await findWindows(electronApp);
    const pet = petPage.getByTestId("pet-root");
    await pet.click();
    await popoverPage.getByTestId("btn-open-activity").click();
    const peek = popoverPage.getByTestId("activity-peek");
    await expect(peek).toBeVisible();
    await expect(peek).toHaveCSS("backdrop-filter", /blur\(15px\)/);
    await peek.click();
    await expect(popoverPage.getByTestId("activity-history")).toBeEmpty();

    const tick = fetch(daemonUrl + "/api/control/tick", { method: "POST" });
    try {
      await expect(popoverPage.getByTestId("activity-live-title")).toHaveText("查看示例笔记");
      await expect(popoverPage.getByText("为什么选这个方向")).toHaveCount(0);
      await expect(popoverPage.getByTestId("activity-reason-text")).toBeVisible();
      await expect(popoverPage.getByTestId("activity-reason-text")).toHaveText("先确认已有资料，避免重复整理。");
      await expect(popoverPage.getByTestId("activity-tools")).toContainText("执行中");
      await popoverPage.screenshot({ path: path.join(SCREENSHOTS_DIR, "07-activity-live.png") });
    } finally {
      await fetch(daemonUrl + "/test/release-activity-tool", { method: "POST" });
    }
    expect((await tick).ok).toBe(true);
    const history = popoverPage.getByTestId("activity-history");
    await expect(history).toContainText("已完成");
    await history.getByText("查看示例笔记").click();
    await expect(history).toContainText("listed notes");
    await expect(history).not.toContainText("mock-private-reasoning");
    await popoverPage.screenshot({ path: path.join(SCREENSHOTS_DIR, "08-activity-history.png") });

    await pet.click();
    expect((await fetch(daemonUrl + "/api/control/tick", { method: "POST" })).ok).toBe(true);
    await popoverPage.reload();
    await pet.click();
    await popoverPage.getByTestId("btn-open-activity").click();
    await expect(peek).toContainText("最近 2 轮");
    await peek.click();
    await expect(history.locator("details")).toHaveCount(2);
    await popoverPage.getByTestId("activity-chat").click();
    await pet.click();
  });

  test("full dual-state UX: pet sprite, expand, chat, image/screenshot, voice WAV, proactive bubble, approval card, dark theme", async () => {
    const { petPage, popoverPage } = await findWindows(electronApp);
    popoverPage.on("console", (msg) => console.log(`[popover:${msg.type()}]`, msg.text()));
    popoverPage.on("pageerror", (err) => console.error(`[popover:pageerror]`, err));

    // 1. Pet renders built-in default-orb sprite; popover starts collapsed
    const petImg = petPage.getByTestId("pet-img");
    await expect(petImg).toBeVisible({ timeout: 10_000 });
    const isPopoverHidden = await electronApp.evaluate(({ BrowserWindow }) => {
      const pop = BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().includes("popover.html"));
      return pop ? !pop.isVisible() : false;
    });
    expect(isPopoverHidden).toBe(true);
    await petPage.screenshot({ path: path.join(SCREENSHOTS_DIR, "01-pet-collapsed.png") });

    // 2. Click pet -> expands clean empty minimalist composer card (reference aesthetic)
    await petPage.getByTestId("pet-root").click();
    await expect(popoverPage.getByTestId("popover-chat")).toBeVisible({ timeout: 10_000 });
    await expect(popoverPage.getByTestId("chat-input")).toHaveAttribute("placeholder", "说点什么…");
    await expect(popoverPage.getByTestId("btn-upload-image")).toBeVisible();
    await expect(popoverPage.getByTestId("btn-capture-screen")).toBeVisible();
    await expect(popoverPage.getByTestId("btn-record-voice")).toBeVisible();
    await popoverPage.waitForTimeout(250);
    await popoverPage.screenshot({ path: path.join(SCREENSHOTS_DIR, "02-expanded-empty-light.png") });

    // 3. Send text message -> streaming reply renders in scrollable history
    await popoverPage.getByTestId("chat-input").fill("你好小桌宠");
    await popoverPage.getByTestId("chat-input").press("Enter");
    await expect(popoverPage.getByTestId("chat-history")).toContainText("我听到你说：你好小桌宠", {
      timeout: 10_000,
    });

    // Upload image via file input + trigger Xvfb screenshot capture
    const samplePngPath = path.join(tmpDir, "sample.png");
    fs.writeFileSync(samplePngPath, makeTinyPng(64, 64));
    await popoverPage.locator("#file-input").setInputFiles(samplePngPath);
    await expect(popoverPage.getByTestId("attachment-strip")).toBeVisible({ timeout: 10_000 });

    await popoverPage.getByTestId("btn-capture-screen").click();
    await expect(popoverPage.locator("#attachment-strip .staged-chip")).toHaveCount(2, {
      timeout: 10_000,
    });
    await popoverPage.getByTestId("chat-input").fill("看看这两张图");
    await popoverPage.getByTestId("btn-send").click();
    await expect(popoverPage.getByTestId("chat-history")).toContainText("收到你的图片和截图啦", {
      timeout: 10_000,
    });
    await popoverPage.waitForTimeout(250);
    await popoverPage.screenshot({ path: path.join(SCREENSHOTS_DIR, "03-expanded-chat-light.png") });

    // 4. Voice recording -> pure WAV encoding -> POST /api/voice/chat -> transcript + reply + audio pill
    await popoverPage.evaluate(() => {
      window.__GWA_TEST_PCM__ = {
        samples: Array.from({ length: 1600 }, (_, i) => Math.sin(i / 20) * 0.2),
        sampleRate: 16000,
      };
    });
    await popoverPage.getByTestId("btn-record-voice").click();
    await expect(popoverPage.getByTestId("btn-record-voice")).toHaveClass(/recording/);
    await popoverPage.getByTestId("btn-record-voice").click();
    await expect(popoverPage.getByTestId("chat-history")).toContainText("帮我看看今天天气怎么样？", {
      timeout: 10_000,
    });
    await expect(popoverPage.getByTestId("chat-history")).toContainText("今天晴空万里", {
      timeout: 10_000,
    });
    await expect(popoverPage.locator(".audio-pill").first()).toBeVisible();

    // 5. Escape collapses -> trigger proactive outreach -> transient speech bubble appears -> dismiss acks
    await popoverPage.keyboard.press("Escape");
    await expect.poll(async () => {
      return await electronApp.evaluate(({ BrowserWindow }) => {
        const pop = BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().includes("popover.html"));
        return pop ? pop.isVisible() : true;
      });
    }).toBe(false);

    const proResp = await fetch(`${daemonUrl}/test/trigger-proactive`, { method: "POST" });
    expect(proResp.ok).toBe(true);
    await expect(popoverPage.getByTestId("popover-bubble")).toBeVisible({ timeout: 10_000 });
    await expect(popoverPage.getByTestId("popover-bubble-text")).toContainText("开源项目");
    await popoverPage.waitForTimeout(250);
    await popoverPage.screenshot({ path: path.join(SCREENSHOTS_DIR, "04-proactive-bubble.png") });

    await popoverPage.getByTestId("popover-bubble-dismiss").click();
    await expect.poll(async () => {
      const st = (await (await fetch(`${daemonUrl}/api/state`)).json()) as { pet_state: string };
      return st.pet_state;
    }).toBe("idle");

    // 6. Trigger pending approval -> approval card preempts, resists blur, resolves with remember="rule" (Review Focus #5)
    const aprResp = await fetch(`${daemonUrl}/test/trigger-approval`, { method: "POST" });
    expect(aprResp.ok).toBe(true);
    await expect(popoverPage.getByTestId("approval-card")).toBeVisible({ timeout: 10_000 });
    await expect(popoverPage.locator("#approval-tool-name")).toHaveText("run_shell");
    await expect(popoverPage.locator("#approval-args")).toContainText("command: pytest tests/ -q");
    await expect(popoverPage.locator("#approval-args")).not.toContainText("purpose:");
    await expect(popoverPage.locator("#approval-reason")).toHaveText("运行单元测试，确认最近改动的沙箱功能没有回归。");
    await popoverPage.waitForTimeout(250);
    await popoverPage.screenshot({ path: path.join(SCREENSHOTS_DIR, "05-approval-card.png") });

    // Simulate blur on popoverWin -> must NOT dismiss active approval card
    await electronApp.evaluate(({ BrowserWindow }) => {
      const pop = BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().includes("popover.html"));
      pop?.emit("blur");
    });
    await popoverPage.waitForTimeout(250);
    await expect(popoverPage.getByTestId("approval-card")).toBeVisible();

    await popoverPage.getByTestId("btn-approve-rule").click();
    await expect.poll(async () => {
      const perms = (await (await fetch(`${daemonUrl}/api/permissions`)).json()) as {
        rules: Array<{ tool?: string; effect: string }>;
      };
      return perms.rules.some((r) => r.tool === "run_shell" && r.effect === "allow");
    }).toBe(true);

    // 7. Hot-reload theme to default-dark and verify CSS variables update live
    const themeResp = await fetch(`${daemonUrl}/api/ui/config`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ active_theme: "default-dark" }),
    });
    expect(themeResp.ok).toBe(true);
    await petPage.getByTestId("pet-root").click();
    await expect(popoverPage.getByTestId("popover-chat")).toBeVisible({ timeout: 10_000 });
    await expect.poll(async () => {
      return await popoverPage.evaluate(() =>
        getComputedStyle(document.documentElement).getPropertyValue("--gwa-bubble-bg").trim(),
      );
    }).not.toBe("#ffffff");
    await popoverPage.waitForTimeout(250);
    await popoverPage.screenshot({ path: path.join(SCREENSHOTS_DIR, "06-expanded-dark.png") });
  });
});
