import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { setAuth } from "@/api/client";
import { CommandPalette, rank } from "@/components/command/CommandPalette";
import { mockApi, renderWithApp } from "@/test/render";

function signIn(role = "admin", slug = "n") {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem(
    "oryn.session",
    JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug, name: "Northwind", role }] }),
  );
  setAuth({ token: "tok", tenantId: "t1" });
}

function Where() {
  return <p data-testid="where">{useLocation().pathname}</p>;
}

function renderPalette(onClose = vi.fn()) {
  renderWithApp(
    <Routes>
      <Route path="*" element={<><CommandPalette onClose={onClose} theme="system" setTheme={() => {}} /><Where /></>} />
    </Routes>,
  );
  return onClose;
}

test("rank keeps only commands containing every word, prefix matches first", () => {
  const runs = { label: "Runs", group: "Go to" };
  const newRun = { label: "New workflow", group: "Create", keywords: "builder" };
  expect(rank("ru", runs)).toBeGreaterThan(rank("ru", { label: "Approvals", group: "Go to", keywords: "inbox rules" }));
  expect(rank("new builder", newRun)).toBeGreaterThan(0);
  expect(rank("new zebra", newRun)).toBe(0);
  expect(rank("", runs)).toBe(1);
});

test("typing filters the menu and Enter goes to the highlighted page", async () => {
  signIn();
  mockApi({ "/api/search": [] });
  const onClose = renderPalette();
  const input = screen.getByRole("combobox");
  expect(input).toHaveFocus();
  await act(() => userEvent.type(input, "approv"));
  expect(screen.getByRole("option", { name: /Approvals/ })).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByRole("option", { name: /^Agents/ })).not.toBeInTheDocument();
  await act(() => userEvent.keyboard("{Enter}"));
  expect(onClose).toHaveBeenCalled();
  expect(screen.getByTestId("where").textContent).toBe("/approvals");
});

test("viewers are not offered actions they cannot take", async () => {
  signIn("viewer");
  mockApi({ "/api/search": [] });
  renderPalette();
  expect(screen.queryByText("New workflow")).not.toBeInTheDocument();
  expect(screen.queryByText(/New lead asking for a 15% discount/)).not.toBeInTheDocument();
  expect(screen.getByText("Runs")).toBeInTheDocument();
});

test("search hits from the API appear above commands", async () => {
  signIn();
  mockApi({
    "/api/search": [{ kind: "run", id: "r1", title: "New lead workflow for Dana Reyes", subtitle: "Completed", href: "/runs/r1" }],
  });
  renderPalette();
  await act(() => userEvent.type(screen.getByRole("combobox"), "dana"));
  const hit = await screen.findByRole("option", { name: /Dana Reyes/ });
  expect(hit).toHaveAttribute("aria-selected", "true");
});

test("a simulated lead fits the workspace it is fired in", async () => {
  signIn("operator", "brightsmile");
  const fetch = mockApi({ "/api/search": [], "/api/simulate/events": { event_id: "e1", created: true, run_ids: [] } });
  renderPalette();
  await act(() => userEvent.type(screen.getByRole("combobox"), "15% discount"));
  await act(() => userEvent.keyboard("{Enter}"));
  const sent = await vi.waitFor(() => {
    const call = fetch.mock.calls.find(([url]) => String(url).startsWith("/api/simulate/events"));
    if (!call) throw new Error("no simulated event was posted");
    return JSON.parse(String(call[1]?.body));
  });
  expect(sent.type).toBe("lead.created");
  expect(sent.payload.need).toBe("invisalign consult");
});

test("every page is in the menu, and an admin can start a new agent from it", async () => {
  signIn();
  mockApi({ "/api/search": [] });
  renderPalette();
  for (const name of ["Calendar", "Schedules"]) expect(screen.getByRole("option", { name: new RegExp(`^${name}`) })).toBeInTheDocument();
  await act(() => userEvent.type(screen.getByRole("combobox"), "new agent"));
  await act(() => userEvent.keyboard("{Enter}"));
  expect(screen.getByTestId("where").textContent).toBe("/agents/new");
});

test("a schedule found by name opens that schedule", async () => {
  signIn();
  mockApi({ "/api/search": [{ kind: "schedule", id: "s1", title: "Morning invoice sweep", subtitle: "Every day at 08:30", href: "/schedules/s1" }] });
  renderPalette();
  await act(() => userEvent.type(screen.getByRole("combobox"), "sweep"));
  await screen.findByRole("option", { name: /Morning invoice sweep/ });
  expect(screen.getByRole("group", { name: "Schedules" })).toBeInTheDocument();
  await act(() => userEvent.keyboard("{Enter}"));
  expect(screen.getByTestId("where").textContent).toBe("/schedules/s1");
});
