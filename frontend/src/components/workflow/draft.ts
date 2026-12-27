/**
 * Work that isn't saved yet, kept in this browser so a reload or a wrong click doesn't lose it.
 * One draft per person, workspace and workflow ("new" for one that doesn't exist yet).
 */
import { useCallback, useRef, useState } from "react";
import type { S } from "@/api/client";
import { load, save } from "@/auth/storage";
import type { Definition } from "./WorkflowGraph";

export type Draft = {
  text: string;
  /** What the builder made of the text. */
  result: S["DraftOut"] | null;
  /** The words it was made from, which may have changed since. */
  built: string | null;
  /** The definition after changes made by hand, on top of the result or the saved version. */
  edited: Definition | null;
  /** Left-out requests the person says they added themselves. */
  handled: string[];
  /** The saved version this started from. */
  base: number | null;
  at: string;
};

const EMPTY: Draft = { text: "", result: null, built: null, edited: null, handled: [], base: null, at: "" };
export const hasWork = (d: Draft) => !!(d.text.trim() || d.result || d.edited);

function read(key: string): Draft {
  try {
    const d = { ...EMPTY, ...(JSON.parse(load(key) ?? "{}") as Partial<Draft>) };
    // Anything that isn't shaped like a draft (an older build, a hand edit) is ignored, not shown broken.
    const steps = (x: unknown) => !x || Array.isArray((x as Definition).steps);
    return typeof d.text === "string" && steps(d.edited) && steps(d.result?.definition) ? d : EMPTY;
  } catch {
    return EMPTY;
  }
}

const keep = (key: string, d: Draft) => save(key, hasWork(d) ? JSON.stringify(d) : null);
/** The description that belongs to a draft: what its steps were made from, not what is being typed next. */
export const wordsOf = (d: Draft) => (d.result && d.built) ?? d.text;

export function useDraft(key: string) {
  const [draft, setDraft] = useState<Draft>(() => read(key));
  const [restored, setRestored] = useState(() => hasWork(read(key)));
  const latest = useRef(draft);
  const become = useCallback((next: Draft) => {
    latest.current = next;
    setDraft(next);
  }, []);
  const update = useCallback(
    (patch: Partial<Draft>, base?: number | null) => {
      const next = { ...latest.current, ...patch, at: new Date().toISOString() };
      if (!hasWork(latest.current)) next.base = base ?? null;
      keep(key, next);
      become(next);
    },
    [key, become],
  );
  const discard = useCallback(() => {
    save(key, null);
    become(EMPTY);
    setRestored(false);
  }, [key, become]);
  /** Lets go of what was saved. What was typed since is kept on top of the version it made, under that workflow's key. */
  const settle = useCallback(
    (sent: Draft, version: number | null, savedKey: string) => {
      const now = latest.current;
      const next: Draft = {
        ...(now.result === sent.result ? EMPTY : now),
        text: now.text === wordsOf(sent) ? "" : now.text,
        edited: now.edited === sent.edited ? null : now.edited,
        base: version,
        at: now.at,
      };
      save(key, null);
      keep(savedKey, next);
      become(hasWork(next) ? next : EMPTY);
      if (!hasWork(next)) setRestored(false);
      return hasWork(next);
    },
    [key, become],
  );
  return { draft, update, discard, settle, restored };
}
