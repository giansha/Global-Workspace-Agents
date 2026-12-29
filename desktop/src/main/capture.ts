import { desktopCapturer } from "electron";
import type { ScreenCaptureResult } from "../shared/types";
import type { WindowManager } from "./windows";

export async function captureCurrentDisplay(windows: WindowManager): Promise<ScreenCaptureResult> {
  try {
    return await windows.withWindowsHidden(async () => {
      const display = windows.getPetDisplay();
      const targetWidth = Math.min(1920, Math.max(640, Math.round(display.size.width)));
      const targetHeight = Math.min(1080, Math.max(480, Math.round(display.size.height)));

      const sources = await desktopCapturer.getSources({
        types: ["screen"],
        thumbnailSize: { width: targetWidth, height: targetHeight },
      });

      if (!sources || sources.length === 0) {
        return {
          ok: false,
          error:
            process.platform === "darwin"
              ? "Screen capture blocked. Grant Screen Recording permission in System Settings > Privacy & Security."
              : "No screen capture sources were available.",
        };
      }

      const displayIdStr = String(display.id);
      const matched = sources.find((s) => s.display_id === displayIdStr) ?? sources[0];
      const pngBuffer = matched.thumbnail.toPNG();
      if (!pngBuffer || pngBuffer.length === 0) {
        return {
          ok: false,
          error:
            process.platform === "darwin"
              ? "Captured empty image. Please grant macOS Screen Recording permission and retry."
              : "Screen capture returned an empty image.",
        };
      }
      const size = matched.thumbnail.getSize();
      return {
        ok: true,
        pngBase64: pngBuffer.toString("base64"),
        width: size.width,
        height: size.height,
      };
    });
  } catch (err) {
    return {
      ok: false,
      error: `Screenshot failed: ${String(err)}`,
    };
  }
}
