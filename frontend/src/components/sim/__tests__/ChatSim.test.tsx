import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ChatSim } from "@/components/sim/ChatSim";
import { renderWithApp } from "@/test/render";

type Line = { direction: string; body: string; sent_at: string; from_person: boolean };
const line = (direction: string, body: string, from_person = false): Line => ({ direction, body, from_person, sent_at: "2026-01-05T09:00:00Z" });

/** A business whose agent hands over on the first message and is quiet after that. */
function business() {
  const said: Line[] = [];
  let down = false;
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = String(input);
    let body: unknown = said;
    if (url.endsWith("/sessions")) body = { session_id: "s1" };
    else if (init?.method === "POST") {
      if (down) return Promise.resolve(new Response(JSON.stringify({ detail: "The chat is not available right now." }), { status: 503 }));
      const first = said.length === 0;
      said.push(line("in", JSON.parse(String(init.body)).text));
      if (first) said.push(line("out", "A person will be with you."));
      body = first ? { text: "A person will be with you.", status: "escalated" } : { text: "", status: "with_person" };
    }
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  });
  return { said, breakDown: () => (down = true) };
}
const write = async (text: string) => {
  await act(() => userEvent.type(screen.getByLabelText("Message as a website visitor"), `${text}{Enter}`));
};
const shown = () => within(screen.getAllByRole("list")[0]).getAllByRole("listitem").map((li) => li.textContent);

beforeEach(() => localStorage.clear());

test("no empty bubble while a person has the chat, and their reply is there when the page is opened again", async () => {
  const b = business();
  const page = renderWithApp(<ChatSim slug="acme" />);
  await write("I want a person");
  await waitFor(() => expect(shown()).toEqual(["I want a person", "A person will be with you."]));
  expect(screen.getByText("A person will reply here")).toBeInTheDocument();
  await write("Hello?");
  await waitFor(() => expect(shown()).toEqual(["I want a person", "A person will be with you.", "Hello?"]));
  page.unmount();
  b.said.push(line("out", "Hi, Priya here.", true));
  renderWithApp(<ChatSim slug="acme" />);
  expect(await screen.findByText("Hi, Priya here.")).toBeInTheDocument();
  expect(screen.getByText("From a person")).toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("button", { name: "Start a new chat" })));
  expect(screen.queryByText("Hi, Priya here.")).not.toBeInTheDocument();
});

test("it stops saying a person will reply once the agent has answered instead", async () => {
  const b = business();
  renderWithApp(<ChatSim slug="acme" />);
  await write("I want a person");
  expect(await screen.findByText("A person will reply here")).toBeInTheDocument();
  b.said.push(line("out", "I'm back with you. Which day suits you?"));
  await waitFor(() => expect(shown()).toHaveLength(3), { timeout: 6000 });
  expect(screen.queryByText("A person will reply here")).not.toBeInTheDocument();
}, 10_000);

test("a message that didn't arrive says so", async () => {
  business().breakDown();
  renderWithApp(<ChatSim slug="acme" />);
  await write("Hello");
  expect(await screen.findByText("The chat is not available right now.")).toHaveTextContent("Not sent");
  expect(shown()[0]).toBe("Hello");
});
