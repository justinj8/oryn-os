/**
 * Work that isn't saved yet, kept in this browser so a reload or a wrong click doesn't lose it.
 * One draft per person, workspace and workflow ("new" for one that doesn't exist yet).
 */
import { useCallback, useState } from "react";
import type { S } from "@/api/client";
import { load, save } from "@/auth/storage";
import type { Definition } from "./WorkflowGraph";

export type Draft = {
  text: string;
  /** The text the draft was built from: `text` can have changed since. */
  built: string | null;
  /** What the builder made of the text. */
  result: S["DraftOut"] | null;
  /** The definition after changes made by hand, on top of the result or the saved version. */
  edited: Definition | null;
  /** Left-out requests the person says they added themselves. */
  handled: string[];
  /** The saved version this started from. */
  base: number | null;
  at: string;
};

const EMPTY: Draft = { text: "", built: null, result: null, edited: null, handled: [], base: null, at: "" };
export const hasWork = (d: Draft) => !!(d.text.trim() || d.result || d.edited);

function read(key: string): Draft {
  try {
    const d = { ...EMPTY, ...(JSON.parse(load(key) ?? "{}") as Partial<Draft>) };
    // Anything that isn't shaped like a draft (an older build, a hand edit) is ignored, not shown broken.
    const steps = (x: unknown) => !x || Array.isArray((x as Definition).steps);
    if (d.built === null && d.result?.definition) d.built = d.text; // kept before `built` was
    return typeof d.text === "string" && steps(d.edited) && steps(d.result?.definition) ? d : EMPTY;
  } catch {
    return EMPTY;
  }
}

export function useDraft(key: string) {
  const [draft, setDraft] = useState<Draft>(() => read(key));
  const [restored, setRestored] = useState(() => hasWork(read(key)));
  const update = useCallback(
    (patch: Partial<Draft>, base?: number | null) =>
      setDraft((d) => {
        const next = { ...d, ...patch, at: new Date().toISOString() };
        if (!hasWork(d)) next.base = base ?? null;
        save(key, hasWork(next) ? JSON.stringify(next) : null);
        return next;
      }),
    [key],
  );
  const discard = useCallback(() => {
    save(key, null);
    setDraft(EMPTY);
    setRestored(false);
  }, [key]);
  return { draft, update, discard, restored };
}
