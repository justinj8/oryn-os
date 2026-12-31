import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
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

const monday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - ((today.getDay() + 6) % 7));
const on = (day: number, h = 0) => new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + day, h);
const named = (d: Date) => new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric" }).format(d);
const busy = (from: Date, to: Date, more = {}) => ({ ...deadline(1), id: "block:b1", kind: "block", title: "Blocked", starts_at: from.toISOString(), ends_at: to.toISOString(), ...more });
const show = (...items: unknown[]) => {
  mockApi({ "/api/calendar": { start: on(0).toISOString(), end: on(7).toISOString(), timezone: "UTC", days: [], items } });
  return renderWithApp(<Calendar />);
};

test("time that is blocked past midnight is drawn on every day it takes, as long as it takes there", async () => {
  show(busy(on(1, 14), on(3, 10)));
  await screen.findAllByRole("button", { name: /Blocked/ });
  const block = (day: number) => within(screen.getByRole("gridcell", { name: named(on(day)) })).queryByRole("button", { name: /Blocked/ });
  expect(block(0)).toBeNull();
  expect(block(1)).toHaveStyle({ top: `${14 * 44}px`, height: `${10 * 44}px` });
  expect(block(1)).toHaveTextContent("from 2:00 PM");
  expect(block(2)).toHaveStyle({ top: "0px", height: `${24 * 44}px` });
  expect(block(2)).toHaveTextContent("all day");
  expect(block(3)).toHaveStyle({ top: "0px", height: `${10 * 44}px` });
  expect(block(3)).toHaveTextContent("until 10:00 AM");
  expect(block(4)).toBeNull();
  await act(() => userEvent.click(block(3)!));
  const from = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
  expect(screen.getByRole("dialog")).toHaveTextContent(`${from.format(on(1))}, 2:00 PM – Thu, ${from.format(on(3))}, 10:00 AM`);
});

test("time blocked until midnight doesn't reach into the next day, in the month either", async () => {
  show(busy(on(1), on(2)));
  expect(await screen.findAllByRole("button", { name: /Blocked/ })).toHaveLength(1);
  await act(() => userEvent.click(screen.getByRole("button", { name: /Blocked/ })));
  expect(screen.getByRole("dialog")).toHaveTextContent(/Tue, .+, all day/);
  await act(() => userEvent.keyboard("{Escape}"));
  await act(() => userEvent.click(screen.getByRole("radio", { name: "Month" })));
  expect(await screen.findAllByRole("button", { name: /Blocked/ })).toHaveLength(1);
});

test("the agenda lists blocked time under each day, and none that is over", async () => {
  vi.stubGlobal("innerWidth", 390);
  const day = (n: number) => new Date(today.getFullYear(), today.getMonth(), today.getDate() + n);
  show(busy(day(-2), day(2)));
  await screen.findAllByRole("button", { name: /Blocked/ });
  expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual([named(day(0)), named(day(1))]);
  vi.unstubAllGlobals();
});

test("all day is midnight to midnight where the business is", async () => {
  const sent: { starts_at: string; ends_at: string }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = String(input);
    if (init?.method === "POST") sent.push(JSON.parse(String(init.body)));
    const body = url.includes("defaults") ? { timezone: "Asia/Tokyo" } : init?.method === "POST" ? { id: "b", overlaps: 0 } : { start: at(0), end: at(23), timezone: "UTC", days: [], items: [] };
    return Promise.resolve(new Response(JSON.stringify(body)));
  });
  renderWithApp(<Calendar />);
  await act(async () => void fireEvent.click(screen.getByRole("gridcell", { name: named(on(2)) })));
  await waitFor(() => expect(screen.getByRole("option", { name: "all day" })).toBeEnabled()); // once the business's zone is known
  await act(() => userEvent.selectOptions(screen.getByLabelText("Block length"), "all day"));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Block" })));
  const [start, end] = [new Date(sent[0].starts_at), new Date(sent[0].ends_at)];
  const there = (d: Date) => d.toLocaleTimeString("en-GB", { timeZone: "Asia/Tokyo" });
  expect([there(start), there(end)]).toEqual(["00:00:00", "00:00:00"]);
  expect(end.getTime() - start.getTime()).toBe(24 * 3600_000);
  expect(start <= on(2) && on(2) < end).toBe(true);
});
