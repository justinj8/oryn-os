import { fireEvent, screen } from "@testing-library/react";
import Settings from "@/pages/Settings";
import { mockApi, renderWithApp } from "@/test/render";

afterEach(() => {
  // The preference stores outlive a test; put them back to their defaults.
  fireEvent.click(screen.queryByRole("radio", { name: /Ridgeline/ }) ?? document.body);
  delete document.documentElement.dataset.glass;
});

test("picking a scene keeps it in this browser", () => {
  mockApi({ "/api/members": [] });
  renderWithApp(<Settings />, "/settings");
  const dunes = screen.getByRole("radio", { name: /Dunes/ });
  fireEvent.click(dunes);
  expect(dunes).toBeChecked();
  expect(localStorage.getItem("oryn.scene")).toBe("dunes");
});

test("solid panes turn off the glass for the whole app", () => {
  mockApi({ "/api/members": [] });
  renderWithApp(<Settings />, "/settings");
  fireEvent.click(screen.getByRole("checkbox", { name: /Solid panes/ }));
  expect(document.documentElement.dataset.glass).toBe("solid");
  expect(localStorage.getItem("oryn.glass")).toBe("solid");
  fireEvent.click(screen.getByRole("checkbox", { name: /Solid panes/ }));
  expect(document.documentElement.dataset.glass).toBeUndefined();
  expect(localStorage.getItem("oryn.glass")).toBeNull();
});

test("a file that isn't an image is turned away with a reason", async () => {
  mockApi({ "/api/members": [] });
  renderWithApp(<Settings />, "/settings");
  const input = screen.getByText("Upload a picture").closest("label")!.querySelector("input[type=file]")!;
  fireEvent.change(input, { target: { files: [new File(["hi"], "notes.txt", { type: "text/plain" })] } });
  expect(await screen.findByRole("alert")).toHaveTextContent(/isn't an image/);
  expect(localStorage.getItem("oryn.scene")).toBeNull();
});
