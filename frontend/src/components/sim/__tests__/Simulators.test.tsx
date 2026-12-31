import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ChatSim } from "@/components/sim/ChatSim";
import { EmailSim } from "@/components/sim/EmailSim";
import { PhoneSim } from "@/components/sim/PhoneSim";
import { clearSimulators } from "@/components/sim/lines";
import { renderWithApp } from "@/test/render";

afterEach(() => act(clearSimulators));

type Answer = { status?: number; body: unknown; xml?: boolean };
function respond(handler: (url: string, init?: RequestInit) => Answer) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const { status = 200, body, xml } = handler(String(input), init);
    return Promise.resolve(new Response(xml ? String(body) : JSON.stringify(body), { status }));
  });
}
const at = (s: number) => new Date(Date.now() + s * 1000).toISOString();
const type = async (label: string, text: string) => {
  await act(() => userEvent.type(screen.getByLabelText(label), text));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Send" })));
};
const HOLD = "I've asked a manager.";

test("a decision made later shows up in the chat", async () => {
  let said: { direction: string; body: string; sent_at: string }[] = [];
  respond((url, init) => {
    if (url.endsWith("/sessions")) return { body: { session_id: "s1" } };
    if (init?.method !== "POST") return { body: said };
    said = [{ direction: "in", body: "Refund $300", sent_at: at(0) }, { direction: "out", body: HOLD, sent_at: at(0) }, { direction: "out", body: "Your refund has been processed.", sent_at: at(9) }];
    return { body: { text: HOLD, status: "pending_approval", approval_id: "a1" } };
  });
  renderWithApp(<ChatSim slug="n" />);
  await type("Message as a website visitor", "Refund $300");
  await screen.findByText("Your refund has been processed.");
  expect(screen.getAllByRole("listitem").map((x) => x.textContent)).toEqual(["Refund $300", HOLD, "Your refund has been processed."]);
  expect(screen.getByText("Waiting for the team to decide")).toBeInTheDocument();
});

test("a conversation is still there after deciding its request on another page", async () => {
  const said = [{ direction: "in", body: "Refund $300", sent_at: at(0) }, { direction: "out", body: HOLD, sent_at: at(0) }];
  respond((url, init) => (init?.method !== "POST" ? { body: said } : { body: url.endsWith("/sessions") ? { session_id: "s1" } : { text: HOLD, status: "pending_approval" } }));
  const { unmount } = renderWithApp(<ChatSim slug="n" />);
  await type("Message as a website visitor", "Refund $300");
  await screen.findByText(HOLD);
  unmount();
  renderWithApp(<ChatSim slug="n" />);
  expect(await screen.findByText("Refund $300")).toBeInTheDocument();
  expect(screen.getByText(HOLD)).toBeInTheDocument();
});

test("each thing said in a phone call is its own turn", async () => {
  const spy = respond((url) => (url.includes("/twilio/") ? { body: "<Response><Say>Go on</Say></Response>", xml: true } : { body: { items: [], total: 0 } }));
  renderWithApp(<PhoneSim slug="n" />);
  await act(() => userEvent.click(screen.getByRole("button", { name: "Phone call" })));
  await type("What the caller says", "yes");
  await type("What the caller says", "yes");
  await waitFor(() => expect(screen.getAllByText("yes")).toHaveLength(2));
  const turns = spy.mock.calls.map(([u]) => String(u)).filter((u) => u.includes("/twilio/voice"));
  expect(turns).toEqual(["/api/webhooks/n/twilio/voice", "/api/webhooks/n/twilio/voice?turn=1", "/api/webhooks/n/twilio/voice?turn=2"]);
});

test("a text that can't be delivered says why", async () => {
  respond((url) => (url.includes("/twilio/") ? { status: 503, body: { detail: "The workflow engine isn't running" } } : { body: { items: [], total: 0 } }));
  renderWithApp(<PhoneSim slug="n" />);
  await type("Text message", "Hello");
  expect(await screen.findByText("The workflow engine isn't running")).toBeInTheDocument();
});

test("an email that can't be sent says why", async () => {
  respond(() => ({ status: 403, body: { detail: "credentials do not belong to this tenant" } }));
  renderWithApp(<EmailSim slug="n" />);
  await act(() => userEvent.click(screen.getByRole("button", { name: "Send email to the business" })));
  expect(await screen.findByRole("alert")).toHaveTextContent("Credentials do not belong to this tenant.");
});

test("an email's reply names who it went to, and a later answer follows it", async () => {
  respond((url) => {
    if (url.includes("/email/inbound")) return { body: { text: HOLD, status: "pending_approval", approval_id: "a1" } };
    const mail = (body: string, sent_at: string) => ({ id: body, channel: "email", direction: "out", to_addr: "ann.lee@example.com", body, sent_at });
    return { body: { items: [mail("Your refund has been processed.", at(9)), mail(HOLD, at(0)), mail("Last week's reminder", at(-90000))], total: 3 } };
  });
  renderWithApp(<EmailSim slug="n" />);
  await act(() => userEvent.click(screen.getByRole("button", { name: "Send email to the business" })));
  expect(await screen.findByText("Your refund has been processed.")).toBeInTheDocument();
  expect(screen.queryByText("Last week's reminder")).not.toBeInTheDocument();
  await act(() => userEvent.type(screen.getByLabelText("From"), "x"));
  expect(screen.getByText("Reply sent to ann.lee@example.com")).toBeInTheDocument();
});
