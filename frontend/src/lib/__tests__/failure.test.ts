import { explain } from "@/lib/failure";

const run = { status: "failed", kind: "workflow", error: null, outcome_summary: null, rerunnable: true, approvals: [] };
const span = (over: object) => ({ id: "s", kind: "decision", status: "error", name: "", started_at: "2026-01-01T00:00:00Z", ...over });
type Args = Parameters<typeof explain>;
const of = (r: object, spans: object[] = []) => explain({ ...run, ...r } as unknown as Args[0], spans as Args[1]);

test("names the step that failed and says a technical error in plain words, keeping the original", () => {
  const e = of({ error: "smtp: [Errno 111] Connection refused", outcome_summary: "Failed at step 'tell_customer': smtp: [Errno 111] Connection refused" }, [
    span({ name: "tell_customer failed (attempt 1): Failed at step 'tell_customer': smtp: …" }),
  ]);
  expect(e.step).toBe("Tell customer");
  expect(e.cause).toBe("A service this step needs couldn't be reached.");
  expect(e.detail).toBe("smtp: [Errno 111] Connection refused");
  expect(e.next).toMatch(/Run it again/);
});

test("an agent's own reason is given as it is, whatever words it uses", () => {
  const e = of({ status: "escalated", outcome_summary: "Escalated: The customer wants to connect with a person" }, [
    span({ name: "support failed (attempt 1): Escalated: The customer wants to connect with a person" }),
  ]);
  expect(e.cause).toBe("The customer wants to connect with a person.");
  expect(e.detail).toBeNull();
  expect(e.next).toMatch(/take it from here/);
});

test("the next step fits what happened", () => {
  expect(of({ error: "anthropic: 401 invalid x-api-key" }).next).toMatch(/sign-in details/);
  expect(of({ status: "escalated", outcome_summary: "Escalated: X. No one decided in time, so the run stopped." }).next).toMatch(/ask again/);
  expect(of({ status: "escalated", outcome_summary: "Stopped: the run reached its $2.00 cost limit." }).next).toMatch(/limit/);
  expect(of({ status: "escalated", kind: "conversation", rerunnable: false, outcome_summary: "Asked for a refund" }).next).toMatch(/the customer/);
  // Never point at a button that isn't there.
  expect(of({ error: "timed out", rerunnable: false }).next).not.toMatch(/[Rr]un it again/);
});

test("a chat a person has says who is waiting, and that nothing is left to do once they're done", () => {
  const chat = (...status: string[]) => of({ status: "escalated", kind: "conversation", rerunnable: false, outcome_summary: "They asked for a person", approvals: status.map((s) => ({ kind: "customer", status: s })) });
  expect(chat("pending").next).toMatch(/waiting for a person/);
  expect(chat("approved", "pending").next).toMatch(/waiting for a person/);
  expect(chat("approved").next).toMatch(/Nothing more/);
  expect(chat("cancelled").next).toMatch(/Get back to the customer yourself/);
});
