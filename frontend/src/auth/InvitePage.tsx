import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent, type InputHTMLAttributes } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError, type S } from "@/api/client";
import { Logo } from "@/components/brand/Logo";
import { ThemeToggle } from "@/components/chrome/ThemeToggle";
import { Button, Skeleton } from "@/components/ui";
import { useAuth } from "./AuthProvider";

const MIN_PASSWORD = 10;

function Field({ label, ...input }: { label: string } & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <label className="mt-4 block text-[13px] font-medium text-ink-2">
      {label}
      <input
        {...input}
        required
        className="mt-1.5 h-11 w-full rounded-xl border border-line-2 bg-field px-3.5 text-[15px] font-normal text-ink outline-none transition-colors focus:border-accent"
      />
    </label>
  );
}

/** Where an invite link leads. Nobody belongs to the workspace until they say who they are here. */
export function InvitePage() {
  const { token = "" } = useParams();
  const { user, begin, logout } = useAuth();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const invite = useQuery({
    queryKey: ["invite", token],
    queryFn: () => api.post<S["InviteView"]>("/api/auth/invites/open", { token }),
    retry: (n, e) => !(e instanceof ApiError) && n < 2,
    enabled: !busy, // once accepted there is nothing left to ask about
  });

  async function accept(body: { password?: string; name?: string }) {
    setBusy(true);
    setError(null);
    try {
      const joined = await api.post<S["JoinedOut"]>("/api/auth/invites/accept", { token, ...body });
      begin(joined, joined.tenant_id);
      navigate("/", { replace: true });
    } catch (e) {
      setError((e as Error).message);
      // Someone may have made the account, or used the link, since this page was opened.
      if (e instanceof ApiError && [409, 410].includes(e.status)) invite.refetch();
      setBusy(false);
    }
  }

  const inv = invite.data;
  const role = inv && `${/^[aeiou]/.test(inv.role) ? "an" : "a"} ${inv.role}`;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    accept(inv?.has_account ? { password } : { name, password });
  };

  return (
    <main className="flex min-h-dvh flex-col px-4 py-4 sm:px-8 sm:py-6">
      <div className="on-scene flex items-center justify-between">
        <Link to="/" aria-label="Oryn OS home">
          <Logo />
        </Link>
        <ThemeToggle />
      </div>
      <div className="flex flex-1 items-center justify-center py-8">
        <div className="card w-full max-w-[460px] rounded-[26px] px-6 py-8 sm:px-10 sm:py-10">
          {invite.isPending && <Skeleton className="h-48" />}
          {invite.error && (
            <>
              <h1 className="font-display text-[30px]">This link doesn't work</h1>
              <p role="alert" className="mt-3 text-[15px] text-ink-2">
                {(invite.error as Error).message}
              </p>
              <Link to="/login" className="mt-6 inline-block text-[15px] text-accent">
                Go to sign in
              </Link>
            </>
          )}
          {inv && !invite.error && (
            <>
              <h1 className="font-display text-[30px]">Join {inv.workspace}</h1>
              <p className="mt-2 text-[15px] text-ink-2">
                You're invited as {role}, using {inv.email}.
              </p>
              {user && user.email !== inv.email ? (
                <>
                  <p className="mt-5 text-[15px] text-ink-2">
                    You're signed in as {user.email}. Sign out to accept this invite as {inv.email}.
                  </p>
                  <Button variant="primary" size="lg" className="mt-6 w-full" onClick={logout}>
                    Sign out and continue
                  </Button>
                </>
              ) : user ? (
                <Button variant="primary" size="lg" className="mt-6 w-full" disabled={busy} onClick={() => accept({})}>
                  {busy ? "Joining…" : `Join as ${user.name}`}
                </Button>
              ) : (
                <form onSubmit={submit} className="mt-5">
                  {/* Hidden, so password managers save the password under the right email. */}
                  <input type="email" autoComplete="username" value={inv.email} readOnly hidden />
                  {inv.has_account ? (
                    <Field label="Your password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
                  ) : (
                    <>
                      <Field label="Your name" autoComplete="name" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
                      <Field
                        label={`Choose a password, at least ${MIN_PASSWORD} characters`}
                        type="password"
                        autoComplete="new-password"
                        minLength={MIN_PASSWORD}
                        maxLength={200}
                        value={password}
                        onChange={(e) => setPassword(e.target.value)}
                      />
                    </>
                  )}
                  <Button variant="primary" size="lg" type="submit" className="mt-6 w-full" disabled={busy}>
                    {busy ? "Joining…" : inv.has_account ? "Sign in and join" : "Create account and join"}
                  </Button>
                </form>
              )}
              {error && (
                <p role="alert" className="mt-4 text-sm text-fail">
                  {error}
                </p>
              )}
            </>
          )}
        </div>
      </div>
    </main>
  );
}
