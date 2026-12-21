import { createPref } from "@/hooks/usePref";
import { useNow } from "@/hooks/useNow";
import { useTheme } from "@/hooks/useTheme";
import { daylight, type TimeOfDay } from "@/scenery/palettes";
import { usePhoto } from "@/scenery/photo";
import type { SceneName } from "@/scenery/Scene";

export type Sky = "clock" | "dawn" | "day" | "dusk";
export type Glass = "clear" | "solid";

const useScene = createPref<SceneName>("oryn.scene", ["ridgeline", "dunes", "coast", "glow", "photo"], "ridgeline");
const useSky = createPref<Sky>("oryn.sky", ["clock", "dawn", "day", "dusk"], "clock");
/* Solid panes swap frosted glass for opaque surfaces: for people who find transparency hard to read. */
const useGlass = createPref<Glass>("oryn.glass", ["clear", "solid"], "clear", (g) => {
  if (g === "solid") document.documentElement.dataset.glass = "solid";
  else delete document.documentElement.dataset.glass;
});

/** The scene behind the app, its light and the glass over it. Dark theme is always night. */
export function useScenery() {
  const [chosen, setScene] = useScene();
  const { photo, loaded } = usePhoto();
  // A picture that was removed (here or in another tab) leaves the default scene behind.
  const scene = chosen === "photo" && loaded && !photo ? "ridgeline" : chosen;
  const [sky, setSky] = useSky();
  const [glass, setGlass] = useGlass();
  const { dark } = useTheme();
  const now = useNow(60_000);
  const time: TimeOfDay = dark ? "night" : sky === "clock" ? daylight(new Date(now).getHours()) : sky;
  return { scene, setScene, sky, setSky, glass, setGlass, time, photo };
}
