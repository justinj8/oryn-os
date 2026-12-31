import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import Approvals from "@/pages/Approvals";
import { renderWithApp } from "@/test/render";

const at = (minute: number) => new Date(2026, 0, 5, 9, minute).toISOString();
const base = {
  run_id: "r1", run_title: "Chat with Dana Reyes", step_id: "conversation", kind: "customer", action_tool: null, action_args: {},
  description: "A customer is waiting for a reply", risk_reasons: ["They asked for a person"], min_role: "operator", status: "pending",
  requested_at: at(5), expires_at: null, decided_by: null, decided_at: null, comment: null, escalation_level: 0, options: ["hand_back", "done"],
  editable_fields: [], response: null, can_decide: true, blocked_reason: null, customer: { name: "Dana Reyes", company: null, email: null, phone: null },
  customer_message: "Is anyone there?", about: null, agent_id: "g1", agent_name: "Support", agent_note: null, decided_by_name: null, escalates_to: null,
};
const say = (id: string, said_by: string, text: string, minute: number, name: string | null = null) => ({ id, said_by, name, text, sent_at: at(minute) });
const talk = {
  conversation_id: "c1", channel: "chat", address: null, can_reply: true, owes_reply: true, more: false,
  agent_did: [{ what: "Searched your documents for “opening hours”", ok: true, at: at(1) }, { what: "Booked an appointment", ok: false, at: at(2) }],
  messages: [say("m1", "customer", "I want <b>a person</b>", 4), say("m2", "agent", "Let me connect you.", 5), say("m3", "customer", "Is anyone there?", 6)],
};

type Reply = [number, unknown?];
let posts: { url: string; body: Record<string, unknown> }[];
function server(o: { request?: object; chat?: (url: string) => object; agents?: object[]; post?: (url: string, body: Record<string, unknown>) => Reply } = {}) {
  const a = { ...base, id: "a1", ...o.request };
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = String(input);
    const answer = (): Reply => {
      if (init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        posts.push({ url, body });
        return o.post?.(url, body) ?? [200, { ...a, status: "approved", response: { choice: body.choice } }];
      }
      if (url.includes("/conversation")) return [200, o.chat?.(url) ?? talk];
      if (url.startsWith("/api/agents")) return [200, o.agents ?? []];
      return [200, url.includes("/api/approvals/") ? a : a.status === "pending" ? [a] : []];
    };
    const [status, body] = answer();
    return Promise.resolve(new Response(status === 204 ? null : JSON.stringify(body), { status }));
  });
}

beforeEach(() => {
  posts = [];
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: `u${Math.random()}`, email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role: "operator" }] }));
  setAuth({ token: "tok", tenantId: "t1" });
});
const open = async () => {
  const view = renderWithApp(
    <Routes>
      <Route path="/approvals/:approvalId?" element={<Approvals />} />
    </Routes>,
    "/approvals/a1",
  );
  return { ...view, p: within(await screen.findByRole("region", { name: "Decision" })) };
};
const click = (el: HTMLElement) => act(() => userEvent.click(el));

test("shows who said what, why a person is needed and what the agent had tried", async () => {
  server();
  const { p } = await open();
  const log = within(await p.findByRole("log", { name: "Conversation" }));
  expect(log.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
    expect.stringMatching(/^Dana Reyes · .*I want <b>a person<\/b>$/), // a customer's text is text, never markup
    expect.stringMatching(/^Support \(agent\) · .*Let me connect you\.$/),
    expect.stringMatching(/^Dana Reyes · .*Is anyone there\?$/),
  ]);
  expect(p.getByText("They asked for a person")).toBeInTheDocument();
  expect(p.getByText("Searched your documents for “opening hours”")).toBeInTheDocument();
  expect(p.getByText("Booked an appointment")).toHaveTextContent("(didn't work)");
  expect(p.queryByRole("button", { name: /Approve|Reject/ })).not.toBeInTheDocument();
  await act(async () => void fireEvent.keyDown(document.body, { key: "a" }));
  await act(async () => void fireEvent.keyDown(document.body, { key: "r" }));
  expect(posts).toEqual([]); // no single key ends a customer's chat
});

