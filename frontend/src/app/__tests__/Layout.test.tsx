import { act, screen, waitFor } from "@testing-library/react";
import { Link, Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import { Layout } from "@/app/Layout";
import { PageHeader } from "@/components/ui";
import { mockApi, renderWithApp } from "@/test/render";

const request = (id: string, can_decide: boolean) => ({ id, status: "pending", min_role: "operator", can_decide });

test("the tab title counts what waits on you, on every page, as it changes", async () => {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem(
    "oryn.session",
    JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role: "operator" }] }),
  );
  setAuth({ token: "tok", tenantId: "t1" });
  const routes: Record<string, unknown> = { "/api/approvals": [request("a", true), request("b", true), request("c", false)] };
  mockApi(routes);
  const { client } = renderWithApp(
    <Routes>
      <Route element={<Layout />}>
        <Route path="/connectors" element={<><PageHeader title="Connectors" /><Link to="/agents">Next</Link></>} />
        <Route path="/agents" element={<PageHeader title="Agents" />} />
      </Route>
    </Routes>,
    "/connectors",
  );
  await waitFor(() => expect(document.title).toBe("(2) Connectors · Oryn OS"));
  expect(screen.getByLabelText("2 waiting on you")).toBeInTheDocument();
  await act(async () => screen.getByText("Next").click());
  expect(document.title).toBe("(2) Agents · Oryn OS");
  routes["/api/approvals"] = [request("c", false)];
  await act(() => client.invalidateQueries({ queryKey: ["approvals"] }));
  await waitFor(() => expect(document.title).toBe("Agents · Oryn OS"));
});
