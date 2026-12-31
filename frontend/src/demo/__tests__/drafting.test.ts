/** The demo's copy of the agent drafter, held to what the real one answers (frontend/scripts/record-drafts.py). */
import { expect, test } from "vitest";
import { draftAgent } from "@/demo/drafting";
import recorded from "./agent-drafts.json";

test.each(recorded.map((r) => [r.text, r.result] as const))("the demo drafts an agent as the real system does: %s", (text, result) => {
  expect(draftAgent(text, [])).toEqual(result);
});
