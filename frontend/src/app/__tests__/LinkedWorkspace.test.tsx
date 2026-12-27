import { screen } from "@testing-library/react";
import { useLocation } from "react-router-dom";
import { getAuth } from "@/api/client";
import { LinkedWorkspace } from "@/app/LinkedWorkspace";
import { renderWithApp } from "@/test/render";

const session = {
  user: { id: "u1", email: "sam@x.test", name: "Sam" },
  memberships: [
    { tenant_id: "t-north", slug: "northwind", name: "Northwind HVAC", role: "owner" },
    { tenant_id: "t-bright", slug: "brightsmile", name: "Brightsmile Dental", role: "admin" },
  ],
};
const seen: (string | null)[] = [];

function Page() {
  const loc = useLocation();
  seen.push(getAuth().tenantId);
  return <p>{loc.pathname + loc.search}</p>;
}

function open(link: string) {
  seen.length = 0;
  localStorage.setItem("oryn.token", "t");
  localStorage.setItem("oryn.tenant", "t-north");
  localStorage.setItem("oryn.session", JSON.stringify(session));
  vi.spyOn(globalThis, "fetch").mockImplementation(() => Promise.resolve(new Response(JSON.stringify(session))));
  renderWithApp(
    <LinkedWorkspace>
      <Page />
    </LinkedWorkspace>,
    link,
  );
}

test("a link from an email opens in the workspace it is about, and nothing loads from another one first", async () => {
  open("/approvals/a1?workspace=brightsmile&tab=x");
  expect(await screen.findByText("/approvals/a1?tab=x")).toBeInTheDocument();
  expect(new Set(seen)).toEqual(new Set(["t-bright"]));
  expect(localStorage.getItem("oryn.tenant")).toBe("t-bright");
});

test("a link to a workspace they aren't in leaves them where they are", async () => {
  open("/approvals/a1?workspace=globex");
  expect(await screen.findByText(/approvals\/a1/)).toBeInTheDocument();
  expect(new Set(seen)).toEqual(new Set(["t-north"]));
});
