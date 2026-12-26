import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { setAuth } from "@/api/client";
import Calendar from "@/pages/Calendar";
import { mockApi, renderWithApp } from "@/test/render";

beforeEach(() => {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role: "operator" }] }));
  setAuth({ token: "tok", tenantId: "t1" });
});

const today = new Date();
const at = (h: number, m = 0) => new Date(today.getFullYear(), today.getMonth(), today.getDate(), h, m).toISOString();
const deadline = (n: number) => ({ id: `deadline:a${n}`, kind: "deadline", title: `Refund ${n}`, starts_at: at(16, n), ends_at: null, status: "pending", href: `/approvals/a${n}`, run_id: null, approval_id: `a${n}`, schedule_id: null, skipped: false, subtitle: null });

function Where() {
  return <p data-testid="where">{useLocation().pathname}</p>;
}

test("a crowded hour shows one item and how many more, each of which can be opened", async () => {
  mockApi({ "/api/calendar": { start: at(0), end: at(23), timezone: "UTC", days: [], items: Array.from({ length: 11 }, (_, i) => deadline(i + 1)) } });
  renderWithApp(
    <Routes>
      <Route path="*" element={<><Calendar /><Where /></>} />
    </Routes>,
  );
  expect(await screen.findByRole("button", { name: /Refund 1$/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Refund 5/ })).not.toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("button", { name: "10 more" })));
  const more = screen.getByRole("dialog", { name: "10 more" });
  await act(() => userEvent.click(within(more).getByRole("button", { name: /Refund 11/ })));
  await act(() => userEvent.click(within(screen.getByRole("dialog", { name: "Refund 11" })).getByRole("link", { name: "Decide now" })));
  expect(screen.getByTestId("where").textContent).toBe("/approvals/a11");
});

test("two things at once still sit side by side", async () => {
  mockApi({ "/api/calendar": { start: at(0), end: at(23), timezone: "UTC", days: [], items: [deadline(1), deadline(2)] } });
  renderWithApp(<Calendar />);
  expect(await screen.findByRole("button", { name: /Refund 1/ })).toHaveStyle({ width: "calc(50% - 4px)" });
  expect(screen.getByRole("button", { name: /Refund 2/ })).toBeInTheDocument();
});

test("says whose clock the times are on when the workspace is somewhere else", async () => {
  const calendar = { start: at(0), end: at(23), timezone: "UTC", days: [], items: [] };
  const mine = Intl.DateTimeFormat().resolvedOptions().timeZone;
  mockApi({ "/api/calendar": calendar, "/api/schedules/defaults": { timezone: mine === "Pacific/Kiritimati" ? "Asia/Tokyo" : "Pacific/Kiritimati" } });
  const { unmount } = renderWithApp(<Calendar />);
  expect(await screen.findByText(/^Times are in your own time zone\. The workspace runs on .+ time\.$/)).toBeInTheDocument();
  unmount();
  mockApi({ "/api/calendar": calendar, "/api/schedules/defaults": { timezone: mine } });
  renderWithApp(<Calendar />);
  await screen.findByRole("radiogroup", { name: "View" });
  expect(screen.queryByText(/your own time zone/)).not.toBeInTheDocument();
});
