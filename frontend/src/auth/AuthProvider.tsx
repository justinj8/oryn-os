import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, DEMO, getAuth, setAuth, setUnauthorizedHandler, type S } from "@/api/client";
import { load, save } from "./storage";

type Membership = S["MembershipOut"];
export type Role = "viewer" | "operator" | "admin" | "owner";
const RANK: Record<Role, number> = { viewer: 0, operator: 1, admin: 2, owner: 3 };

type Session = S["SessionOut"];
type Saved = { user: S["UserOut"]; memberships: Membership[] };

type AuthState = {
  token: string | null;
  user: S["UserOut"] | null;
  memberships: Membership[];
  tenant: Membership | null;
  role: Role | null;
  login: (email: string, password: string) => Promise<void>;
  /** Signs in with a session the API gave us, opening this workspace if they belong to it. */
  begin: (session: Session, tenantId?: string | null) => void;
  /** Carries on with a new token, after a change of password ended the old one. */
  renew: (token: string) => void;
  logout: () => void;
  setTenant: (tenantId: string) => void;
  can: (minimum: Role) => boolean;
};

const Ctx = createContext<AuthState | null>(null);
const K = { token: "oryn.token", tenant: "oryn.tenant", session: "oryn.session" };

function savedSession(): Saved | null {
  const raw = load(K.session);
  try {
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [token, setToken] = useState<string | null>(() => load(K.token));
  const [session, setSession] = useState<Saved | null>(savedSession);
  const [tenantId, setTenantId] = useState<string | null>(() => load(K.tenant));
  setAuth({ token, tenantId });

  // Nothing one person loaded may be there for the next one, so whatever is cached goes with them.
  const leave = useCallback(() => {
    setAuth({ token: null, tenantId: null });
    qc.clear();
    setToken(null);
    setSession(null);
    setTenantId(null);
  }, [qc]);

  const logout = useCallback(() => {
    leave();
    [K.token, K.tenant, K.session].forEach((k) => save(k, null));
  }, [leave]);

  useEffect(() => {
    // Another tab signed out, signed in again or changed the password: carry on from there.
    const follow = () => {
      const newer = load(K.token);
      if (newer === token) return;
      if (!newer) return leave();
      const saved = savedSession();
      // The other tab may be in another workspace; this one stays where it is if it can.
      const stays = saved?.memberships.some((m) => m.tenant_id === tenantId);
      const place = stays ? tenantId : load(K.tenant);
      setAuth({ token: newer, tenantId: place });
      if (saved?.user.id !== session?.user.id || place !== tenantId) qc.clear();
      setToken(newer);
      setSession(saved);
      setTenantId(place);
    };
    const onStorage = (e: StorageEvent) => (e.key === K.token || e.key === null) && follow();
    setUnauthorizedHandler(() => (load(K.token) === token ? logout() : follow()));
    window.addEventListener("storage", onStorage);
    return () => {
      setUnauthorizedHandler(null);
      window.removeEventListener("storage", onStorage);
    };
  }, [leave, logout, qc, token, session, tenantId]);

  // Roles and workspaces may have changed since this browser last signed in.
  useEffect(() => {
    const asked = load(K.token);
    if (!asked || DEMO) return;
    api
      .get<Session>("/api/auth/me")
      .then(({ user, memberships }) => {
        if (!user || !memberships || getAuth().token !== asked) return;
        setSession({ user, memberships });
        save(K.session, JSON.stringify({ user, memberships }));
        setTenantId((now) => (memberships.some((m) => m.tenant_id === now) ? now : (memberships[0]?.tenant_id ?? null)));
      })
      .catch(() => {});
  }, []);

  const begin = useCallback((s: Session, tenantId?: string | null) => {
    const wanted = tenantId ?? load(K.tenant);
    const keep = s.memberships.some((m) => m.tenant_id === wanted) ? wanted : (s.memberships[0]?.tenant_id ?? null);
    setAuth({ token: s.access_token, tenantId: keep });
    qc.clear();
    setToken(s.access_token);
    setSession({ user: s.user, memberships: s.memberships });
    setTenantId(keep);
    save(K.session, JSON.stringify({ user: s.user, memberships: s.memberships }));
    save(K.tenant, keep);
    save(K.token, s.access_token); // last: other tabs read the rest when they hear of it
  }, [qc]);

  const login = useCallback(
    async (email: string, password: string) => begin(await api.post<Session>("/api/auth/login", { email, password })),
    [begin],
  );

  const renew = useCallback((next: string) => {
    setAuth({ token: next });
    setToken(next);
    save(K.token, next);
  }, []);

  const setTenant = useCallback((id: string) => {
    setTenantId(id);
    setAuth({ tenantId: id });
    save(K.tenant, id);
  }, []);

  const value = useMemo<AuthState>(() => {
    const memberships = session?.memberships ?? [];
    const tenant = memberships.find((m) => m.tenant_id === tenantId) ?? null;
    const role = (tenant?.role as Role | undefined) ?? null;
    return {
      token,
      user: token ? (session?.user ?? null) : null,
      memberships,
      tenant,
      role,
      login,
      begin,
      renew,
      logout,
      setTenant,
      can: (minimum: Role) => role !== null && RANK[role] >= RANK[minimum],
    };
  }, [token, session, tenantId, login, begin, renew, logout, setTenant]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthState {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth must be used inside <AuthProvider>");
  return v;
}
