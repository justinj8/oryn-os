import { fireEvent, screen, waitFor } from "@testing-library/react";
import { Alerts } from "@/pages/settings/Alerts";
import { renderWithApp } from "@/test/render";

const MINE = { requests: "reaches_me", email: "maria@acme.test", email_on: true, can_decide: true };

function open(mine: Partial<typeof MINE> = {}, answers: Record<string, () => Response> = {}) {
  const calls: { method: string; body: unknown }[] = [];
  let now = { ...MINE, ...mine };
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const method = init?.method ?? "GET";
    const key = `${method} ${String(input)}`;
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (method !== "GET") calls.push({ method, body });
    if (answers[key]) return Promise.resolve(answers[key]());
    if (method === "PATCH") now = { ...now, ...body };
    return Promise.resolve(new Response(JSON.stringify(now)));
  });
  renderWithApp(<Alerts />, "/settings");
  return calls;
}

test("a person sees what they get and changes it with one click", async () => {
  const calls = open();
  expect(await screen.findByRole("radio", { name: /When it reaches me/ })).toBeChecked();
  expect(screen.getByText(/maria@acme.test/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: /Every request I can decide/ }));
  expect(screen.getByRole("radio", { name: /Every request I can decide/ })).toBeChecked(); // before the answer is in
  await waitFor(() => expect(calls).toEqual([{ method: "PATCH", body: { requests: "every" } }]));
  await waitFor(() => expect(screen.getByRole("radio", { name: /Every request I can decide/ })).toBeChecked());
});

test("a choice that couldn't be saved goes back and says so", async () => {
  open({}, { "PATCH /api/me/alerts": () => new Response(JSON.stringify({ detail: "Couldn't save that." }), { status: 500 }) });
  fireEvent.click(await screen.findByRole("radio", { name: /Never/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't save that.");
  expect(screen.getByRole("radio", { name: /When it reaches me/ })).toBeChecked();
});

test("a test email says where it went, or plainly why it didn't", async () => {
  let problem: string | null = "The mail server didn't accept the username and password.";
  open({}, { "POST /api/me/alerts/test": () => new Response(JSON.stringify({ sent_to: "maria@acme.test", problem })) });
  const send = await screen.findByRole("button", { name: "Send me a test email" });
  fireEvent.click(send);
  expect(await screen.findByRole("alert")).toHaveTextContent("The mail server didn't accept the username and password.");
  problem = null;
  fireEvent.click(send);
  expect(await screen.findByText(/^Sent to maria@acme.test/)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("without a mail server it says so and what to do, and offers no test", async () => {
  open({ email_on: false });
  expect(await screen.findByText(/Email isn't set up/)).toHaveTextContent("SMTP_URL");
  expect(screen.queryByRole("button", { name: "Send me a test email" })).toBeNull();
  expect(screen.getByRole("radio", { name: /When it reaches me/ })).toBeEnabled();
});

test("a viewer has nothing to choose", async () => {
  open({ can_decide: false });
  expect(await screen.findByText(/Viewers can't decide requests/)).toBeInTheDocument();
  expect(screen.queryByRole("radio")).toBeNull();
});
