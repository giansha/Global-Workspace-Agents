import { resolveSpriteAsset } from "../shared/state-machine";
import type { DesktopSnapshot, GWADesktopBridge } from "../shared/types";

declare global {
  interface Window {
    gwaDesktop: GWADesktopBridge;
  }
}

const DRAG_THRESHOLD_PX = 5;

const rootEl = document.getElementById("pet-root") as HTMLDivElement;
const videoA = document.getElementById("pet-video-a") as HTMLVideoElement;
const videoB = document.getElementById("pet-video-b") as HTMLVideoElement;
const imgEl = document.getElementById("pet-img") as HTMLImageElement;
const fallbackEl = document.getElementById("pet-fallback") as HTMLDivElement;
const badgeEl = document.getElementById("pet-badge") as HTMLDivElement;

let activeVideoSlot: "a" | "b" = "a";
let currentAssetUrl = "";
let pointerDown = false;
let isDragging = false;
let startX = 0;
let startY = 0;

function showElement(el: HTMLElement): void {
  el.classList.remove("hidden");
}

function hideElement(el: HTMLElement): void {
  el.classList.add("hidden");
}

function renderSprite(snapshot: DesktopSnapshot): void {
  const pet = snapshot.activePet;
  const resolved = resolveSpriteAsset(pet, snapshot.effectivePetState);

  if (!pet || !resolved) {
    currentAssetUrl = "";
    hideElement(videoA);
    hideElement(videoB);
    hideElement(imgEl);
    showElement(fallbackEl);
    return;
  }

  const encodedPath = resolved.relPath
    .split("/")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
  const assetUrl = `${snapshot.daemonBaseUrl}/api/pets/${encodeURIComponent(pet.id)}/assets/${encodedPath}`;
  if (assetUrl === currentAssetUrl) {
    return;
  }
  currentAssetUrl = assetUrl;
  hideElement(fallbackEl);

  if (resolved.isVideo) {
    hideElement(imgEl);
    const nextSlot = activeVideoSlot === "a" ? "b" : "a";
    const nextVideo = nextSlot === "a" ? videoA : videoB;
    const prevVideo = activeVideoSlot === "a" ? videoA : videoB;

    nextVideo.src = assetUrl;
    nextVideo.load();
    const swap = () => {
      if (currentAssetUrl !== assetUrl) return;
      showElement(nextVideo);
      hideElement(prevVideo);
      prevVideo.pause();
      activeVideoSlot = nextSlot;
      void nextVideo.play().catch(() => {});
    };
    nextVideo.addEventListener("loadeddata", swap, { once: true });
    nextVideo.addEventListener(
      "error",
      () => {
        if (currentAssetUrl !== assetUrl) return;
        hideElement(videoA);
        hideElement(videoB);
        showElement(fallbackEl);
      },
      { once: true },
    );
  } else {
    hideElement(videoA);
    hideElement(videoB);
    videoA.pause();
    videoB.pause();
    imgEl.src = assetUrl;
    imgEl.onerror = () => {
      hideElement(imgEl);
      showElement(fallbackEl);
    };
    showElement(imgEl);
  }
}

function renderBadge(snapshot: DesktopSnapshot): void {
  badgeEl.className = "pet-badge";
  if (snapshot.pendingApprovals.length > 0) {
    badgeEl.classList.add("approval");
    badgeEl.textContent = String(snapshot.pendingApprovals.length);
  } else if (snapshot.ui.sleeping) {
    badgeEl.classList.add("sleeping");
    badgeEl.textContent = "Zzz";
  } else if (snapshot.effectivePetState === "proactive" || snapshot.transientBubble?.proactive) {
    badgeEl.classList.add("proactive");
    badgeEl.textContent = "!";
  } else if (!snapshot.online) {
    badgeEl.classList.add("offline");
    badgeEl.textContent = "·";
  } else {
    badgeEl.classList.add("hidden");
    badgeEl.textContent = "";
  }
}

function applySnapshot(snapshot: DesktopSnapshot): void {
  rootEl.dataset.state = snapshot.effectivePetState;
  rootEl.classList.toggle("dragging", snapshot.dragging);
  renderSprite(snapshot);
  renderBadge(snapshot);
}

// Pointer click-vs-drag handling
rootEl.addEventListener("pointerdown", (ev) => {
  if (ev.button !== 0) return;
  pointerDown = true;
  isDragging = false;
  startX = ev.screenX;
  startY = ev.screenY;
  rootEl.setPointerCapture(ev.pointerId);
});

rootEl.addEventListener("pointermove", (ev) => {
  if (!pointerDown) return;
  const dist = Math.hypot(ev.screenX - startX, ev.screenY - startY);
  if (!isDragging && dist > DRAG_THRESHOLD_PX) {
    isDragging = true;
    window.gwaDesktop.startDrag(startX, startY);
  }
  if (isDragging) {
    window.gwaDesktop.moveDrag(ev.screenX, ev.screenY);
  }
});

const finishPointer = (ev: PointerEvent) => {
  if (!pointerDown) return;
  pointerDown = false;
  if (rootEl.hasPointerCapture(ev.pointerId)) {
    rootEl.releasePointerCapture(ev.pointerId);
  }
  if (isDragging) {
    isDragging = false;
    window.gwaDesktop.endDrag();
  } else if (ev.type === "pointerup" && ev.button === 0) {
    void window.gwaDesktop.toggleExpanded();
  }
};

rootEl.addEventListener("pointerup", finishPointer);
rootEl.addEventListener("pointercancel", finishPointer);

rootEl.addEventListener("contextmenu", (ev) => {
  ev.preventDefault();
  window.gwaDesktop.openContextMenu();
});

// Drag-and-drop image directly onto pet stages image and expands card
rootEl.addEventListener("dragover", (ev) => {
  ev.preventDefault();
  rootEl.classList.add("drop-hover");
});

rootEl.addEventListener("dragleave", () => {
  rootEl.classList.remove("drop-hover");
});

rootEl.addEventListener("drop", async (ev) => {
  ev.preventDefault();
  rootEl.classList.remove("drop-hover");
  const files = Array.from(ev.dataTransfer?.files ?? []).filter((f) =>
    f.type.startsWith("image/"),
  );
  for (const file of files) {
    const buf = await file.arrayBuffer();
    let binary = "";
    const bytes = new Uint8Array(buf);
    for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
    await window.gwaDesktop.stageDroppedImage({
      name: file.name || "dropped.png",
      mimeType: file.type || "image/png",
      base64: btoa(binary),
    });
  }
});

async function boot(): Promise<void> {
  const initial = await window.gwaDesktop.getBootstrap();
  applySnapshot(initial);
  window.gwaDesktop.onStateUpdate(applySnapshot);
}

void boot();
