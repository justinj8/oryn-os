import type { S } from "@/api/client";
import { del, finished, fire, freshDemo, get, patch, post, signIn } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

const agent = async (key: string) => (await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === key)!;
const lessons = (id: string) => get<S["LessonOut"][]>(`/api/agents/${id}/lessons`);
type Knew = { instructions: string; lessons: string[]; memories: string[] | null; agent_version: number; unsaved_changes: boolean; model: string };
const knew = async (run: string, name: string) => (await get<S["SpanOut"][]>(`/api/runs/${run}/spans`)).filter((s) => s.kind === "agent" && s.name.startsWith(name)).map((s) => s.input!.knew as Knew);

test("what someone teaches an agent is in its instructions from its next run on", async () => {
  await signIn("operator");
  const sales = await agent("sales");
  const taught = await post<S["LessonOut"]>(`/api/agents/${sales.id}/lessons`, { content: "  Always ask \n about the roof. " });
  expect(taught).toMatchObject({ content: "Always ask about the roof.", created_by_name: "Priya Operator", can_change: true });
  expect((await post<S["LessonOut"]>(`/api/agents/${sales.id}/lessons`, { content: "Always ask about the roof." })).id).toBe(taught.id);
  const id = await fire("lead.created", { name: "Robin Vega", email: "robin.vega@example.com", need: "heat pump install", budget_usd: 6100 });
  await finished(id);
  const [start] = await knew(id, "Sales");
  expect(start).toMatchObject({ instructions: sales.system_prompt, memories: [], agent_version: 1, unsaved_changes: false, model: sales.model });
  expect(start.lessons[0]).toBe("Always ask about the roof.");
  // The next agent already knows what this one noted about the customer.
  expect((await knew(id, "Scheduler"))[0].memories).toEqual([expect.stringContaining("Interested in heat pump install")]);
});

test("only an admin or whoever taught it can change a lesson", async () => {
  await signIn("operator");
  const sales = await agent("sales");
  const [seeded] = await lessons(sales.id);
  expect(seeded).toMatchObject({ created_by_name: "Olivia Owner", can_change: false });
  await expect(patch(`/api/agents/${sales.id}/lessons/${seeded.id}`, { content: "No." })).rejects.toThrow("only an admin or the person who taught it");
  await signIn("admin");
  expect(await patch(`/api/agents/${sales.id}/lessons/${seeded.id}`, { content: "Reworded." })).toMatchObject({ content: "Reworded.", created_by_name: "Olivia Owner" });
  await del(`/api/agents/${sales.id}/lessons/${seeded.id}`);
  expect(await lessons(sales.id)).toEqual([]);
  expect((await get<S["AuditPage"]>("/api/audit", { limit: 2, about: "agents" })).items.map((e) => e.what)).toEqual(["removed something Sales was taught: “Reworded.”", "reworded something Sales was taught: “Reworded.”"]);
  await signIn("viewer");
  await expect(post(`/api/agents/${sales.id}/lessons`, { content: "Hi" })).rejects.toThrow("needs the operator role");
});

test("an agent keeps at most 30 lessons, and a copy of it starts with them", async () => {
  await signIn("admin");
  const ops = await agent("ops");
  for (let i = (await lessons(ops.id)).length; i < 30; i++) await post(`/api/agents/${ops.id}/lessons`, { content: `Lesson ${i}` });
  await expect(post(`/api/agents/${ops.id}/lessons`, { content: "One more" })).rejects.toThrow("already has 30 lessons");
  const copy = await post<S["AgentOut"]>("/api/agents", { ...ops, name: "Billing two", key: "billing_two", copied_from: ops.id });
  expect((await lessons(copy.id)).map((l) => l.content)).toEqual((await lessons(ops.id)).map((l) => l.content));
  await del(`/api/agents/${copy.id}`);
});

test("the recorded runs say what each agent knew at the time", async () => {
  await signIn("viewer");
  const { items } = await get<S["RunPage"]>("/api/runs", { limit: 200 });
  const old = items[items.length - 1];
  const spans = (await get<S["SpanOut"][]>(`/api/runs/${old.id}/spans`)).filter((s) => s.kind === "agent");
  expect(spans.length).toBeGreaterThan(0);
  for (const s of spans) expect(s.input!.knew).toMatchObject({ agent_version: 1, instructions: expect.any(String), model: expect.any(String) });
});
