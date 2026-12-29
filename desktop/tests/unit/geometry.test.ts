import { describe, expect, it } from "vitest";
import {
  clampToWorkArea,
  computePetSize,
  computePopoverBounds,
} from "../../src/main/geometry";

describe("geometry", () => {
  const workArea = { x: 0, y: 0, width: 1920, height: 1080 };

  it("clamps pet scaled dimensions to [96, 360]", () => {
    expect(computePetSize({ width: 160, height: 160 }, 1.0)).toEqual({ width: 160, height: 160 });
    expect(computePetSize({ width: 160, height: 160 }, 0.2)).toEqual({ width: 96, height: 96 });
    expect(computePetSize({ width: 300, height: 300 }, 2.0)).toEqual({ width: 360, height: 360 });
  });

  it("anchors expanded card to the right of pet by default and flips left near right edge", () => {
    const pet = { x: 400, y: 500, width: 160, height: 160 };
    const rightBounds = computePopoverBounds(pet, { width: 360, height: 420 }, "expanded", workArea);
    expect(rightBounds.x).toBe(400 + 160 + 12);
    expect(rightBounds.y + rightBounds.height).toBeLessThanOrEqual(workArea.y + workArea.height);

    const petNearRight = { x: 1700, y: 500, width: 160, height: 160 };
    const leftBounds = computePopoverBounds(petNearRight, { width: 360, height: 420 }, "expanded", workArea);
    expect(leftBounds.x).toBe(1700 - 12 - 360);
    expect(leftBounds.x).toBeGreaterThanOrEqual(workArea.x);
  });

  it("anchors bubble and approval above pet by default and flips when near top edge", () => {
    const pet = { x: 800, y: 400, width: 160, height: 160 };
    const above = computePopoverBounds(pet, { width: 300, height: 100 }, "bubble", workArea);
    expect(above.y).toBe(400 - 100 - 10);
    expect(above.x).toBe(800 + 80 - 150);

    const petNearTop = { x: 800, y: 20, width: 160, height: 160 };
    const flipped = computePopoverBounds(petNearTop, { width: 340, height: 220 }, "approval", workArea);
    expect(flipped.y).toBeGreaterThanOrEqual(workArea.y);
    expect(flipped.x + flipped.width).toBeLessThanOrEqual(workArea.x + workArea.width);
  });

  it("handles negative multi-monitor coordinates and tight bottom-right corners cleanly (Review Focus #4)", () => {
    const leftMonitor = { x: -1920, y: 0, width: 1920, height: 1080 };
    const petCorner = { x: -160, y: 920, width: 160, height: 160 };
    const expanded = computePopoverBounds(petCorner, { width: 360, height: 420 }, "expanded", leftMonitor);

    expect(Number.isFinite(expanded.x) && Number.isFinite(expanded.y)).toBe(true);
    expect(expanded.x).toBeGreaterThanOrEqual(leftMonitor.x);
    expect(expanded.x + expanded.width).toBeLessThanOrEqual(leftMonitor.x + leftMonitor.width);
    expect(expanded.y).toBeGreaterThanOrEqual(leftMonitor.y);
    expect(expanded.y + expanded.height).toBeLessThanOrEqual(leftMonitor.y + leftMonitor.height);
    // Flipped to the left of pet on negative-X monitor
    expect(expanded.x).toBe(-160 - 12 - 360);

    const clamped = clampToWorkArea({ x: -2200, y: 1200, width: 300, height: 200 }, leftMonitor);
    expect(clamped).toEqual({ x: -1920, y: 880, width: 300, height: 200 });
  });
});
