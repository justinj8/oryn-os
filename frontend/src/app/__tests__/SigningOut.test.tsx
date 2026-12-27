import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider } from "react-router-dom";
import { router } from "@/app/router";
import { AuthProvider } from "@/auth/AuthProvider";
import { ToastProvider } from "@/components/ui/toast";

const NOW = new Date().toISOString();
const NORTH = { tenant_id: "t-north", slug: "northwind", name: "Northwind HVAC" };
const BRIGHT = { tenant_id: "t-bright", slug: "brightsmile", name: "Brightsmile Dental" };
const person = (id: string, workspace: typeof NORTH, role: string) => ({
  access_token: `tok-${id}`,
  user: { id, email: `${id}@x.test`, name: id },
  memberships: [{ ...workspace, role }],
});
const PEOPLE = { olivia: person("olivia", NORTH, "owner"), omar: person("omar", NORTH, "operator"), bea: person("bea", BRIGHT, "viewer") };

const RUN = {
  id: "r1", title: "Refund for Dana Whitfield", kind: "workflow", status: "completed", workflow_id: "w", started_at: NOW, ended_at: NOW, duration_s: 3,
  total_input_tokens: 0, total_output_tokens: 0, total_cost_usd: "0", simulated_cost: true, outcome_summary: "Refunded $250 to Dana Whitfield", error: null,
  temporal_workflow_id: "wf", route: [], rerunnable: true, blackboard: {}, approvals: [], outcomes: [], live_state: null,
};
const REQUEST = {
  id: "a1", run_id: "r1", run_title: "Refund", step_id: "s", kind: "action", action_tool: "billing.issue_refund", action_args: { amount_usd: 5000 }, editable_fields: [],
  description: "Refund $5,000 to Dana", risk_reasons: [], min_role: "owner", status: "pending", requested_at: NOW, expires_at: null, decided_by: null, decided_at: null,
  comment: null, options: [], response: null, escalation_level: 0,
};

/** The whole app as main.tsx starts it, with a little server that knows who is asking. */
async function openApp(path: string) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const { pathname } = new URL(String(input), "http://t");
    const who = new Headers(init?.headers).get("Authorization")?.replace("Bearer tok-", "");
    const say = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    if (pathname === "/api/auth/login") return say(PEOPLE[JSON.parse(String(init!.body)).email.split("@")[0] as keyof typeof PEOPLE]);
    if (pathname.startsWith("/api/runs/r1") && who === "bea") return say({ detail: "run not found" }, 404);
    if (pathname === "/api/runs/r1") return say(RUN);
    if (pathname === "/api/runs/counts") return say({});
    if (pathname === "/api/runs") return say({ items: who === "bea" ? [] : [RUN], next_cursor: null });
    if (pathname.startsWith("/api/approvals")) {
      const seen = { ...REQUEST, can_decide: who === "olivia", blocked_reason: who === "olivia" ? null : "This needs an owner." };
      return say(pathname === "/api/approvals" ? [seen] : seen);
    }
    if (pathname === "/api/system/status") return say({ ok: true, checks: [] });
    return say([]);
  });
  await router.navigate(path);
  const qc = new QueryClient({ defaultOptions: { queries: { staleTime: 10_000, retry: 1, refetchOnWindowFocus: false } } });
  render(
    <QueryClientProvider client={qc}>
      <AuthProvider>
        <ToastProvider>
          <RouterProvider router={router} />
        </ToastProvider>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

async function signIn(id: keyof typeof PEOPLE) {
  const email = await screen.findByLabelText("Email");
  await act(async () => {
    await userEvent.clear(email);
    await userEvent.type(email, `${id}@x.test`);
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  });
  await screen.findByRole("button", { name: "Sign out" }, { timeout: 5000 });
}
const signOut = () => act(() => userEvent.click(screen.getByRole("button", { name: "Sign out" })));

test("someone from another business who signs in next never sees what was open before", async () => {
  await openApp("/runs/r1");
  await signIn("olivia");
  expect((await screen.findAllByText(/Dana Whitfield/, {}, { timeout: 5000 })).length).toBeGreaterThan(0);
  await signOut();
  await signIn("bea");
  expect(screen.queryByText(/Dana Whitfield/)).not.toBeInTheDocument();
  expect(await screen.findByText("This run doesn't exist", {}, { timeout: 5000 })).toBeInTheDocument();
}, 20_000);

test("an operator who signs in after an owner isn't offered the owner's decision", async () => {
  await openApp("/approvals/a1");
  await signIn("olivia");
  expect(await screen.findByRole("button", { name: /^Approve/ }, { timeout: 5000 })).toBeInTheDocument();
  await signOut();
  await signIn("omar");
  expect((await screen.findAllByText(/Refund \$5,000 to Dana/, {}, { timeout: 5000 })).length).toBeGreaterThan(0);
  await waitFor(() => expect(screen.queryByRole("button", { name: /^Approve/ })).not.toBeInTheDocument(), { timeout: 100 });
}, 20_000);
