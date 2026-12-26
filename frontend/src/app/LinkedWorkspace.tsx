import { useQueryClient } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "@/auth/AuthProvider";

/** An email's link names its workspace, because someone who belongs to several may have been in another one last. */
export function LinkedWorkspace({ children }: { children: ReactNode }) {
  const { memberships, tenant, setTenant } = useAuth();
  const qc = useQueryClient();
  const nav = useNavigate();
  const loc = useLocation();
  const slug = new URLSearchParams(loc.search).get("workspace");
  const linked = memberships.find((m) => m.slug === slug)?.tenant_id;
  const elsewhere = !!linked && linked !== tenant?.tenant_id;
  useEffect(() => {
    if (!linked) return;
    if (elsewhere) {
      setTenant(linked);
      qc.clear();
      return;
    }
    const rest = new URLSearchParams(loc.search);
    rest.delete("workspace");
    nav({ pathname: loc.pathname, search: rest.toString(), hash: loc.hash }, { replace: true, state: loc.state });
  }, [linked, elsewhere, setTenant, qc, nav, loc]);
  return elsewhere ? null : children;
}
