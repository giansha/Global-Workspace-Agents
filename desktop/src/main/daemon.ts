import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { isPidAlive } from "./instance-store";

export interface DaemonPortInfo {
  host: string;
  port: number;
  pid: number;
}

export interface DaemonOptions {
  url?: string;
  agentHome?: string;
  port?: number;
  noSpawn?: boolean;
}

export function normalizeCanonicalPath(p: string): string {
  const expanded = p.startsWith("~")
    ? path.join(process.env.HOME || process.env.USERPROFILE || "", p.slice(1))
    : p;
  const abs = path.resolve(expanded);
  try {
    return fs.existsSync(abs) ? fs.realpathSync(abs) : abs;
  } catch {
    return abs;
  }
}

export function isSameAgentHome(a: string, b: string): boolean {
  if (!a || !b) return false;
  return normalizeCanonicalPath(a) === normalizeCanonicalPath(b);
}

export function readDaemonPortFile(agentHome: string): DaemonPortInfo | null {
  const portFile = path.join(agentHome, "daemon.port");
  if (!fs.existsSync(portFile)) {
    return null;
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(portFile, "utf-8")) as Partial<DaemonPortInfo>;
    if (
      typeof parsed.port !== "number" ||
      typeof parsed.pid !== "number" ||
      !isPidAlive(parsed.pid)
    ) {
      return null;
    }
    const rawHost = typeof parsed.host === "string" ? parsed.host : "127.0.0.1";
    const host = rawHost === "0.0.0.0" || rawHost === "::" || !rawHost ? "127.0.0.1" : rawHost;
    return { host, port: parsed.port, pid: parsed.pid };
  } catch {
    return null;
  }
}

export function readConfiguredDaemonPort(agentHome: string): number {
  const configPath = path.join(agentHome, "config.toml");
  if (!fs.existsSync(configPath)) {
    return 8765;
  }
  try {
    const text = fs.readFileSync(configPath, "utf-8");
    const m = text.match(/^\s*daemon_port\s*=\s*(\d+)/m);
    if (m) {
      const port = Number(m[1]);
      if (Number.isInteger(port) && port >= 1 && port <= 65535) {
        return port;
      }
    }
  } catch {
    // Ignore parse error, fall back to default
  }
  return 8765;
}

export function isLoopbackPortFree(port: number, host: string = "127.0.0.1"): Promise<boolean> {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.unref();
    server.once("error", () => resolve(false));
    server.once("listening", () => {
      server.close(() => resolve(true));
    });
    server.listen(port, host);
  });
}

export async function pickFreeLoopbackPort(
  startPort: number,
  maxAttempts: number = 100,
): Promise<number> {
  for (let i = 0; i < maxAttempts; i++) {
    const candidate = startPort + i;
    if (candidate > 65535) break;
    if (await isLoopbackPortFree(candidate)) {
      return candidate;
    }
  }
  throw new Error(`No free loopback port found starting at ${startPort}`);
}

async function probeHealth(baseUrl: string, timeoutMs: number = 1500): Promise<boolean> {
  try {
    const resp = await fetch(`${baseUrl}/api/health`, {
      signal: AbortSignal.timeout(timeoutMs),
    });
    return resp.ok;
  } catch {
    return false;
  }
}

async function probeInspectAgentHome(baseUrl: string): Promise<string | null> {
  try {
    const resp = await fetch(`${baseUrl}/api/inspect`, {
      signal: AbortSignal.timeout(2000),
    });
    if (!resp.ok) return null;
    const data = (await resp.json()) as { agent_home?: string };
    return typeof data.agent_home === "string" ? data.agent_home : null;
  } catch {
    return null;
  }
}

export class DaemonController {
  private child: ChildProcess | null = null;
  public daemonUrl = "";
  public ownsDaemon = false;
  public resolvedAgentHome = "";

  constructor(private readonly options: DaemonOptions) {}

