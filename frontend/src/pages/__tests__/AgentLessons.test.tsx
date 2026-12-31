import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setAuth } from "@/api/client";
import { LessonsPanel } from "@/components/agents/lessons";
import { TeachLesson } from "@/components/agents/TeachLesson";
import { renderWithApp } from "@/test/render";

function signInAs(role: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));
  setAuth({ token: "tok", tenantId: "t1" });
}

const AGENT = { id: "a1", name: "Sales", key: "sales" } as never;
const lesson = (over: object) => ({ id: "l1", content: "Never offer a visit on a Sunday.", created_by_name: "Olivia", created_at: new Date().toISOString(), source_run_id: "r7", can_change: true, ...over });

/** A tiny backend that keeps the lessons it's sent. */
function backend(lessons: ReturnType<typeof lesson>[], refuse?: string) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const path = new URL(String(input), "http://t").pathname;
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    const json = (data: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } }));
    if (method !== "GET") calls.push({ method, path, body });
    if (method !== "GET" && refuse) return json({ detail: refuse }, 409);
    if (method === "POST") lessons.unshift(lesson({ id: `l${lessons.length + 1}`, created_by_name: "N", ...body }));
    if (method === "PATCH") Object.assign(lessons.find((l) => path.endsWith(l.id))!, body);
    if (method === "DELETE") {
      lessons.splice(lessons.findIndex((l) => path.endsWith(l.id)), 1);
      return Promise.resolve(new Response(null, { status: 204 }));
    }
    return json(method === "GET" ? [...lessons] : lessons[0], method === "POST" ? 201 : 200);
  });
  return calls;
}

test("the page lists what it was taught, by whom, and the run it came from", async () => {
  signInAs("viewer");
  backend([lesson({ can_change: false }), lesson({ id: "l2", content: "Sign off as the front desk.", created_by_name: null, source_run_id: null, can_change: false })]);
  renderWithApp(<LessonsPanel agent={AGENT} />);
  const first = (await screen.findByText("Never offer a visit on a Sunday.")).closest("li")!;
  expect(within(first).getByText(/Taught by Olivia/)).toBeInTheDocument();
  expect(within(first).getByRole("link", { name: "Open the run it came from" })).toHaveAttribute("href", "/runs/r7");
  const second = screen.getByText("Sign off as the front desk.").closest("li")!;
  expect(within(second).queryByRole("link")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument(); // a viewer can read, not teach
});

test("teach, reword and remove a lesson", async () => {
  signInAs("operator");
  const calls = backend([]);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  renderWithApp(<LessonsPanel agent={AGENT} />);
  await act(() => userEvent.click(screen.getByRole("button", { name: "Teach it something" })));
  const box = screen.getByLabelText("What should it remember for next time?");
  expect(screen.getByRole("button", { name: "Remember this" })).toBeDisabled();
  await act(() => userEvent.type(box, "  No Sunday visits. "));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Remember this" })));
  await waitFor(() => expect(calls).toEqual([{ method: "POST", path: "/api/agents/a1/lessons", body: { content: "No Sunday visits.", source_run_id: null } }]));
  expect(await screen.findByText("No Sunday visits.")).toBeInTheDocument();

  await act(() => userEvent.click(screen.getByRole("button", { name: "Edit “No Sunday visits.”" })));
  const edit = screen.getByLabelText("Edit this lesson");
  await act(async () => {
    await userEvent.clear(edit);
    await userEvent.type(edit, "No weekend visits.");
  });
  await act(() => userEvent.click(screen.getByRole("button", { name: "Save" })));
  const remove = await screen.findByRole("button", { name: "Remove “No weekend visits.”" });
  expect(calls[1]).toEqual({ method: "PATCH", path: "/api/agents/a1/lessons/l1", body: { content: "No weekend visits." } });
  await act(() => userEvent.click(remove));
  expect(await screen.findByText("Nothing yet")).toBeInTheDocument();
  expect(calls[2]).toMatchObject({ method: "DELETE", path: "/api/agents/a1/lessons/l1" });
});

test("from a run, the form starts with a suggestion and keeps the run; a refusal keeps what you wrote", async () => {
  signInAs("operator");
  const full = "Sales already has 30 lessons, the most it can keep in mind. Remove or combine some first.";
  const calls = backend([], full);
  const done = vi.fn();
  renderWithApp(<TeachLesson agentId="a1" runId="r9" suggestion="Ask before a discount over 10%." onDone={done} />);
  await act(() => userEvent.click(screen.getByRole("button", { name: "Remember this" })));
  expect(await screen.findByText(full)).toBeInTheDocument();
  expect(calls[0]!.body).toEqual({ content: "Ask before a discount over 10%.", source_run_id: "r9" });
  expect(done).not.toHaveBeenCalled();
  expect(screen.getByLabelText("What should it remember for next time?")).toHaveValue("Ask before a discount over 10%.");
});

test("someone who can't teach isn't shown the form", () => {
  signInAs("viewer");
  backend([]);
  renderWithApp(<TeachLesson agentId="a1" onDone={() => {}} />);
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});
