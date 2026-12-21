/*
 * Shapes for the scenes, drawn from seeded noise so every visit paints the same landscape. Everything is
 * laid out in a 1600 × 1000 frame that the backdrop scales to cover the window, anchored at the bottom.
 */

export const W = 1600;
export const H = 1000;

/** A small, fast seeded generator (mulberry32). */
export function seeded(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** One-dimensional value noise with smooth (cosine) steps, summed over octaves: 0..1. */
function fbm(seed: number, octaves: number) {
  const r = seeded(seed);
  const lattice = Array.from({ length: 512 }, () => r());
  const at = (t: number) => {
    const i = Math.floor(t);
    const f = t - i;
    const s = (1 - Math.cos(f * Math.PI)) / 2;
    const a = lattice[((i % 512) + 512) % 512];
    const b = lattice[(((i + 1) % 512) + 512) % 512];
    return a + (b - a) * s;
  };
  return (x: number) => {
    let v = 0;
    let amp = 1;
    let freq = 1;
    let norm = 0;
    for (let o = 0; o < octaves; o++) {
      v += amp * at(x * freq + o * 17.3);
      norm += amp;
      amp *= 0.5;
      freq *= 2.1;
    }
    return v / norm;
  };
}

const round = (n: number) => Math.round(n * 10) / 10;

export type Ridge = { path: string; top: (x: number) => number };

/**
 * A ridgeline: `base` is the line's average height, `rise` how far peaks climb above it, `scale` the
 * width of a typical peak in frame units and `peaks` > 1 sharpens summits into mountains.
 */
export function ridge({ seed, base, rise, scale, octaves = 5, peaks = 1, step = 8 }: { seed: number; base: number; rise: number; scale: number; octaves?: number; peaks?: number; step?: number }): Ridge {
  const n = fbm(seed, octaves);
  // Summed noise bunches up around the middle; stretch it so ranges get real summits and saddles.
  const top = (x: number) => base - Math.pow(Math.min(1, Math.max(0, (n(x / scale) - 0.22) / 0.56)), peaks) * rise;
  let d = `M0 ${H} L0 ${round(top(0))}`;
  for (let x = step; x <= W; x += step) d += ` L${x} ${round(top(x))}`;
  d += ` L${W} ${H} Z`;
  return { path: d, top };
}

/**
 * A landform that only spans part of the frame (an island, a headland): it rises from `base` between
 * `from` and `to`, with the outline shaped by noise and an envelope that brings both ends down to the sea.
 */
export function landform({ seed, from, to, base, rise, scale, lean = 0.5 }: { seed: number; from: number; to: number; base: number; rise: number; scale: number; lean?: number }): Ridge {
  const n = fbm(seed, 4);
  const span = to - from;
  const top = (x: number) => {
    const t = Math.min(1, Math.max(0, (x - from) / span));
    // Skew the envelope so the steep side faces the sea: lean < 0.5 rises fast, > 0.5 drops fast.
    const k = t < lean ? Math.sin((t / lean) * (Math.PI / 2)) : Math.cos(((t - lean) / (1 - lean)) * (Math.PI / 2));
    const env = Math.pow(Math.max(0, k), 0.45);
    return base - env * rise * (0.55 + 0.45 * n(x / scale));
  };
  let d = `M${from} ${base}`;
  for (let x = from; x <= to; x += 6) d += ` L${x} ${round(top(x))}`;
  return { path: `${d} L${to} ${base} Z`, top };
}

/** A dune: long, smooth swells with crests leaning one way, like wind-shaped sand. */
export function dune({ seed, base, rise, length }: { seed: number; base: number; rise: number; length: number }): Ridge {
  const r = seeded(seed);
  const phase = r() * Math.PI * 2;
  const wobble = fbm(seed + 1, 2);
  const top = (x: number) => {
    const t = (x / length) * Math.PI * 2 + phase;
    // A skewed sine: gentle windward slope, steeper lee side.
    const s = Math.sin(t + 0.45 * Math.sin(t));
    return base - (s * 0.5 + 0.5) * rise - wobble(x / 300) * rise * 0.25;
  };
  let d = `M0 ${H} L0 ${round(top(0))}`;
  for (let x = 10; x <= W; x += 10) d += ` L${x} ${round(top(x))}`;
  d += ` L${W} ${H} Z`;
  return { path: d, top };
}

/** Pines standing on a ridge between x0 and x1: one path of stacked, slightly ragged tiers. */
export function pines({ seed, on, x0, x1, count, height }: { seed: number; on: (x: number) => number; x0: number; x1: number; count: number; height: [number, number] }): string {
  const r = seeded(seed);
  let d = "";
  for (let i = 0; i < count; i++) {
    const x = x0 + r() * (x1 - x0);
    const h = height[0] + r() * (height[1] - height[0]);
    const foot = on(x) + 6;
    const tiers = 4 + Math.floor(r() * 2);
    const half = h * (0.2 + r() * 0.05);
    const left: string[] = [];
    const right: string[] = [];
    for (let k = 1; k <= tiers; k++) {
      const y = foot - h + (h * 0.88 * k) / tiers;
      const w = (half * k) / tiers;
      right.push(`L${round(x + w)} ${round(y)} L${round(x + w * 0.42)} ${round(y - h * 0.05)}`);
      left.unshift(`L${round(x - w * 0.42)} ${round(y - h * 0.05)} L${round(x - w)} ${round(y)}`);
    }
    d += `M${round(x)} ${round(foot - h)} ${right.join(" ")} L${round(x + 1.5)} ${round(foot)} L${round(x - 1.5)} ${round(foot)} ${left.join(" ")} Z `;
  }
  return d.trim();
}

/** Stars in the upper sky: position, radius and brightness, a few of them brighter. */
export function stars(seed: number, count: number, below: number): { x: number; y: number; r: number; o: number }[] {
  const r = seeded(seed);
  return Array.from({ length: count }, () => {
    const bright = r() > 0.93;
    const y = Math.pow(r(), 1.4) * below;
    return { x: round(r() * W), y: round(y), r: bright ? 1.5 + r() * 0.8 : 0.5 + r() * 0.7, o: round((bright ? 0.75 : 0.25 + r() * 0.45) * (1 - (y / below) * 0.5)) };
  });
}