  async ensureConnected(): Promise<{ daemonUrl: string; ownsDaemon: boolean }> {
    if (this.options.url) {
      this.daemonUrl = this.options.url.replace(/\/+$/, "");
      this.ownsDaemon = false;
      const inspected = await probeInspectAgentHome(this.daemonUrl);
      if (inspected) {
        this.resolvedAgentHome = inspected;
      }
      return { daemonUrl: this.daemonUrl, ownsDaemon: false };
    }

    const agentHome = normalizeCanonicalPath(this.options.agentHome || "./agent_home");
    this.resolvedAgentHome = agentHome;

    // 1. Check live $AGENT_HOME/daemon.port first
    const discovered = readDaemonPortFile(agentHome);
    if (discovered) {
      const candidateUrl = `http://${discovered.host}:${discovered.port}`;
      if (await probeHealth(candidateUrl)) {
        const remoteHome = await probeInspectAgentHome(candidateUrl);
        if (!remoteHome || isSameAgentHome(remoteHome, agentHome)) {
          this.daemonUrl = candidateUrl;
          this.ownsDaemon = false;
          return { daemonUrl: candidateUrl, ownsDaemon: false };
        }
      }
    }

    // 2. Check configured or explicit --port
    const explicitPort = this.options.port;
    let targetPort = explicitPort ?? readConfiguredDaemonPort(agentHome);
    const defaultUrl = `http://127.0.0.1:${targetPort}`;
    if (await probeHealth(defaultUrl)) {
      const remoteHome = await probeInspectAgentHome(defaultUrl);
      if (remoteHome && isSameAgentHome(remoteHome, agentHome)) {
        this.daemonUrl = defaultUrl;
        this.ownsDaemon = false;
        return { daemonUrl: defaultUrl, ownsDaemon: false };
      }
      // Occupied by a DIFFERENT AGENT_HOME or service
      if (explicitPort !== undefined) {
        throw new Error(
          `Port ${explicitPort} is already occupied by another agent (${remoteHome || "unknown"}). Pass a free --port or omit --port to auto-select.`,
        );
      }
      targetPort = await pickFreeLoopbackPort(targetPort + 1);
    } else if (!(await isLoopbackPortFree(targetPort))) {
      if (explicitPort !== undefined) {
        throw new Error(`Port ${explicitPort} is already in use by another process.`);
      }
      targetPort = await pickFreeLoopbackPort(targetPort + 1);
    }

    const finalUrl = `http://127.0.0.1:${targetPort}`;
    if (this.options.noSpawn) {
      this.daemonUrl = finalUrl;
      this.ownsDaemon = false;
      return { daemonUrl: finalUrl, ownsDaemon: false };
    }

    // 3. Spawn managed `gwa daemon`
    const logsDir = path.join(agentHome, "logs");
    fs.mkdirSync(logsDir, { recursive: true });
    const logFd = fs.openSync(path.join(logsDir, "daemon-desktop.log"), "a");
    const cmd = process.env.GWA_CLI_BIN || "gwa";
    const child = spawn(
      cmd,
      ["daemon", "--agent-home", agentHome, "--host", "127.0.0.1", "--port", String(targetPort)],
      {
        stdio: ["ignore", logFd, logFd],
        env: process.env,
        detached: false,
      },
    );
    fs.closeSync(logFd);
    this.child = child;
    this.daemonUrl = finalUrl;
    this.ownsDaemon = true;

    const spawnState: { error: Error | null } = { error: null };
    child.on("error", (err) => {
      spawnState.error = err;
    });

    const deadline = Date.now() + 15_000;
    while (Date.now() < deadline) {
      if (spawnState.error) {
        const msg = spawnState.error.message;
        await this.stopManagedDaemon();
        throw new Error(
          `Failed to spawn '${cmd}' daemon process (${msg}). Ensure gwa is installed on PATH or set GWA_CLI_BIN.`,
        );
      }
      if (child.exitCode !== null) {
        throw new Error(
          `Managed gwa daemon exited early (code ${child.exitCode}). Check ${path.join(logsDir, "daemon-desktop.log")}.`,
        );
      }
      if (await probeHealth(finalUrl, 1000)) {
        return { daemonUrl: finalUrl, ownsDaemon: true };
      }
      await new Promise((r) => setTimeout(r, 250));
    }

    await this.stopManagedDaemon();
    throw new Error(`Timed out waiting for managed gwa daemon on ${finalUrl}`);
  }

  async stopManagedDaemon(): Promise<void> {
    const proc = this.child;
    this.child = null;
    this.ownsDaemon = false;
    if (!proc || proc.exitCode !== null) {
      return;
    }
    await new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        try {
          proc.kill("SIGKILL");
        } catch {
          // Ignore
        }
        resolve();
      }, 3000);
      proc.once("exit", () => {
        clearTimeout(timer);
        resolve();
      });
      try {
        proc.kill("SIGTERM");
      } catch {
        clearTimeout(timer);
        resolve();
      }
    });
  }
}
