import { ArrowLeft, Check } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, Navigate, useLocation } from "react-router-dom";
import { DEMO as HOSTED_DEMO } from "@/api/client";
import { Logo } from "@/components/brand/Logo";
import { ThemeToggle } from "@/components/chrome/ThemeToggle";
import { Button, cx } from "@/components/ui";
import { useAuth } from "./AuthProvider";

const DEMO = [
  { email: "owner@northwind.test", who: "Olivia, owner", where: "Northwind HVAC", can: "Sees everything, manages people and keys" },
  { email: "admin@northwind.test", who: "Admin", where: "Northwind HVAC", can: "Approves refunds up to the admin limit" },
  { email: "operator@northwind.test", who: "Operator", where: "Northwind HVAC", can: "Fires events, approves everyday actions" },
  { email: "owner@brightsmile.test", who: "Owner", where: "Brightsmile Dental", can: "A second, fully isolated business" },
];

// The hosted demo is a recording of one business; locally there's a second one to show isolation.
const ACCOUNTS = HOSTED_DEMO ? DEMO.filter((d) => d.email.endsWith("@northwind.test")) : DEMO;

export function LoginPage() {
  const { user, login } = useAuth();
  const loc = useLocation();
  const [email, setEmail] = useState(DEMO[0].email);
  const [password, setPassword] = useState("oryn-demo");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (user) return <Navigate to={(loc.state as { from?: string } | null)?.from ?? "/"} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(email.trim(), password);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-dvh flex-col px-4 py-4 sm:px-8 sm:py-6">
      <div className="on-scene flex items-center justify-between">
        <Link to="/" aria-label="Oryn OS home">
          <Logo />
        </Link>
        <span className="flex items-center gap-3">
          <ThemeToggle />
          <Link to="/" className="inline-flex items-center gap-1.5 text-sm text-ink-2 hover:text-ink">
            <ArrowLeft size={15} aria-hidden /> Home
          </Link>
        </span>
      </div>

      {/* One pane of glass over the scene: the form, and the demo accounts beside it on wide screens. */}
      <div className="flex flex-1 items-center justify-center py-8">
        <div className="card grid w-full max-w-[920px] animate-[pop_420ms_var(--ease-spring)] overflow-hidden rounded-[26px] lg:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)]">
          <div className="px-6 py-8 sm:px-10 sm:py-10">
            <h1 className="font-display text-[34px]">Sign in</h1>
            <p className="mt-2 text-[15px] text-ink-2">Pick a demo account to see the product as that person would.</p>
            <form onSubmit={submit} className="mt-7">
              <label className="block text-[13px] font-medium text-ink-2" htmlFor="email">
                Email
              </label>
              <input
                id="email"
                className="mt-1.5 h-11 w-full rounded-xl border border-line-2 bg-field px-3.5 text-[15px] outline-none transition-colors focus:border-accent"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete="username"
              />
              <label className="mt-4 block text-[13px] font-medium text-ink-2" htmlFor="password">
                Password
              </label>
              <input
                id="password"
                type="password"
                className="mt-1.5 h-11 w-full rounded-xl border border-line-2 bg-field px-3.5 text-[15px] outline-none transition-colors focus:border-accent"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
              />
              {error && (
                <p role="alert" className="mt-3 text-sm text-fail">
                  {error}
                </p>
              )}
              <Button variant="primary" size="lg" type="submit" className="mt-6 w-full" disabled={busy}>
                {busy ? "Signing in…" : "Sign in"}
              </Button>
            </form>
            <p className="mt-6 text-[13px] text-ink-3">
              {HOSTED_DEMO
                ? "This hosted demo runs entirely in your browser, starting from a recording of one business. Any password works until you change one. Run it locally to see a second, fully isolated business."
                : "Every demo account uses the password oryn-demo. This runs on your machine only."}
            </p>
            <div className="mt-5 flex flex-wrap gap-2 lg:hidden">
              {ACCOUNTS.map((d) => (
                <button
                  key={d.email}
                  type="button"
                  onClick={() => setEmail(d.email)}
                  className={cx(
                    "rounded-full border px-3 py-1.5 text-[13px] transition-colors",
                    d.email === email ? "border-ink bg-ink text-paper" : "border-line-2 text-ink-2 hover:border-ink-3/50",
                  )}
                >
                  {d.who}, {d.where}
                </button>
              ))}
            </div>
          </div>

          <aside className="hidden border-l border-line bg-fill px-8 py-10 lg:block">
            <p className="text-[13px] font-medium text-ink-2">Demo accounts</p>
            <ul className="mt-3 space-y-1.5" aria-label="Demo accounts">
              {ACCOUNTS.map((d) => {
                const on = d.email === email;
                return (
                  <li key={d.email}>
                    <button
                      type="button"
                      onClick={() => setEmail(d.email)}
                      aria-pressed={on}
                      className={cx(
                        "flex w-full items-start gap-3 rounded-2xl px-4 py-3.5 text-left transition-colors",
                        on ? "bg-accent-soft shadow-[inset_0_0_0_1px_color-mix(in_srgb,var(--accent)_35%,transparent)]" : "hover:bg-fill",
                      )}
                    >
                      <span
                        className={cx(
                          "mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border",
                          on ? "border-accent bg-accent text-white" : "border-line-2",
                        )}
                        aria-hidden
                      >
                        {on && <Check size={12} strokeWidth={3} />}
                      </span>
                      <span className="min-w-0">
                        <span className="block text-[15px] font-medium text-ink">
                          {d.who} <span className="font-normal text-ink-3">at {d.where}</span>
                        </span>
                        <span className="block text-[13px] text-ink-3">{d.can}</span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
            <p className="mt-6 text-sm leading-relaxed text-ink-3">
              See both sides: sign in as the operator and send a lead from Simulators, then sign out and approve its discount as the admin.
              You can't approve a run you started while someone else can.
            </p>
          </aside>
        </div>
      </div>
    </main>
  );
}
