import { useState } from "react";
import { useScenery } from "@/hooks/useScenery";
import type { TimeOfDay } from "./palettes";
import { Scene, type SceneName } from "./Scene";

type Shown = { key: string; scene: SceneName; time: TimeOfDay };

/**
 * The scene behind every page, fixed to the window. When the theme, the hour or the chosen scene changes,
 * the new view fades in over the old one instead of cutting, and the old one is dropped once it's covered.
 */
export function Backdrop() {
  const { scene, time } = useScenery();
  const key = `${scene}:${time}`;
  const [shown, setShown] = useState<{ cur: Shown; prev: Shown | null }>({ cur: { key, scene, time }, prev: null });
  if (shown.cur.key !== key) setShown({ cur: { key, scene, time }, prev: shown.cur });
  return (
    <div className="scenery" aria-hidden data-scene={shown.cur.scene} data-time={shown.cur.time}>
      {shown.prev && <Scene key={shown.prev.key} scene={shown.prev.scene} time={shown.prev.time} className="absolute inset-0 h-full w-full" />}
      <div key={shown.cur.key} className="absolute inset-0 animate-[fade_900ms_var(--ease-out)]" onAnimationEnd={() => setShown((s) => (s.prev ? { ...s, prev: null } : s))}>
        <Scene scene={shown.cur.scene} time={shown.cur.time} className="h-full w-full" />
      </div>
      <div className="scenery-grain" />
    </div>
  );
}
