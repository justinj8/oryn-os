import { ImagePlus, LoaderCircle } from "lucide-react";
import { useEffect, useRef, useState, type DragEvent, type KeyboardEvent, type PointerEvent } from "react";
import { Button, cx } from "@/components/ui";
import { removePhoto, setFocus, setPhoto, type Focus, type Photo } from "./photo";
import { PhotoScene } from "./Scene";

/** Uploading takes a moment for a large photo; both the tile and the Replace button share this. */
export function usePhotoUpload(onDone: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const take = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      await setPhoto(file);
      onDone();
    } catch (e) {
      setError((e as Error).message || "Couldn't use that image. Try another one.");
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, take };
}

/** The scene tile for the person's own picture: an upload target until there is one, then a choice. */
export function PhotoTile({ photo, chosen, onChoose, upload }: { photo: Photo | null; chosen: boolean; onChoose: () => void; upload: ReturnType<typeof usePhotoUpload> }) {
  const [over, setOver] = useState(false);
  const drop = (e: DragEvent) => {
    e.preventDefault();
    setOver(false);
    void upload.take(e.dataTransfer.files[0]);
  };
  const frame = "relative block aspect-[16/10] overflow-hidden rounded-xl transition-shadow";
  if (!photo) {
    return (
      <label
        key="upload"
        className="group cursor-pointer"
        onDragOver={(e) => (e.preventDefault(), setOver(true))}
        onDragLeave={() => setOver(false)}
        onDrop={drop}
      >
        <input type="file" accept="image/*" className="peer sr-only" disabled={upload.busy} onChange={(e) => (void upload.take(e.target.files?.[0]), (e.target.value = ""))} />
        <span
          className={cx(
            frame,
            "flex flex-col items-center justify-center gap-1.5 border border-dashed border-line-2 bg-fill text-ink-2 peer-focus-visible:ring-2 peer-focus-visible:ring-accent",
            over ? "border-accent bg-accent/10 text-accent" : "group-hover:border-ink-3",
          )}
        >
          {upload.busy ? <LoaderCircle size={20} className="animate-spin" aria-hidden /> : <ImagePlus size={20} aria-hidden />}
          <span className="text-[12.5px] font-medium">{upload.busy ? "Preparing…" : "Upload a picture"}</span>
        </span>
        <span className="mt-2 block text-[13px] font-medium">Your picture</span>
        <span className="block text-[12px] text-ink-3">Any image, fitted to every screen</span>
      </label>
    );
  }
  return (
    <label key="photo" className="group cursor-pointer" onDragOver={(e) => e.preventDefault()} onDrop={drop}>
      <input type="radio" name="scene" value="photo" checked={chosen} onChange={onChoose} className="peer sr-only" />
      <span className={cx(frame, "ring-1 ring-line peer-focus-visible:ring-2 peer-focus-visible:ring-accent", chosen ? "ring-2 ring-accent" : "group-hover:ring-line-2")}>
        <PhotoScene night={false} className="absolute inset-0 h-full w-full" />
      </span>
      <span className="mt-2 block text-[13px] font-medium">Your picture</span>
      <span className="block text-[12px] text-ink-3">
        {photo.width} × {photo.height}, kept in this browser
      </span>
    </label>
  );
}

function useWindowShape() {
  const read = () => (typeof window === "undefined" ? 16 / 10 : window.innerWidth / Math.max(1, window.innerHeight));
  const [shape, setShape] = useState(read);
  useEffect(() => {
    const on = () => setShape(read());
    window.addEventListener("resize", on);
    return () => window.removeEventListener("resize", on);
  }, []);
  return shape;
}

/**
 * The part of the picture a window of `shape` (width / height) shows, as fractions of the picture,
 * the same way `object-fit: cover` with `object-position: x% y%` crops it.
 */
