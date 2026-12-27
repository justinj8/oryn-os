import { useState } from "react";

export type DecisionDraft = {
  comment: string;
  answer: string;
  editing: boolean;
  edits: Record<string, string>;
  /** A reply to a customer that was sent, but not confirmed. */
  sending?: { id: string; text: string };
};
const EMPTY: DecisionDraft = { comment: "", answer: "", editing: false, edits: {} };

/** Unsent words, kept while the tab is open, so opening another request (or the run behind this one) doesn't lose them. */
const kept = new Map<string, DecisionDraft>();

export function useDecisionDraft(key: string) {
  const [draft, setDraft] = useState(() => kept.get(key) ?? EMPTY);
  const change = (part: Partial<DecisionDraft>) => {
    const next = { ...draft, ...part };
    kept.set(key, next);
    setDraft(next);
  };
  return { draft, change, forget: () => kept.delete(key) };
}
