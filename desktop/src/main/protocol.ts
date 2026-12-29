import fs from "node:fs";
import path from "node:path";

const MIME_BY_EXT: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".webp": "image/webp",
  ".webm": "video/webm",
  ".wav": "audio/wav",
  ".mp3": "audio/mpeg",
};

export function resolveStaticRendererPath(rendererDir: string, pathname: string): string | null {
  let decoded: string;
  try {
    decoded = decodeURIComponent(pathname || "/");
  } catch {
    return null;
  }
  if (decoded.includes("\0")) {
    return null;
  }
  const normalized = decoded.replace(/\\/g, "/");
  const segments = normalized.split("/").filter((s) => s.length > 0);
  if (segments.some((s) => s === "." || s === "..")) {
    return null;
  }
  const rel = segments.length > 0 ? segments.join(path.sep) : "pet.html";
  const baseResolved = fs.existsSync(rendererDir)
    ? fs.realpathSync(rendererDir)
    : path.resolve(rendererDir);
  const candidate = path.resolve(baseResolved, rel);
  if (candidate !== baseResolved && !candidate.startsWith(baseResolved + path.sep)) {
    return null;
  }
  if (fs.existsSync(candidate)) {
    const realTarget = fs.realpathSync(candidate);
    if (realTarget !== baseResolved && !realTarget.startsWith(baseResolved + path.sep)) {
      return null;
    }
    return realTarget;
  }
  return candidate;
}

export function registerDesktopProtocol(
  rendererDir: string,
  getDaemonUrl: () => string,
): void {
  // Lazy require so unit tests can import resolveStaticRendererPath in plain Node without Electron
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  const { net, protocol } = require("electron") as typeof import("electron");

  protocol.handle("gwa-desktop", async (request) => {
    const url = new URL(request.url);
    if (url.hostname !== "app") {
      return new Response("Forbidden host", { status: 403 });
    }

    // Same-origin streaming reverse proxy to daemonUrl for /daemon/*
    if (url.pathname === "/daemon" || url.pathname.startsWith("/daemon/")) {
      const targetBase = getDaemonUrl().replace(/\/+$/, "");
      if (!targetBase) {
        return new Response(JSON.stringify({ detail: "Daemon URL unavailable" }), {
          status: 503,
          headers: { "content-type": "application/json" },
        });
      }
      const subPath = url.pathname.slice("/daemon".length) || "/";
      const targetUrl = `${targetBase}${subPath}${url.search}`;
      const forwardHeaders = new Headers();
      request.headers.forEach((val, key) => {
        const lower = key.toLowerCase();
        if (lower !== "host" && lower !== "origin" && lower !== "referer") {
          forwardHeaders.set(key, val);
        }
      });

      const method = request.method.toUpperCase();
      const init: RequestInit = {
        method,
        headers: forwardHeaders,
      };
      if (method !== "GET" && method !== "HEAD" && request.body) {
        const buf = await request.arrayBuffer();
        if (buf.byteLength > 0) {
          init.body = new Uint8Array(buf);
        }
      }

      try {
        return await net.fetch(targetUrl, init);
      } catch (err) {
        return new Response(
          JSON.stringify({ detail: `Daemon proxy error: ${String(err)}` }),
          { status: 502, headers: { "content-type": "application/json" } },
        );
      }
    }

    // Static renderer file serving from dist/renderer/
    const resolved = resolveStaticRendererPath(rendererDir, url.pathname);
    if (!resolved || !fs.existsSync(resolved) || !fs.statSync(resolved).isFile()) {
      return new Response("Not Found", { status: 404 });
    }
    const ext = path.extname(resolved).toLowerCase();
    const mime = MIME_BY_EXT[ext] ?? "application/octet-stream";
    const data = fs.readFileSync(resolved);
    return new Response(data, {
      status: 200,
      headers: { "content-type": mime },
    });
  });
}
