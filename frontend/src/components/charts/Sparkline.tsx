/**
 * A trend line with no axes, for a figure that already states its value. Decorative: the full
 * series, with values and hover, is in the chart it sits beside.
 */
export function Sparkline({ values, on, className }: { values: number[]; on?: boolean; className?: string }) {
  if (values.length < 2) return <span className={className} aria-hidden />;
  const w = 120;
  const h = 28;
  const pad = 3; // room for the end dot
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo || 1;
  const x = (i: number) => pad + (i / (values.length - 1)) * (w - pad * 2);
  // A flat series sits mid-height rather than on the floor.
  const y = (v: number) => (hi === lo ? h / 2 : pad + (1 - (v - lo) / span) * (h - pad * 2));
  const d = values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
  const end = values.length - 1;
  const stroke = on ? "var(--accent)" : "var(--ink-3)";
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" className={className} aria-hidden>
      <path d={d} fill="none" stroke={stroke} strokeOpacity={on ? 1 : 0.55} strokeWidth={1.5} strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
      <circle cx={x(end)} cy={y(values[end])} r={2.5} fill={stroke} stroke="var(--panel)" strokeWidth={1} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
