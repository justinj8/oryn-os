import { useSyncExternalStore } from "react";

/*
 * The person's own picture behind the app. It is shrunk in the browser to fit any screen without
 * wasting memory, kept in this browser's IndexedDB (too big for localStorage), and never uploaded to
 * the server. The backdrop covers the window with it, centred on the point the person chose.
 */

/** The longest side kept: sharp on a 1440p display, small enough to decode instantly. */
export const MAX_EDGE = 2560;
/** Files bigger than this are refused before decoding; phone photos are well under it. */
export const MAX_BYTES = 40 * 1024 * 1024;

export type Focus = { x: number; y: number }; // percent, 0–100
export type Photo = { url: string; width: number; height: number; focus: Focus; light: number };
type Stored = { blob: Blob; width: number; height: number; focus: Focus; light: number };

/** The size to draw at: the same shape, the longest side at most `max`, never enlarged. */
export function fitWithin(width: number, height: number, max = MAX_EDGE) {
  const scale = Math.min(1, max / Math.max(width, height));
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

export class PhotoError extends Error {}

/** Why a file can't be used, in words for the person, or null when it can be tried. */
export function refuse(file: File): string | null {
  if (!file.type.startsWith("image/")) return "That file isn't an image. Choose a JPEG, PNG, WebP or GIF.";
  if (file.size > MAX_BYTES) return `That image is ${Math.round(file.size / 1024 / 1024)} MB. Choose one under 40 MB.`;
  return null;
}

/** Decode, turn upright (phone photos carry their rotation separately), shrink and re-encode. */
export async function prepare(file: File): Promise<Stored> {
  const why = refuse(file);
  if (why) throw new PhotoError(why);
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    throw new PhotoError("This browser can't read that image. Try saving it as a JPEG or PNG first.");
  }
  const { width, height } = fitWithin(bitmap.width, bitmap.height);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d")!;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(bitmap, 0, 0, width, height);
  bitmap.close();
  const light = lightness(ctx, width, height);
  const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, "image/webp", 0.86));
  const out = blob && blob.type === "image/webp" ? blob : await new Promise<Blob | null>((done) => canvas.toBlob(done, "image/jpeg", 0.86));
  if (!out) throw new PhotoError("Couldn't prepare that image. Try another one.");
  return { blob: out, width, height, focus: { x: 50, y: 50 }, light };
}

/** How light the picture is overall, 0 (black) to 1 (white), from a coarse sample of its pixels. */
function lightness(ctx: CanvasRenderingContext2D, width: number, height: number) {
  const step = Math.max(1, Math.floor(Math.max(width, height) / 48));
  const data = ctx.getImageData(0, 0, width, height).data;
  let sum = 0;
  let n = 0;
  for (let y = 0; y < height; y += step) {
    for (let x = 0; x < width; x += step) {
      const i = (y * width + x) * 4;
      sum += (0.2126 * data[i] + 0.7152 * data[i + 1] + 0.0722 * data[i + 2]) / 255;
      n++;
    }
  }
  return n ? sum / n : 0.5;
}

// ---------------------------------------------------------------- storage (IndexedDB) and the shared store

const DB = "oryn";
const STORE = "backdrop";
const KEY = "photo";

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === "undefined") return reject(new Error("no IndexedDB"));
    const req = indexedDB.open(DB, 1);
    req.onupgradeneeded = () => req.result.createObjectStore(STORE);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function tx<T>(mode: IDBTransactionMode, run: (s: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await open();
  return new Promise((resolve, reject) => {
    const req = run(db.transaction(STORE, mode).objectStore(STORE));
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

let current: Photo | null = null;
let stored: Stored | null = null;
let loaded = false;
const listeners = new Set<() => void>();
const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("oryn.photo") : null;

function show(s: Stored | null) {
  if (current) URL.revokeObjectURL(current.url);
  stored = s;
  current = s ? { url: URL.createObjectURL(s.blob), width: s.width, height: s.height, focus: s.focus, light: s.light } : null;
  loaded = true;
  listeners.forEach((l) => l());
}

async function load() {
  try {
    show((await tx<Stored | undefined>("readonly", (s) => s.get(KEY))) ?? null);
  } catch {
    show(null); // private mode or no IndexedDB: no picture, the scenes still work
  }
}
if (typeof window !== "undefined") void load();
// Other open tabs follow along.
channel?.addEventListener("message", () => void load());

async function save(s: Stored | null) {
  if (s) await tx("readwrite", (st) => st.put(s, KEY));
  else await tx("readwrite", (st) => st.delete(KEY));
  show(s);
  channel?.postMessage("changed");
}

/** Shrink and keep a new picture, replacing any earlier one. */
export async function setPhoto(file: File) {
  const s = await prepare(file);
  try {
    await save(s);
  } catch {
    // Storage refused (private mode, quota): show it for this visit at least.
    show(s);
    throw new PhotoError("Your browser wouldn't store the image, so it will be gone when you reload.");
  }
}

export async function setFocus(focus: Focus) {
  if (!stored) return;
  const next = { ...stored, focus: { x: clamp(focus.x), y: clamp(focus.y) } };
  try {
    await save(next);
  } catch {
    show(next);
  }
}

export async function removePhoto() {
  try {
    await save(null);
  } catch {
    show(null);
  }
}

const clamp = (n: number) => Math.round(Math.min(100, Math.max(0, n)));

function subscribe(onChange: () => void) {
  listeners.add(onChange);
  return () => listeners.delete(onChange);
}

/** The picture, null when there is none, and whether storage has been read yet. */
export function usePhoto(): { photo: Photo | null; loaded: boolean } {
  const photo = useSyncExternalStore(subscribe, () => current, () => null);
  const ready = useSyncExternalStore(subscribe, () => loaded, () => false);
  return { photo, loaded: ready };
}
