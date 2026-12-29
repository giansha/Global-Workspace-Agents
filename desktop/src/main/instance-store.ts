import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

export interface InstancePrefs {
  x?: number;
  y?: number;
  scale: number;
  alwaysOnTop: boolean;
}

export function isPidAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) {
    return false;
  }
  try {
    process.kill(pid, 0);
    return true;
  } catch (err: unknown) {
    const code = (err as NodeJS.ErrnoException)?.code;
    return code === "EPERM";
  }
}

export function computeInstanceId(key: string): string {
  return crypto.createHash("sha256").update(key).digest("hex").slice(0, 12);
}

export class InstanceStore {
  private readonly dir: string;
  private readonly prefsPath: string;
  private readonly lockPath: string;
  private heldLock = false;

  constructor(userDataDir: string, public readonly instanceId: string) {
    this.dir = path.join(userDataDir, "instances");
    this.prefsPath = path.join(this.dir, `${instanceId}.json`);
    this.lockPath = path.join(this.dir, `${instanceId}.lock`);
  }

  loadPrefs(): InstancePrefs {
    const defaults: InstancePrefs = { scale: 1.0, alwaysOnTop: true };
    try {
      if (!fs.existsSync(this.prefsPath)) {
        return defaults;
      }
      const parsed = JSON.parse(fs.readFileSync(this.prefsPath, "utf-8")) as Partial<InstancePrefs>;
      return {
        x: typeof parsed.x === "number" && Number.isFinite(parsed.x) ? Math.round(parsed.x) : undefined,
        y: typeof parsed.y === "number" && Number.isFinite(parsed.y) ? Math.round(parsed.y) : undefined,
        scale:
          typeof parsed.scale === "number" && Number.isFinite(parsed.scale) && parsed.scale > 0
            ? parsed.scale
            : 1.0,
        alwaysOnTop: typeof parsed.alwaysOnTop === "boolean" ? parsed.alwaysOnTop : true,
      };
    } catch {
      return defaults;
    }
  }

  savePrefs(patch: Partial<InstancePrefs>): InstancePrefs {
    fs.mkdirSync(this.dir, { recursive: true });
    const next = { ...this.loadPrefs(), ...patch };
    const tmp = `${this.prefsPath}.tmp-${process.pid}`;
    fs.writeFileSync(tmp, JSON.stringify(next, null, 2), "utf-8");
    fs.renameSync(tmp, this.prefsPath);
    return next;
  }

  acquireInstanceLock(): boolean {
    fs.mkdirSync(this.dir, { recursive: true });
    if (fs.existsSync(this.lockPath)) {
      try {
        const parsed = JSON.parse(fs.readFileSync(this.lockPath, "utf-8")) as { pid?: number };
        if (typeof parsed.pid === "number" && isPidAlive(parsed.pid)) {
          return false;
        }
      } catch {
        // Corrupt lock file -> reclaim
      }
    }
    const tmp = `${this.lockPath}.tmp-${process.pid}`;
    fs.writeFileSync(tmp, JSON.stringify({ pid: process.pid, instanceId: this.instanceId }), "utf-8");
    fs.renameSync(tmp, this.lockPath);
    this.heldLock = true;
    return true;
  }

  releaseInstanceLock(): void {
    if (!this.heldLock && !fs.existsSync(this.lockPath)) {
      return;
    }
    try {
      if (fs.existsSync(this.lockPath)) {
        const parsed = JSON.parse(fs.readFileSync(this.lockPath, "utf-8")) as { pid?: number };
        if (parsed.pid === process.pid) {
          fs.unlinkSync(this.lockPath);
        }
      }
    } catch {
      // Ignore cleanup errors
    } finally {
      this.heldLock = false;
    }
  }
}
