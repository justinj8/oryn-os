import { useEffect, useRef } from "react";
import { isPageKey } from "@/lib/keys";

/**
 * App-wide keyboard shortcuts.
 * - ⌘K / Ctrl+K toggles the command menu from anywhere, even while typing.
 * - "/" opens it, "?" shows the shortcut list, and "g" then a letter jumps to a page.
 * Single keys are ignored while the person is typing in a field.
 */
export function useShortcuts({
  onPalette,
  onHelp,
  go,
}: {
  onPalette: () => void;
  onHelp: () => void;
  go: Record<string, () => void>;
}) {
  const pendingG = useRef<number | null>(null);
  const latest = useRef({ onPalette, onHelp, go });
  useEffect(() => {
    latest.current = { onPalette, onHelp, go };
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const { onPalette, onHelp } = latest.current;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        onPalette();
        return;
      }
      if (!isPageKey(e)) return;
      if (e.key.toLowerCase() === "g") {
        pendingG.current = window.setTimeout(() => (pendingG.current = null), 1000);
      } else if (e.key === "/") {
        e.preventDefault();
        onPalette();
      } else if (e.key === "?") {
        e.preventDefault();
        onHelp();
      }
    };
    // The letter after G is taken before the page sees it: G then R opens Runs, and must not reject a request.
    const onChord = (e: KeyboardEvent) => {
      if (pendingG.current === null || !isPageKey(e)) return;
      window.clearTimeout(pendingG.current);
      pendingG.current = null;
      e.preventDefault();
      latest.current.go[e.key.toLowerCase()]?.();
    };
    window.addEventListener("keydown", onChord, { capture: true });
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onChord, { capture: true });
      window.removeEventListener("keydown", onKey);
    };
  }, []);
}
