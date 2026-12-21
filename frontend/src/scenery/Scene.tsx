import { useId, type ReactNode } from "react";
import { mix, PALETTES, type Palette, type TimeOfDay } from "./palettes";
import { usePhoto } from "./photo";
import { dune, H, landform, pines, ridge, stars, W } from "./shapes";

/** The drawn scenes, plus "photo": the person's own picture (src/scenery/photo.ts). */
export type SceneName = "ridgeline" | "dunes" | "coast" | "glow" | "photo";

export const SCENES: { value: Exclude<SceneName, "photo">; label: string; note: string }[] = [
  { value: "ridgeline", label: "Ridgeline", note: "Mountains over a still lake" },
  { value: "dunes", label: "Dunes", note: "Wind-shaped sand to the horizon" },
  { value: "coast", label: "Coast", note: "Open sea and headlands" },
  { value: "glow", label: "Glow", note: "Soft color, no landscape" },
];

/* The landforms never change, so they are drawn once and shared by every render and thumbnail. */
let ridgelineShapes: ReturnType<typeof drawRidgeline> | null = null;
function drawRidgeline() {
  const far = ridge({ seed: 11, base: 610, rise: 400, scale: 250, peaks: 1.5 });
  const mid = ridge({ seed: 29, base: 680, rise: 250, scale: 170, peaks: 1.4 });
  const low = ridge({ seed: 41, base: 748, rise: 130, scale: 140, peaks: 1.2, octaves: 4 });
  const shore = ridge({ seed: 53, base: 800, rise: 36, scale: 110, octaves: 3 });
  const trees =
    pines({ seed: 7, on: shore.top, x0: -10, x1: 470, count: 36, height: [34, 96] }) +
    " " +
    pines({ seed: 9, on: shore.top, x0: 1100, x1: 1610, count: 40, height: [30, 104] });
  return { far, mid, low, shore, trees };
}

let duneShapes: ReturnType<typeof drawDunes> | null = null;
function drawDunes() {
  return [
    dune({ seed: 5, base: 640, rise: 60, length: 640 }),
    dune({ seed: 8, base: 712, rise: 130, length: 900 }),
    dune({ seed: 13, base: 810, rise: 190, length: 1250 }),
    dune({ seed: 21, base: 960, rise: 230, length: 1750 }),
  ];
}

let coastShapes: ReturnType<typeof drawCoast> | null = null;
function drawCoast() {
  return {
    island: landform({ seed: 3, from: 180, to: 560, base: 612, rise: 30, scale: 60, lean: 0.4 }),
    headland: landform({ seed: 17, from: 960, to: 2300, base: 648, rise: 270, scale: 110, lean: 0.07 }),
    point: landform({ seed: 19, from: 1240, to: 1900, base: 614, rise: 60, scale: 90, lean: 0.2 }),
    cliff: landform({ seed: 31, from: -400, to: 660, base: 1010, rise: 330, scale: 100, lean: 0.8 }),
  };
}

let starField: ReturnType<typeof stars> | null = null;

/** The sky, the sun or moon and (at night) the stars, down to `horizon`. */
function Sky({ p, id, horizon }: { p: Palette; id: string; horizon: number }) {
  const [x, y, r] = p.at;
  starField ??= stars(4, 170, 620);
  return (
    <>
      <defs>
        <linearGradient id={`${id}-sky`} x1="0" y1="0" x2="0" y2={horizon} gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor={p.sky[0]} />
          <stop offset="0.58" stopColor={p.sky[1]} />
          <stop offset="1" stopColor={p.sky[2]} />
        </linearGradient>
        <radialGradient id={`${id}-glow`} cx={x} cy={y} r={r * (p.moon ? 9 : 12)} gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor={p.glow} />
          <stop offset="1" stopColor={p.glow} stopOpacity="0" />
        </radialGradient>
      </defs>
      <rect width={W} height={H} fill={`url(#${id}-sky)`} />
      {p.stars > 0 && (
        <g fill="#ffffff">
          {starField.slice(0, p.stars).map((s, i) => (
            <circle key={i} cx={s.x} cy={s.y} r={s.r} opacity={s.o} />
          ))}
        </g>
      )}
      <circle cx={x} cy={y} r={r * (p.moon ? 9 : 12)} fill={`url(#${id}-glow)`} />
      {p.moon && (
        <defs>
          <mask id={`${id}-phase`}>
            <circle cx={x} cy={y} r={r} fill="#fff" />
            <circle cx={x + r * 0.46} cy={y - r * 0.2} r={r * 0.9} fill="#000" />
          </mask>
        </defs>
      )}
      {p.moon && <circle cx={x} cy={y} r={r} fill={p.body} opacity="0.08" />}
      <circle cx={x} cy={y} r={r} fill={p.body} opacity={p.moon ? 0.95 : 0.9} mask={p.moon ? `url(#${id}-phase)` : undefined} />
    </>
  );
}