export function cropFor(photo: { width: number; height: number }, shape: number, focus: Focus) {
  const own = photo.width / photo.height;
  const w = shape > own ? 1 : shape / own;
  const h = shape > own ? own / shape : 1;
  return { left: (1 - w) * (focus.x / 100), top: (1 - h) * (focus.y / 100), width: w, height: h };
}

/**
 * The whole picture with the part this window shows outlined. Click or drag to choose the point that
 * always stays in view; arrow keys move it too. Replace and Remove sit beside it.
 */
export function PhotoFocus({ photo, upload }: { photo: Photo; upload: ReturnType<typeof usePhotoUpload> }) {
  const shape = useWindowShape();
  const [draft, setDraft] = useState<Focus | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const replace = useRef<HTMLInputElement>(null);
  const focus = draft ?? photo.focus;
  const crop = cropFor(photo, shape, focus);
  const at = (e: PointerEvent) => {
    const r = box.current!.getBoundingClientRect();
    return { x: ((e.clientX - r.left) / r.width) * 100, y: ((e.clientY - r.top) / r.height) * 100 };
  };
  const keys = (e: KeyboardEvent) => {
    const step = e.shiftKey ? 10 : 2;
    const move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (!move) return;
    e.preventDefault();
    void setFocus({ x: focus.x + move[0], y: focus.y + move[1] });
  };
  return (
    <div className="mt-5 grid gap-5 border-t border-line pt-5 md:grid-cols-[minmax(0,360px)_1fr] md:items-start">
      <div
        ref={box}
        role="slider"
        tabIndex={0}
        aria-label="Point that stays in view"
        aria-valuetext={`${Math.round(focus.x)}% across, ${Math.round(focus.y)}% down`}
        aria-valuenow={Math.round(focus.x)}
        onKeyDown={keys}
        onPointerDown={(e) => (e.currentTarget.setPointerCapture(e.pointerId), setDraft(at(e)))}
        onPointerMove={(e) => draft && setDraft(at(e))}
        onPointerUp={(e) => {
          const f = at(e);
          setDraft(null);
          void setFocus(f);
        }}
        className="relative cursor-crosshair touch-none overflow-hidden rounded-xl ring-1 ring-line select-none"
        style={{ aspectRatio: `${photo.width} / ${photo.height}`, width: "100%", maxWidth: (260 * photo.width) / photo.height }}
      >
        <img src={photo.url} alt="Your picture" draggable={false} className="absolute inset-0 h-full w-full object-cover" />
        <span
          className="absolute rounded-[3px] ring-2 ring-white/95 shadow-[0_0_0_9999px_rgb(0_0_0/0.42)]"
          style={{ left: `${crop.left * 100}%`, top: `${crop.top * 100}%`, width: `${crop.width * 100}%`, height: `${crop.height * 100}%` }}
          aria-hidden
        />
        <span
          className="absolute h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-accent shadow-[0_1px_4px_rgb(0_0_0/0.4)]"
          style={{ left: `${focus.x}%`, top: `${focus.y}%` }}
          aria-hidden
        />
      </div>
      <div className="text-[13px]">
        <p className="font-semibold">Fit to the window</p>
        <p className="mt-1 max-w-[30rem] text-ink-3">
          The picture always fills the window, cropped and never stretched. The outline shows what this window shows. Click or drag on the picture to choose the spot
          that stays in view on every screen.
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <input ref={replace} type="file" accept="image/*" className="sr-only" tabIndex={-1} onChange={(e) => (void upload.take(e.target.files?.[0]), (e.target.value = ""))} />
          <Button size="sm" onClick={() => replace.current?.click()} disabled={upload.busy}>
            {upload.busy ? "Preparing…" : "Replace picture"}
          </Button>
          <Button size="sm" onClick={() => void setFocus({ x: 50, y: 50 })}>
            Center it
          </Button>
          <Button size="sm" variant="danger" onClick={() => void removePhoto()}>
            Remove
          </Button>
        </div>
      </div>
    </div>
  );
}
