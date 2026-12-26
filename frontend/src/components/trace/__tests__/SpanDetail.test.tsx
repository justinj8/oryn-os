import { render, screen, within } from "@testing-library/react";
import { SpanDetail } from "@/components/trace/SpanDetail";
import type { SpanLike } from "@/components/trace/TraceWaterfall";

const span = (input: SpanLike["input"]): SpanLike => ({
  id: "s1",
  parent_span_id: null,
  agent_id: "a1",
  kind: "agent",
  name: "Sales · qualify",
  status: "ok",
  input,
  output: null,
  input_tokens: 0,
  output_tokens: 0,
  cost_usd: "0",
  simulated: true,
  attempt: 1,
  started_at: "2026-11-16T13:00:00Z",
  ended_at: "2026-11-16T13:00:04Z",
});
const KNEW = {
  instructions: "Be brief.",
  lessons: ["No Sunday visits."],
  memories: ["Prefers mornings."],
  agent_version: 4,
  unsaved_changes: false,
  model: "claude-opus-5-5",
};

test("an agent's turn shows what it had to go on, apart from the raw input", () => {
  render(<SpanDetail span={span({ goal: "Qualify Dana", knew: KNEW })} />);
  const knew = within(screen.getByRole("region", { name: "What it knew" }));
  for (const words of ["Be brief.", "No Sunday visits.", "Prefers mornings.", "Version 4", "claude-opus-5-5"]) {
    expect(knew.getByText(words)).toBeInTheDocument();
  }
  expect(screen.getByText(/"goal": "Qualify Dana"/)).not.toHaveTextContent("knew");
});

test("it says when there was nothing, and when the settings weren't saved", () => {
  render(<SpanDetail span={span({ knew: { ...KNEW, instructions: "", lessons: [], memories: null, unsaved_changes: true } })} />);
  const knew = within(screen.getByRole("region", { name: "What it knew" }));
  expect(knew.getByText("Only the standard ones.")).toBeInTheDocument();
  expect(knew.getByText("Nothing yet.")).toBeInTheDocument();
  expect(knew.getByText(/recalled what it could when this task started/)).toBeInTheDocument();
  expect(knew.getByText("Changes not saved yet")).toBeInTheDocument();
});

test("older recordings and other entries look as they did", () => {
  render(<SpanDetail span={span({ goal: "Qualify Dana" })} />);
  expect(screen.queryByText("What it knew")).not.toBeInTheDocument();
  expect(screen.getByText(/Qualify Dana/)).toBeInTheDocument();
});
