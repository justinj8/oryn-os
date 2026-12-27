import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ResetDemo } from "@/demo/ResetDemo";
import { demoRequest } from "@/demo/server";
import { renderWithApp } from "@/test/render";

const enabled = async () => ((await demoRequest("GET", "/api/simulate/traffic")) as { enabled: boolean }).enabled;

test("Reset demo asks first, then puts things back", async () => {
  const s = await demoRequest("POST", "/api/auth/login", {}, { email: "owner@northwind.test" });
  localStorage.setItem("oryn.session", JSON.stringify(s));
  await demoRequest("POST", "/api/simulate/traffic", {}, { enabled: true, rate_per_min: 2 });
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  renderWithApp(<ResetDemo />);
  const button = screen.getByRole("button", { name: "Reset demo" });
  await act(() => userEvent.click(button));
  expect(await enabled()).toBe(true);
  await act(() => userEvent.click(button));
  expect(await screen.findByText("The demo is back to how it started")).toBeInTheDocument();
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(await enabled()).toBe(false);
});
