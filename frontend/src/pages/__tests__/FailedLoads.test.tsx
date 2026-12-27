import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { setAuth } from "@/api/client";
import { ActivityButton, StatusButton } from "@/components/chrome/Popovers";
import Calendar from "@/pages/Calendar";
import Connectors from "@/pages/Connectors";
import Runs from "@/pages/Runs";
import Schedules from "@/pages/Schedules";
import { renderWithApp } from "@/test/render";

beforeEach(() => {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role: "operator" }] }));
  setAuth({ token: "tok", tenantId: "t1" });
  vi.spyOn(globalThis, "fetch").mockImplementation(() => Promise.resolve(new Response("<html>Bad gateway</html>", { status: 502 })));
});

const pages: [string, ReactElement, RegExp, RegExp][] = [
  ["runs", <Runs />, /The runs didn't load/, /No runs/],
  ["schedules", <Schedules />, /The scheduled tasks didn't load/, /Nothing scheduled yet/],
  ["calendar", <Calendar />, /The calendar didn't load/, /Nothing in the next two weeks/],
  ["connectors", <Connectors />, /The connectors didn't load/, /No contacts yet/],
];
test.each(pages)("when %s can't load, the page says so and offers another try", async (_, page, failed, empty) => {
  if (failed.source.includes("calendar")) vi.stubGlobal("innerWidth", 390); // the agenda
  renderWithApp(page);
  expect(await screen.findByText(failed)).toBeInTheDocument();
  expect(screen.queryByText(empty)).not.toBeInTheDocument();
  const before = vi.mocked(fetch).mock.calls.length;
  await act(async () => userEvent.click(screen.getAllByRole("button", { name: "Try again" })[0]));
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.length).toBeGreaterThan(before));
  vi.unstubAllGlobals();
});

test("the activity and status menus never report calm when they couldn't ask", async () => {
  renderWithApp(
    <>
      <ActivityButton />
      <StatusButton />
    </>,
  );
  await act(() => userEvent.click(screen.getByRole("button", { name: "Activity" })));
  expect(await screen.findByText(/Activity didn't load/)).toBeInTheDocument();
  expect(screen.queryByText("Nothing to report")).not.toBeInTheDocument();
  await act(async () => userEvent.click(await screen.findByRole("button", { name: "System status: Can't check systems" })));
  expect(await screen.findByText(/couldn't be reached/)).toBeInTheDocument();
});
