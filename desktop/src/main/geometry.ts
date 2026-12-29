import type { PopoverMode, Rect, Size } from "../shared/types";

const MIN_PET_DIM = 96;
const MAX_PET_DIM = 360;
const SIDE_GAP = 12;
const VERTICAL_GAP = 10;

function clamp(value: number, min: number, max: number): number {
  if (max < min) {
    return min;
  }
  return Math.max(min, Math.min(max, value));
}

export function computePetSize(manifestSize: Size, scale: number): Size {
  const safeScale = Number.isFinite(scale) && scale > 0 ? scale : 1.0;
  const rawW = Math.round((manifestSize.width || 160) * safeScale);
  const rawH = Math.round((manifestSize.height || 160) * safeScale);
  return {
    width: clamp(rawW, MIN_PET_DIM, MAX_PET_DIM),
    height: clamp(rawH, MIN_PET_DIM, MAX_PET_DIM),
  };
}

export function clampToWorkArea(rect: Rect, workArea: Rect): Rect {
  const width = Math.max(1, Math.round(rect.width));
  const height = Math.max(1, Math.round(rect.height));
  const maxX = workArea.x + workArea.width - width;
  const maxY = workArea.y + workArea.height - height;
  return {
    x: Math.round(clamp(rect.x, workArea.x, maxX)),
    y: Math.round(clamp(rect.y, workArea.y, maxY)),
    width,
    height,
  };
}

export function computePopoverBounds(
  petBounds: Rect,
  popoverSize: Size,
  mode: Exclude<PopoverMode, "collapsed">,
  workArea: Rect,
): Rect {
  const width = Math.max(1, Math.round(popoverSize.width));
  const height = Math.max(1, Math.round(popoverSize.height));

  if (mode === "expanded") {
    const rightX = petBounds.x + petBounds.width + SIDE_GAP;
    const leftX = petBounds.x - SIDE_GAP - width;
    const fitsRight = rightX + width <= workArea.x + workArea.width;
    const fitsLeft = leftX >= workArea.x;

    let x: number;
    if (fitsRight) {
      x = rightX;
    } else if (fitsLeft) {
      x = leftX;
    } else {
      x = rightX;
    }

    // Align popover bottom close to pet bottom so it feels anchored beside the pet
    const y = petBounds.y + petBounds.height - height;
    return clampToWorkArea({ x, y, width, height }, workArea);
  }

  // "bubble" or "approval": centered above pet by default; flip side or below if clipped at top
  const centeredX = Math.round(petBounds.x + petBounds.width / 2 - width / 2);
  const aboveY = petBounds.y - height - VERTICAL_GAP;
  if (aboveY >= workArea.y) {
    return clampToWorkArea({ x: centeredX, y: aboveY, width, height }, workArea);
  }

  // Not enough space above: try right, then left, then below
  const rightX = petBounds.x + petBounds.width + SIDE_GAP;
  if (rightX + width <= workArea.x + workArea.width) {
    return clampToWorkArea({ x: rightX, y: petBounds.y, width, height }, workArea);
  }
  const leftX = petBounds.x - SIDE_GAP - width;
  if (leftX >= workArea.x) {
    return clampToWorkArea({ x: leftX, y: petBounds.y, width, height }, workArea);
  }
  const belowY = petBounds.y + petBounds.height + VERTICAL_GAP;
  return clampToWorkArea({ x: centeredX, y: belowY, width, height }, workArea);
}
