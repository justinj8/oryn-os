/*
 * The light of the scene. Light theme gets three daytime skies that follow the clock; dark theme is
 * always night. Daytime palettes are deliberately high-key (every layer pale) so dark text on frosted
 * glass stays readable wherever a pane sits; the night palette is low-key for the same reason.
 */

export type TimeOfDay = "dawn" | "day" | "dusk" | "night";

export type Palette = {
  /** Sky from the top of the window down to the horizon. */
  sky: [string, string, string];
  /** The sun or moon, its glow, and whether it is the moon. */
  body: string;
  glow: string;
  moon: boolean;
  /** Where the body sits, in the 1600 × 1000 scene, and its radius. */
  at: [number, number, number];
  /** The haze that the farthest ridges fade into, the light on the summits, and the nearest ground. */
  haze: string;
  lit: string;
  near: string;
  /** Sand and rock, for the scenes whose ground isn't forest. */
  sand: string;
  rock: string;
  /** Water, from the shoreline down. */
  water: [string, string];
  /** How many stars to scatter (night only). */
  stars: number;
  /** The plain color behind the scene, shown before it paints and in high-contrast modes. */
  base: string;
};

export const PALETTES: Record<TimeOfDay, Palette> = {
  dawn: {
    sky: ["#a9bfe8", "#e4d6ea", "#fde2cf"],
    body: "#fff6ea",
    glow: "rgb(255 205 172 / 0.8)",
    moon: false,
    at: [440, 590, 46],
    haze: "#f5e2dc",
    lit: "#fff0e4",
    near: "#8c8db4",
    sand: "#e2b49a",
    rock: "#8f879f",
    water: ["#efdce4", "#bdbcd6"],
    stars: 0,
    base: "#ecdfe8",
  },
  day: {
    sky: ["#8fbdec", "#cfe3f5", "#eef5fa"],
    body: "#ffffff",
    glow: "rgb(255 250 228 / 0.85)",
    moon: false,
    at: [1300, 150, 38],
    haze: "#e9f1f8",
    lit: "#ffffff",
    near: "#7896b6",
    sand: "#dcb183",
    rock: "#7f8f8a",
    water: ["#d6e5f2", "#a2bdd5"],
    stars: 0,
    base: "#dfeaf5",
  },
  dusk: {
    sky: ["#8b90c8", "#d9b2c6", "#fcd2b0"],
    body: "#fff0dc",
    glow: "rgb(255 182 132 / 0.82)",
    moon: false,
    at: [1220, 610, 52],
    haze: "#f3d3c6",
    lit: "#ffe6d2",
    near: "#857ba2",
    sand: "#d49a83",
    rock: "#7f6f8c",
    water: ["#efcbc4", "#ad9dbc"],
    stars: 0,
    base: "#ead2d0",
  },
  night: {
    sky: ["#03060f", "#0a1230", "#1d2c58"],
    body: "#eef2ff",
    glow: "rgb(150 172 255 / 0.22)",
    moon: true,
    at: [1300, 140, 24],
    haze: "#1a2648",
    lit: "#4a5a8c",
    near: "#04070e",
    sand: "#2a2744",
    rock: "#0b0f1c",
    water: ["#111b3a", "#03050b"],
    stars: 170,
    base: "#070b18",
  },
};

/** The daytime sky for a local hour: dawn 5–10, day 10–17, dusk otherwise (a light theme at night still glows). */
export function daylight(hour: number): Exclude<TimeOfDay, "night"> {
  if (hour >= 5 && hour < 10) return "dawn";
  if (hour >= 10 && hour < 17) return "day";
  return "dusk";
}

/** Mix two hex colors; t = 0 gives a, t = 1 gives b. Used for atmospheric depth between far and near. */
export function mix(a: string, b: string, t: number): string {
  const pa = parse(a);
  const pb = parse(b);
  const c = pa.map((v, i) => Math.round(v + (pb[i] - v) * t));
  return `#${c.map((v) => v.toString(16).padStart(2, "0")).join("")}`;
}

function parse(hex: string): [number, number, number] {
  const h = hex.replace("#", "");
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)) as [number, number, number];
}
