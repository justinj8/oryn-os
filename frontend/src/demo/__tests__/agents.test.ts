import { demoRequest } from "@/demo/server";
import type { S } from "@/api/client";

const get = <T>(path: string) => demoRequest("GET", path) as Promise<T>;

beforeEach(() => {
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "owner@northwind.test", name: "Olivia" }, memberships: [{ role: "owner" }] }));
});

test("the demo's agents have keys, a first version and a scorecard from the recording", async () => {
  const agents = await get<S["AgentOut"][]>("/api/agents");
  const sales = agents.find((a) => a.role === "sales")!;
  expect(sales.key).toBe("sales");
  expect(sales.description).toMatch(/leads/);
  const versions = await get<S["AgentVersionOut"][]>(`/api/agents/${sales.id}/versions`);
  expect(versions.map((v) => v.changes)).toEqual([["Created"]]);
  const stats = await get<S["AgentStats"]>(`/api/agents/${sales.id}/stats`);
  expect(stats.runs).toBeGreaterThan(0);
  const used = await get<S["AgentUsage"][]>(`/api/agents/${sales.id}/usage`);
  expect(used.some((u) => u.kind === "workflow")).toBe(true);
  await expect(demoRequest("DELETE", `/api/agents/${sales.id}`)).rejects.toThrow(/still used by/);
});

test("in the demo an agent can be drafted, created, edited and restored", async () => {
  const draft = (await demoRequest("POST", "/api/agents/draft", {}, { text: "An agent called Dunning that chases overdue invoices by email. Never text after 8pm. Spend at most $1 per run." })) as S["AgentDraftResult"];
  expect(draft.draft).toMatchObject({ name: "Dunning", key: "dunning", role: "ops", template: "collections", max_cost_usd_per_run: "1" });
  expect(draft.draft.system_prompt).toContain("- Never text after 8pm.");
  const made = (await demoRequest("POST", "/api/agents", {}, { ...draft.draft, note: "Drafted from a description" })) as S["AgentOut"];
  await expect(demoRequest("POST", "/api/agents", {}, { ...draft.draft })).rejects.toThrow(/already an agent called 'dunning'/);
  await demoRequest("PATCH", `/api/agents/${made.id}`, {}, { autonomy: "suggest" });
  let versions = await get<S["AgentVersionOut"][]>(`/api/agents/${made.id}/versions`);
  expect(versions[0].changes).toEqual(["Asks before acting → Suggests only"]);
  await demoRequest("POST", `/api/agents/${made.id}/versions/1/restore`);
  versions = await get<S["AgentVersionOut"][]>(`/api/agents/${made.id}/versions`);
  expect(versions[0]).toMatchObject({ version: 3, note: "Restored version 1" });
  const { run_id } = (await demoRequest("POST", `/api/agents/${made.id}/practice`, {}, { goal: "Chase overdue invoices" })) as S["PracticeOut"];
  expect(await get<S["RunDetail"]>(`/api/runs/${run_id}`)).toMatchObject({ kind: "practice", title: "Practice: Dunning" });
  await demoRequest("DELETE", `/api/agents/${made.id}`);
  expect((await get<S["AgentOut"][]>("/api/agents")).some((a) => a.id === made.id)).toBe(false);
});
