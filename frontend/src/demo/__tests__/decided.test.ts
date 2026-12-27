import type { S } from "@/api/client";
import { decide, fire, freshDemo, get, request, signIn } from "./helpers";

beforeEach(async () => {
  freshDemo();
  await signIn("operator");
});
afterEach(() => void vi.useRealTimers());

const ticket = (body: string) => fire("ticket.created", { name: "Dana Reyes", email: "dana.reyes@example.test", subject: "My furnace", body });

/** What the activity list and the log say about a decision. */
async function told(a: S["ApprovalOut"]) {
  const items = await get<S["ActivityItem"][]>("/api/activity", { limit: 100 });
  await signIn("owner");
  const log = (await get<S["AuditPage"]>("/api/audit", { about: "approvals" })).items;
  return [items.find((i) => i.id === `approval_decided:${a.id}`)?.title, log.find((e) => e.target_id === a.id)?.what];
}

test("a question is answered or left to the agent, not approved", async () => {
  const ask = async () => request(await ticket("Please refund $300 on INV-9999"));
  await signIn("admin");
  const [first, second] = [await ask(), await ask()];
  await decide(first, { approved: true, answer: "INV-1004" });
  expect(await told(first)).toEqual([`Answered: ${first.description}`, `answered “${first.description}”: “INV-1004”`]);
  await decide(second, { approved: false });
  expect(await told(second)).toEqual([`Not answered: ${second.description}`, `left it to the agent: “${second.description}”`]);
});

test("an amount changed before it was approved is said to be changed, and a no is said with its note", async () => {
  const [first, second] = [await request(await ticket("Please refund $300 on INV-1004")), await request(await ticket("Please refund $200 on INV-1004"))];
  await signIn("admin");
  await decide(first, { approved: true, edited_args: { ...first.action_args, amount_usd: 100 } });
  expect(await told(first)).toEqual([`Approved: ${first.description}`, `approved “${first.description}” with changes`]);
  await decide(second, { approved: false, comment: "Too late" });
  expect(await told(second)).toEqual([`Rejected: ${second.description}`, `turned down “${second.description}”, saying “Too late”`]);
});

test("a chat handed back, a failed step and a spending limit each say what was chosen", async () => {
  await signIn("owner");
  const waiting = (await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).filter((a) => ["customer", "failure", "budget"].includes(a.kind));
  const said: Record<string, unknown> = {};
  for (const a of waiting) {
    await decide(a, a.kind === "customer" ? { choice: "hand_back" } : a.kind === "failure" ? { choice: "skip" } : { approved: true });
    said[a.kind] = (await told(a)).map((x) => x?.replace(a.description, "…"));
  }
  expect(said).toEqual({
    customer: ["Handed back: …", "handed a customer back to the agent"],
    failure: ["Skipped: …", "chose to skip the step after “…”"],
    budget: ["More allowed: …", "allowed more after “…”"],
  });
});
