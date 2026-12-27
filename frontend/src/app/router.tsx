import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { createBrowserRouter, Navigate, useLocation } from "react-router-dom";
import { DEMO } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { InvitePage } from "@/auth/InvitePage";
import { LoginPage } from "@/auth/LoginPage";
import { Skeleton } from "@/components/ui";
import { Layout } from "./Layout";
import { LinkedWorkspace } from "./LinkedWorkspace";

const Landing = lazy(() => import("@/pages/Landing"));
const Overview = lazy(() => import("@/pages/Overview"));
const Runs = lazy(() => import("@/pages/Runs"));
const Approvals = lazy(() => import("@/pages/Approvals"));
const Agents = lazy(() => import("@/pages/Agents"));
const AgentNew = lazy(() => import("@/pages/AgentNew"));
const Workflows = lazy(() => import("@/pages/Workflows"));
const WorkflowBuilder = lazy(() => import("@/pages/WorkflowBuilder"));
const Connectors = lazy(() => import("@/pages/Connectors"));
const Simulators = lazy(() => import("@/pages/Simulators"));
const Settings = lazy(() => import("@/pages/Settings"));
const Calendar = lazy(() => import("@/pages/Calendar"));
const Schedules = lazy(() => import("@/pages/Schedules"));

/** Signed-out visitors see the landing page at "/" and are sent to sign in everywhere else. */
function Root() {
  const { user } = useAuth();
  const loc = useLocation();
  if (user) {
    // Another tab can sign in as someone else while this one is open: what was typed here isn't theirs.
    return (
      <LinkedWorkspace key={user.id}>
        <Layout />
      </LinkedWorkspace>
    );
  }
  if (loc.pathname === "/") {
    return (
      <Suspense fallback={<div className="min-h-dvh bg-paper" />}>
        <Landing />
      </Suspense>
    );
  }
  return <Navigate to="/login" state={{ from: loc.pathname + loc.search }} replace />;
}

/** The website embeds the app at /preview: in the hosted demo it signs in as the demo owner and opens the Overview. */
function Preview() {
  const { user, login } = useAuth();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!user && DEMO) login("owner@northwind.test", "oryn-demo").catch(() => setFailed(true));
  }, [user, login]);
  if (user) return <Navigate to="/" replace />;
  if (!DEMO || failed) return <Navigate to="/login" replace />;
  return <div className="h-dvh" />;
}

const page = (el: ReactNode) => <Suspense fallback={<Skeleton className="h-64" />}>{el}</Suspense>;

export const router = createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  { path: "/invite/:token", element: <InvitePage /> },
  { path: "/preview", element: <Preview /> },
  {
    path: "/",
    element: <Root />,
    children: [
      { index: true, element: page(<Overview />) },
      { path: "runs", element: page(<Runs />) },
      { path: "runs/:runId", element: page(<Runs />) },
      { path: "approvals", element: page(<Approvals />) },
      { path: "approvals/:approvalId", element: page(<Approvals />) },
      { path: "calendar", element: page(<Calendar />) },
      { path: "schedules", element: page(<Schedules />) },
      { path: "schedules/new", element: page(<Schedules />) },
      { path: "schedules/:scheduleId", element: page(<Schedules />) },
      { path: "agents", element: page(<Agents />) },
      { path: "agents/new", element: page(<AgentNew />) },
      { path: "agents/:agentId", element: page(<Agents />) },
      { path: "workflows", element: page(<Workflows />) },
      { path: "workflows/new", element: page(<WorkflowBuilder />) },
      { path: "workflows/:workflowId", element: page(<WorkflowBuilder />) },
      { path: "connectors", element: page(<Connectors />) },
      { path: "simulators", element: page(<Simulators />) },
      { path: "settings", element: page(<Settings />) },
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
]);
