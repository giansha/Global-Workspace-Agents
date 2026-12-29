import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { computeInstanceId, InstanceStore } from "../../src/main/instance-store";
import { resolveStaticRendererPath } from "../../src/main/protocol";
import {
  isSameAgentHome,
  pickFreeLoopbackPort,
  readDaemonPortFile,
} from "../../src/main/daemon";

const tempDirs: string[] = [];

function makeTempDir(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gwa-desk-test-"));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()!;
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

describe("protocol static path security (Review Focus #3)", () => {
  it("resolves valid renderer assets and rejects path traversal escapes", () => {
    const root = makeTempDir();
    const rendererDir = path.join(root, "renderer");
    fs.mkdirSync(path.join(rendererDir, "assets"), { recursive: true });
    fs.writeFileSync(path.join(rendererDir, "pet.html"), "<html></html>");
    fs.writeFileSync(path.join(rendererDir, "assets", "pet.js"), "console.log(1);");
    fs.writeFileSync(path.join(root, "secret.txt"), "nope");

    expect(resolveStaticRendererPath(rendererDir, "/pet.html")).toBe(
      path.join(rendererDir, "pet.html"),
    );
    expect(resolveStaticRendererPath(rendererDir, "/assets/pet.js")).toBe(
      path.join(rendererDir, "assets", "pet.js"),
    );
    expect(resolveStaticRendererPath(rendererDir, "/../secret.txt")).toBeNull();
    expect(resolveStaticRendererPath(rendererDir, "/%2e%2e/secret.txt")).toBeNull();
    expect(resolveStaticRendererPath(rendererDir, "/assets/../../secret.txt")).toBeNull();
  });
});

describe("InstanceStore", () => {
  it("persists per-instance prefs and enforces PID-checked lock", () => {
    const userData = makeTempDir();
    const id = computeInstanceId("/tmp/agent-a");
    expect(id).toHaveLength(12);
    expect(computeInstanceId("/tmp/agent-a")).toBe(id);
    expect(computeInstanceId("/tmp/agent-b")).not.toBe(id);

    const store = new InstanceStore(userData, id);
    expect(store.loadPrefs()).toEqual({ scale: 1.0, alwaysOnTop: true });
    store.savePrefs({ x: 320, y: 480, scale: 1.25 });
    expect(store.loadPrefs()).toEqual({ x: 320, y: 480, scale: 1.25, alwaysOnTop: true });

    expect(store.acquireInstanceLock()).toBe(true);
    // Live PID blocks duplicate acquisition
    const dup = new InstanceStore(userData, id);
    expect(dup.acquireInstanceLock()).toBe(false);

    store.releaseInstanceLock();
    // Stale dead PID is reclaimed
    const lockFile = path.join(userData, "instances", `${id}.lock`);
    fs.writeFileSync(lockFile, JSON.stringify({ pid: 99999999 }), "utf-8");
    expect(dup.acquireInstanceLock()).toBe(true);
    dup.releaseInstanceLock();
  });
});

describe("daemon port discovery helpers", () => {
  it("matches canonical agent homes and reads live daemon.port files", async () => {
    const home = makeTempDir();
    expect(isSameAgentHome(home, path.join(home, "."))).toBe(true);
    expect(isSameAgentHome(home, path.join(home, ".."))).toBe(false);

    fs.writeFileSync(
      path.join(home, "daemon.port"),
      JSON.stringify({ host: "127.0.0.1", port: 8788, pid: process.pid }),
      "utf-8",
    );
    expect(readDaemonPortFile(home)).toEqual({ host: "127.0.0.1", port: 8788, pid: process.pid });

    fs.writeFileSync(
      path.join(home, "daemon.port"),
      JSON.stringify({ host: "127.0.0.1", port: 8788, pid: 99999999 }),
      "utf-8",
    );
    expect(readDaemonPortFile(home)).toBeNull();

    const freePort = await pickFreeLoopbackPort(19876);
    expect(freePort).toBeGreaterThanOrEqual(19876);
  });

  it("handles missing gwa binary spawn ENOENT cleanly without uncaught error", async () => {
    const { DaemonController } = await import("../../src/main/daemon");
    const home = makeTempDir();
    const prevBin = process.env.GWA_CLI_BIN;
    process.env.GWA_CLI_BIN = "nonexistent-gwa-binary-xyz-99999";
    try {
      const ctrl = new DaemonController({ agentHome: home, port: await pickFreeLoopbackPort(24500) });
      await expect(ctrl.ensureConnected()).rejects.toThrow(/Failed to spawn/);
    } finally {
      if (prevBin === undefined) delete process.env.GWA_CLI_BIN;
      else process.env.GWA_CLI_BIN = prevBin;
    }
  });
});
