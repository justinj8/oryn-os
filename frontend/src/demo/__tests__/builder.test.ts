import type { S } from "@/api/client";
import { explain } from "@/demo/explain";
import type { Definition } from "@/demo/flow";
import { draft } from "@/demo/grammar";
import recorded from "./drafts.json";

type Case = { text: string; agents?: string[][]; me?: string | null; draft: Omit<S["DraftOut"], "findings" | "explanation">; explanation: string[] };
const AGENTS = [["sales", "Sales"], ["support", "Support"], ["scheduler", "Scheduler"], ["reporting", "Reporting"], ["ops", "Billing ops"]];

// What the real builder answered (scripts/record-drafts.py). The demo's is a copy of it, so it has to say the same.
test.each(recorded as unknown as Case[])("the demo reads it as the real builder does: $text", ({ text, agents = AGENTS, me = "dana@northwind.test", draft: want, explanation }) => {
  const got = draft(text, agents.map(([key, name]) => ({ key, name })), me);
  expect(got).toEqual({ ...want, findings: [], explanation: [] });
  if (got.definition && !got.errors.length) expect(explain(got.definition as unknown as Definition, Object.fromEntries(agents), "America/New_York")).toEqual(explanation);
});