test("the same reply keeps its id when it has to be sent again, and other words get another", async () => {
  let up = false;
  server({ post: () => (up ? [204] : [503, { detail: "We couldn't confirm that your reply was sent. Try again: it won't be sent twice." }]) });
  const { p } = await open();
  const box = await p.findByLabelText("Your reply");
  await act(() => userEvent.type(box, "On my way"));
  await click(p.getByRole("button", { name: "Send reply" }));
  expect(await screen.findByText(/it won't be sent twice/)).toBeInTheDocument();
  expect(box).toHaveValue("On my way");
  await click(p.getByRole("button", { name: "Send reply" }));
  await act(() => userEvent.type(box, " now"));
  up = true;
  await click(p.getByRole("button", { name: "Send reply" }));
  await waitFor(() => expect(box).toHaveValue(""));
  expect(posts.map((x) => x.url)).toEqual(Array(3).fill("/api/approvals/a1/reply"));
  expect(posts.map((x) => x.body.text)).toEqual(["On my way", "On my way", "On my way now"]);
  const ids = posts.map((x) => x.body.message_id);
  expect(ids[0]).toBe(ids[1]);
  expect(ids[2]).not.toBe(ids[0]);
});

test("hands the chat back with a note, but not while a reply is still unsent", async () => {
  server();
  const { p } = await open();
  const back = await p.findByRole("button", { name: "Hand back to Support" });
  const box = await p.findByLabelText("Your reply");
  await act(() => userEvent.type(box, "Half a repl"));
  expect(back).toBeDisabled();
  expect(p.getByText(/You haven't sent your reply yet/)).toBeInTheDocument();
  await act(() => userEvent.clear(box));
  await act(() => userEvent.type(p.getByLabelText(/^Note for Support/), "They only need the address"));
  await click(back);
  expect(posts).toEqual([{ url: "/api/approvals/a1/decision", body: { approved: true, choice: "hand_back", comment: "They only need the address" } }]);
  expect(await screen.findByText("Handed back to Support.")).toBeInTheDocument();
});

test("a paused agent can't take the chat back, and the page says why", async () => {
  server({ agents: [{ id: "g1", name: "Support", paused_at: at(1) }] });
  const { p } = await open();
  expect(await p.findByText(/Support is paused, so it can't take this chat back/)).toBeInTheDocument();
  expect(p.getByRole("button", { name: "Hand back to Support" })).toBeDisabled();
  await click(p.getByRole("button", { name: "Close as done" }));
  expect(posts[0].body).toMatchObject({ approved: true, choice: "done" });
});

test("a call gives the number to call instead of a box to type in", async () => {
  server({ request: { options: ["done"], description: "Call +15550142 back" }, chat: () => ({ ...talk, channel: "voice", address: "+15550142", can_reply: false }) });
  const { p } = await open();
  expect(await p.findByRole("link", { name: "+15550142" })).toHaveAttribute("href", "tel:+15550142");
  expect(p.queryByLabelText("Your reply")).not.toBeInTheDocument();
  expect(p.queryByRole("button", { name: /Hand back/ })).not.toBeInTheDocument();
  await click(p.getByRole("button", { name: "Mark as done" }));
  expect(posts[0].body).toMatchObject({ choice: "done" });
});

test("earlier messages load above, and new ones arrive by themselves", async () => {
  let newest = talk.messages;
  server({
    chat: (url) => (url.includes("before=m1") ? { ...talk, messages: [say("m0", "customer", "Hello", 1)] } : { ...talk, messages: newest, more: true }),
  });
  const { p, client } = await open();
  await click(await p.findByRole("button", { name: "Show earlier messages" }));
  await waitFor(() => expect(p.getAllByRole("listitem").some((li) => li.textContent?.endsWith("Hello"))).toBe(true));
  newest = [...talk.messages, say("m4", "person", "Priya here.", 7, "Priya Shah")];
  await act(() => client.invalidateQueries({ queryKey: ["chat"] }));
  const log = within(p.getByRole("log"));
  await waitFor(() => expect(log.getAllByRole("listitem").map((li) => li.textContent?.replace(/.*[AP]M/, ""))).toEqual(["Hello", "I want <b>a person</b>", "Let me connect you.", "Is anyone there?", "Priya here."]));
  expect(log.getByText(/Priya Shah/)).toBeInTheDocument();
});

test("a settled request says who had it, and keeps the conversation", async () => {
  server({ request: { status: "approved", can_decide: false, response: { choice: "hand_back" }, decided_by: "u2", decided_by_name: "Priya Shah", decided_at: at(9), comment: "VIP" }, chat: () => ({ ...talk, can_reply: false, owes_reply: false }) });
  const { p } = await open();
  expect(await p.findByText(/^Handed back to Support by Priya Shah/)).toBeInTheDocument();
  expect(await p.findByRole("log")).toBeInTheDocument();
  expect(p.queryByLabelText("Your reply")).not.toBeInTheDocument();
  expect(p.queryByRole("button", { name: /Hand back|Close as done/ })).not.toBeInTheDocument();
});

test("the arrow keys scroll the conversation while the focus is in it, and J still moves on", async () => {
  const later = { ...base, id: "a2", customer: { ...base.customer, name: "Sam Ortiz" } };
  server();
  const answers = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation((input, init) =>
    String(input).includes("status=pending") ? Promise.resolve(new Response(JSON.stringify([{ ...base, id: "a1" }, later]))) : answers(input, init),
  );
  const { p } = await open();
  const log = await p.findByRole("log", { name: "Conversation" });
  const down = new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true });
  await act(async () => void log.dispatchEvent(down));
  expect(down.defaultPrevented).toBe(false);
  expect(screen.getByRole("button", { name: /Sam Ortiz|A customer/, current: true })).toHaveAttribute("data-request", "a1");
  await act(async () => void fireEvent.keyDown(log, { key: "j" }));
  expect(screen.getByRole("button", { name: /A customer/, current: true })).toHaveAttribute("data-request", "a2");
});