/** Light falling on the upper slopes of a range: bright at the summits, the range's own tone below. */
function Summit({ id, top, bottom, peak, body }: { id: string; top: number; bottom: number; peak: string; body: string }) {
  return (
    <defs>
      <linearGradient id={id} x1="0" y1={top} x2="0" y2={bottom} gradientUnits="userSpaceOnUse">
        <stop offset="0" stopColor={peak} />
        <stop offset="0.55" stopColor={body} />
      </linearGradient>
    </defs>
  );
}

/** A band of haze lying between two ranges: what makes the far ones feel far. */
function Mist({ id, y, h, color, o = 0.6 }: { id: string; y: number; h: number; color: string; o?: number }) {
  return (
    <>
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={color} stopOpacity="0" />
          <stop offset="0.6" stopColor={color} stopOpacity={o} />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <rect x="0" y={y} width={W} height={h} fill={`url(#${id})`} />
    </>
  );
}

function Ridgeline({ p, id }: { p: Palette; id: string }) {
  ridgelineShapes ??= drawRidgeline();
  const s = ridgelineShapes;
  const tone = (t: number) => mix(p.haze, p.near, t);
  const night = p.moon;
  const land = (
    <>
      <path d={s.mid.path} fill={`url(#${id}-lit2)`} />
      <path d={s.low.path} fill={tone(0.66)} />
      <path d={s.shore.path} fill={tone(0.88)} />
      <path d={s.trees} fill={tone(0.95)} />
    </>
  );
  return (
    <>
      <Sky p={p} id={id} horizon={800} />
      <Summit id={`${id}-lit1`} top={220} bottom={600} peak={p.lit} body={tone(night ? 0.34 : 0.22)} />
      <Summit id={`${id}-lit2`} top={400} bottom={672} peak={mix(p.lit, tone(0.44), 0.45)} body={tone(0.44)} />
      <path d={s.far.path} fill={`url(#${id}-lit1)`} />
      <Mist id={`${id}-m1`} y={540} h={130} color={p.haze} o={night ? 0.3 : 0.5} />
      {land}
      <Mist id={`${id}-m2`} y={712} h={80} color={p.haze} o={night ? 0.22 : 0.35} />
      <defs>
        <linearGradient id={`${id}-water`} x1="0" y1="800" x2="0" y2={H} gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor={p.water[0]} />
          <stop offset="1" stopColor={p.water[1]} />
        </linearGradient>
        <clipPath id={`${id}-lake`}>
          <rect x="0" y="800" width={W} height={H - 800} />
        </clipPath>
        <filter id={`${id}-soft`} x="-5%" y="-5%" width="110%" height="110%">
          <feGaussianBlur stdDeviation="1.5 4" />
        </filter>
        <radialGradient id={`${id}-sheen`} cx={p.at[0]} cy="860" r="320" gradientUnits="userSpaceOnUse" gradientTransform={`translate(${p.at[0]} 860) scale(0.35 1) translate(${-p.at[0]} -860)`}>
          <stop offset="0" stopColor={p.glow} />
          <stop offset="1" stopColor={p.glow} stopOpacity="0" />
        </radialGradient>
      </defs>
      <rect x="0" y="800" width={W} height={H - 800} fill={`url(#${id}-water)`} />
      <g clipPath={`url(#${id}-lake)`}>
        <g transform="translate(0 1600) scale(1 -1)" opacity={night ? 0.32 : 0.3} filter={`url(#${id}-soft)`}>
          {land}
        </g>
        <rect x="0" y="800" width={W} height={H - 800} fill={`url(#${id}-sheen)`} opacity={night ? 0.6 : 0.8} />
        <g stroke={night ? "#9fb2ff" : "#ffffff"} strokeOpacity={night ? 0.12 : 0.45} strokeWidth="1.2">
          {[818, 842, 872, 908, 950].map((y, i) => (
            <line key={y} x1={120 + i * 170} x2={560 + i * 210} y1={y} y2={y} />
          ))}
        </g>
      </g>
    </>
  );
}

