import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { Dialog, Drawer } from "@/components/ui";

function Page({ kind }: { kind: "dialog" | "drawer" }) {
  const [open, setOpen] = useState(false);
  const Box = kind === "dialog" ? Dialog : Drawer;
  return (
    <>
      <button onClick={() => setOpen(true)}>Open</button>
      <button>Behind</button>
      <Box open={open} onClose={() => setOpen(false)} title="Details">
        <button>First</button>
        <button disabled>Off</button>
        <button>Last</button>
      </Box>
    </>
  );
}

test.each(["dialog", "drawer"] as const)("a %s keeps Tab inside, closes on Escape and gives focus back", async (kind) => {
  render(<Page kind={kind} />);
  await userEvent.click(screen.getByText("Open"));
  expect(screen.getByRole("dialog", { name: "Details" })).toHaveFocus();
  await userEvent.tab({ shift: true });
  expect(screen.getByText("Last")).toHaveFocus();
  await userEvent.tab();
  expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
  await userEvent.tab({ shift: true });
  expect(screen.getByText("Last")).toHaveFocus();
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.getByText("Open")).toHaveFocus();
});
