import { deleteStep, insertAfter, insertFirst, nextOf, renameStep, updateStep, uniqueId } from "@/components/workflow/edit";
import type { Definition } from "@/components/workflow/WorkflowGraph";

const LEAD: Definition = {
  name: "New lead",
  trigger: { event: "lead.created" },
  steps: [
    { id: "sales", type: "agent", role: "sales", goal: "Qualify", on_failure: { then: "goto", goto: "notify" } },
    { id: "check", type: "condition", if: "blackboard.qualified == true", then: "scheduler", else: "notify" },
    { id: "scheduler", type: "agent", role: "scheduler", goal: "Book", next: "end" },
    { id: "notify", type: "notify", channel: "email", template: "nurture" },
  ],
};
const ids = (d: Definition) => d.steps.map((s) => s.id);

test("renaming a step renames every link to it", () => {
  const d = renameStep(LEAD, "notify", "nurture");
  expect(ids(d)).toEqual(["sales", "check", "scheduler", "nurture"]);
  expect(d.steps[0].on_failure?.goto).toBe("nurture");
  expect(d.steps[1].else).toBe("nurture");
  expect(() => renameStep(LEAD, "notify", "sales")).toThrow(/already a step called sales/);
  expect(() => renameStep(LEAD, "notify", "Not OK")).toThrow(/lowercase/);
  expect(LEAD.steps[3].id).toBe("notify"); // the original is never changed
});

test("deleting a step sends its links to what came after it", () => {
  const d = deleteStep(LEAD, "scheduler");
  expect(ids(d)).toEqual(["sales", "check", "notify"]);
  expect(d.steps[1].then).toBe("end"); // scheduler went to end

  // A step that flowed into the deleted one by order now says where to go.
  const chain: Definition = { ...LEAD, steps: [{ id: "a", type: "wait", seconds: 60 }, { id: "b", type: "wait", seconds: 60, next: "d" }, { id: "c", type: "wait", seconds: 60 }, { id: "d", type: "wait", seconds: 60 }] };
  const without = deleteStep(chain, "b");
  expect(without.steps[0].next).toBe("d");
  expect(nextOf(without, "a")).toBe("d");
  // …but not when the following step is where it would go anyway.
  expect(deleteStep(chain, "c").steps.find((s) => s.id === "b")?.next).toBe("d");
  expect(() => deleteStep({ ...LEAD, steps: [LEAD.steps[0]] }, "sales")).toThrow(/at least one step/);
});

test("deleting a condition keeps its yes path", () => {
  const d = deleteStep(LEAD, "check");
  expect(nextOf(d, "sales")).toBe("scheduler"); // by order: no link needed
});

test("an inserted step sits in the flow", () => {
  const { definition: d, id } = insertAfter(LEAD, "scheduler", "approval", ["sales"]);
  expect(id).toBe("approval");
  expect(ids(d)).toEqual(["sales", "check", "scheduler", "approval", "notify"]);
  expect(d.steps[2].next).toBe("approval"); // scheduler used to go to end…
  expect(d.steps[3].next).toBe("end"); // …so the new step does now

  const { definition: d2 } = insertAfter(LEAD, "sales", "wait", ["sales"]);
  expect(ids(d2)).toEqual(["sales", "wait", "check", "scheduler", "notify"]);
  expect(nextOf(d2, "sales")).toBe("wait");
  expect(nextOf(d2, "wait")).toBe("check");
  expect(() => insertAfter(LEAD, "check", "wait", [])).toThrow(/yes or no path/);

  const { definition: d3, id: first } = insertFirst(LEAD, "condition", ["sales"]);
  expect(d3.steps[0]).toMatchObject({ id: first, type: "condition", then: "sales", else: "end" });
});

test("new steps get ids nobody has, and updates touch one step", () => {
  expect(uniqueId(LEAD, "sales")).toBe("sales_2");
  expect(uniqueId(LEAD, "Follow up!")).toBe("follow_up");
  const d = updateStep(LEAD, "sales", { goal: "Qualify and quote" });
  expect(d.steps[0].goal).toBe("Qualify and quote");
  expect(LEAD.steps[0].goal).toBe("Qualify");
});