function Dunes({ p, id }: { p: Palette; id: string }) {
  duneShapes ??= drawDunes();
  const tones = [0.16, 0.38, 0.62, 0.86];
  return (
    <>
      <Sky p={p} id={id} horizon={660} />
      {duneShapes.map((d, i) => {
        const base = mix(mix(p.haze, p.sand, 0.45), mix(p.sand, p.near, 0.35), tones[i]);
        // Crests catch the light; the body of each dune falls into its own shade.
        const lit = mix(base, p.moon ? "#3a4a7a" : "#fff8ee", p.moon ? 0.18 : 0.45);
        return (
          <g key={i}>
            <defs>
              <linearGradient id={`${id}-d${i}`} x1="0" y1="0" x2="0.18" y2="1">
                <stop offset="0" stopColor={lit} />
                <stop offset="0.45" stopColor={base} />
              </linearGradient>
            </defs>
            <path d={d.path} fill={`url(#${id}-d${i})`} />
            {i === 1 && <Mist id={`${id}-dm`} y={620} h={110} color={p.haze} o={p.moon ? 0.25 : 0.55} />}
          </g>
        );
      })}
      <g fill="none" stroke={p.moon ? "#8d9bd0" : "#ffffff"} strokeOpacity={p.moon ? 0.07 : 0.35} strokeWidth="1.4">
        {[0, 1, 2, 3, 4].map((i) => (
          <path key={i} d={`M${-40 + i * 60} ${930 - i * 18} C ${380 + i * 40} ${880 - i * 30}, ${820 + i * 30} ${990 - i * 20}, ${1660} ${900 - i * 26}`} />
        ))}
      </g>
    </>
  );
}

function Coast({ p, id }: { p: Palette; id: string }) {
  coastShapes ??= drawCoast();
  const s = coastShapes;
  const tone = (t: number) => mix(mix(p.haze, p.rock, 0.35), p.rock, t);
  const [sx] = p.at;
  const lx = 1052;
  const ly = s.headland.top(lx) + 2;
  return (
    <>
      <Sky p={p} id={id} horizon={612} />
      <defs>
        <linearGradient id={`${id}-sea`} x1="0" y1="612" x2="0" y2={H} gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor={mix(p.water[0], p.sky[2], 0.4)} />
          <stop offset="1" stopColor={p.water[1]} />
        </linearGradient>
        <linearGradient id={`${id}-glint`} x1="0" y1="612" x2="0" y2={H} gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor={p.body} stopOpacity={p.moon ? 0.5 : 0.85} />
          <stop offset="1" stopColor={p.body} stopOpacity="0" />
        </linearGradient>
      </defs>
      <rect x="0" y="612" width={W} height={H - 612} fill={`url(#${id}-sea)`} />
      <g fill={`url(#${id}-glint)`}>
        {Array.from({ length: 18 }, (_, i) => {
          const y = 618 + i * i * 1.15 + i * 6;
          const w = 26 + i * 7 + ((i * 37) % 23);
          return <rect key={i} x={sx - w / 2 + ((i * 53) % 31) - 15} y={y} width={w} height={1.6 + i * 0.12} rx="1" />;
        })}
      </g>
      <path d={s.island.path} fill={tone(0.12)} />
      <path d={s.point.path} fill={tone(0.3)} />
      <Mist id={`${id}-cm`} y={568} h={70} color={p.haze} o={p.moon ? 0.2 : 0.45} />
      <Summit id={`${id}-hl`} top={380} bottom={648} peak={mix(tone(0.62), p.lit, p.moon ? 0.12 : 0.35)} body={tone(0.7)} />
      <path d={s.headland.path} fill={`url(#${id}-hl)`} />
      <Lighthouse x={lx} y={ly} p={p} id={id} />
      <g fill="none" stroke={p.moon ? "#9fb2ff" : "#ffffff"} strokeOpacity={p.moon ? 0.1 : 0.5} strokeWidth="1.3" strokeLinecap="round">
        {[0, 1, 2, 3].map((i) => (
          <path key={i} d={`M${560 + i * 90} ${700 + i * 62} q 120 -10 240 0 t 240 0 t 240 0`} />
        ))}
      </g>
      <Summit id={`${id}-cl`} top={680} bottom={1000} peak={mix(tone(0.92), p.lit, p.moon ? 0.06 : 0.22)} body={tone(0.96)} />
      <path d={s.cliff.path} fill={`url(#${id}-cl)`} />
    </>
  );
}

