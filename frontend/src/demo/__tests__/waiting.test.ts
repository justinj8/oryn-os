/** Requests nobody has answered yet: who hears about them, and how long they stay. */
import type { S } from "@/api/client";
import { fire, freshDemo, get, patch, post, request, signIn, wait } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

const HOUR = 3_600_000;
const again = (id: string) => get<S["ApprovalOut"]>(`/api/approvals/${id}`);
const lead = { name: "Theo Park", email: "theo.park@example.com", phone: "+12025550144", need: "heat pump install", budget_usd: 9000, requested_discount_pct: 15, source: "web" };

test("each person chooses their own emails about requests, and the choice is kept", async () => {
  await signIn("owner");
  expect(await get("/api/me/alerts")).toEqual({ requests: "reaches_me", email: "owner@northwind.test", email_on: true, can_decide: true });
  expect(await patch("/api/me/alerts", { requests: "every" })).toMatchObject({ requests: "every" });
  await signIn("viewer");
  expect(await get("/api/me/alerts")).toMatchObject({ requests: "reaches_me", can_decide: false });
  await signIn("owner");
  expect(await get("/api/me/alerts")).toMatchObject({ requests: "every" });
  await expect(patch("/api/me/alerts", { requests: "sometimes" })).rejects.toMatchObject({ status: 422 });
});

test("a test email never looks sent, because nothing can leave the browser", async () => {
  await signIn("admin");
  expect(await post("/api/me/alerts/test")).toEqual({ sent_to: "admin@northwind.test", problem: expect.stringMatching(/runs in your browser.*nothing was sent/) });
  await expect(post("/api/me/alerts/test")).rejects.toMatchObject({ status: 429, message: "You just sent one. Wait a few seconds, then try again." });
  await wait(10_000);
  expect(await post("/api/me/alerts/test")).toMatchObject({ problem: expect.any(String) });
});

test("the last people asked get a day before an action is turned down", async () => {
  await signIn("operator");
  const id = await fire("lead.created", lead);
  const a = await request(id);
  await wait(2 * HOUR + 60_000);
  const last = await again(a.id);
  expect(last).toMatchObject({ status: "pending", min_role: "owner", escalation_level: 2, escalates_to: null });
  expect(Date.parse(last.expires_at!) - Date.parse(a.requested_at)).toBe((1 + 1 + 24) * HOUR);
  await wait(24 * HOUR);
  expect(await again(a.id)).toMatchObject({ status: "rejected", comment: "no decision after 2 escalations" });
});

test("a question is never answered by a timer", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", { name: "Nina Alvarez", email: "nina.alvarez@example.com", subject: "Refund", body: "Please refund $95 on INV-9999" });
  const a = await request(id);
  expect(a.kind).toBe("question");
  await wait(60 * HOUR);
  expect(await again(a.id)).toMatchObject({ status: "pending", min_role: "owner", expires_at: null });
});

test("practice runs are in no list, count or search", async () => {
  await signIn("operator");
  const all = async () => [(await get<S["RunPage"]>("/api/runs", { limit: 200 })).items.length, (await get<Record<string, number>>("/api/runs/counts")).all];
  const before = await all();
  const sales = (await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === "sales")!;
  const { run_id } = await post<S["PracticeOut"]>(`/api/agents/${sales.id}/practice`, { goal: "Qualify Dana Reyes, who wants a heat pump installed, and propose a quote." });
  expect(await all()).toEqual(before);
  expect((await get<S["RunPage"]>("/api/runs", { q: "Practice" })).items).toEqual([]);
  expect((await get<{ kind: string }[]>("/api/search", { q: "Practice: Sales" })).filter((x) => x.kind === "run")).toEqual([]);
  expect(await get(`/api/runs/${run_id}`)).toMatchObject({ kind: "practice" });
});