/** A lighthouse on the headland: its lamp is lit at night and at dusk. */
function Lighthouse({ x, y, p, id }: { x: number; y: number; p: Palette; id: string }) {
  const lit = p.moon || p.at[1] > 560;
  const wall = p.moon ? "#c9cfe6" : "#fbfbfd";
  const band = p.moon ? "#7c3b48" : "#c8473f";
  return (
    <g>
      {lit && (
        <>
          <defs>
            <radialGradient id={`${id}-lamp`} cx={x} cy={y - 64} r="70" gradientUnits="userSpaceOnUse">
              <stop offset="0" stopColor="#ffe9a8" stopOpacity="0.9" />
              <stop offset="1" stopColor="#ffe9a8" stopOpacity="0" />
            </radialGradient>
          </defs>
          <circle cx={x} cy={y - 64} r="70" fill={`url(#${id}-lamp)`} />
        </>
      )}
      <path d={`M${x - 9} ${y} L${x - 6} ${y - 56} L${x + 6} ${y - 56} L${x + 9} ${y} Z`} fill={wall} opacity={p.moon ? 0.55 : 0.95} />
      <path d={`M${x - 8.2} ${y - 18} L${x - 7.4} ${y - 30} L${x + 7.4} ${y - 30} L${x + 8.2} ${y - 18} Z`} fill={band} opacity={p.moon ? 0.6 : 0.9} />
      <rect x={x - 5} y={y - 66} width="10" height="10" rx="1.5" fill={lit ? "#ffe9a8" : "#e8eef5"} opacity={lit ? 1 : 0.9} />
      <path d={`M${x - 7} ${y - 66} L${x} ${y - 73} L${x + 7} ${y - 66} Z`} fill={p.moon ? "#3b4565" : "#3d4a5c"} />
    </g>
  );
}

/** One scene at one time of day, drawn to cover its box from the bottom up. */
export function Scene({ scene, time, className }: { scene: SceneName; time: TimeOfDay; className?: string }) {
  const id = `s${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const p = PALETTES[time];
  if (scene === "photo") return <PhotoScene night={time === "night"} className={className} />;
  if (scene === "glow") return <div className={className} style={{ background: glow(time) }} aria-hidden />;
  let body: ReactNode;
  if (scene === "dunes") body = <Dunes p={p} id={id} />;
  else if (scene === "coast") body = <Coast p={p} id={id} />;
  else body = <Ridgeline p={p} id={id} />;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMax slice" className={className} aria-hidden focusable="false">
      {body}
    </svg>
  );
}

/** The soft four-corner glow the app used before it had scenery, kept for people who like it calm. */
function glow(time: TimeOfDay): string {
  if (time === "night") {
    return [
      "radial-gradient(42% 52% at 10% 6%, rgb(40 92 230 / 0.5), transparent 70%)",
      "radial-gradient(38% 46% at 94% 14%, rgb(128 64 210 / 0.42), transparent 70%)",
      "radial-gradient(46% 52% at 72% 98%, rgb(16 140 128 / 0.38), transparent 70%)",
      "radial-gradient(40% 42% at 6% 94%, rgb(170 80 60 / 0.28), transparent 70%)",
      "#08090e",
    ].join(", ");
  }
  return [
    "radial-gradient(42% 52% at 10% 6%, rgb(118 168 255 / 0.55), transparent 70%)",
    "radial-gradient(38% 46% at 94% 14%, rgb(196 150 255 / 0.45), transparent 70%)",
    "radial-gradient(46% 52% at 72% 98%, rgb(110 220 205 / 0.42), transparent 70%)",
    "radial-gradient(40% 42% at 6% 94%, rgb(255 190 150 / 0.38), transparent 70%)",
    "#eef0f6",
  ].join(", ");
}

/**
 * The person's picture, covering its box at any size and shape: it is cropped, never stretched, around
 * the point they chose. A wash evens it out so text and glass read over it: lighter by day, darker at
 * night, and stronger the further the picture is from that.
 */
export function PhotoScene({ night, className }: { night: boolean; className?: string }) {
  const { photo } = usePhoto();
  if (!photo) return <div className={className} aria-hidden />;
  const wash = night ? `rgb(6 8 16 / ${(0.28 + 0.34 * photo.light).toFixed(2)})` : `rgb(255 255 255 / ${(0.08 + 0.3 * (1 - photo.light)).toFixed(2)})`;
  return (
    <div className={className} style={{ position: "relative", overflow: "hidden" }} aria-hidden>
      <img
        src={photo.url}
        alt=""
        decoding="async"
        draggable={false}
        style={{ position: "absolute", inset: 0, width: "100%", height: "100%", objectFit: "cover", objectPosition: `${photo.focus.x}% ${photo.focus.y}%` }}
      />
      <div style={{ position: "absolute", inset: 0, background: wash }} />
    </div>
  );
}
