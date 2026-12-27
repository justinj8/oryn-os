import { ChevronRight, MessageSquareQuote, UserRound, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { kindOf, shownArgs, WHY_HEADING, type Request } from "@/lib/requests";

function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="mt-4 overflow-hidden rounded-xl bg-group shadow-[inset_0_0_0_0.5px_var(--line)]">
      <p className="px-4 pt-3 pb-1 text-[11.5px] font-semibold text-ink-3">{title}</p>
      {children}
    </div>
  );
}

/** Everything behind a request, above what it will do: who it is for, what they wrote, and why an agent stopped to ask. */
export function RequestFacts({ a, icon: Icon }: { a: Request; icon: LucideIcon }) {
  const who = a.customer;
  const reach = who ? [who.name && who.company, who.email, who.phone].filter(Boolean).join(" · ") : "";
  const args = shownArgs(a);
  const words = kindOf(a) === "customer" ? null : a.customer_message; // a waiting customer's whole chat is below
  return (
    <div className="mt-6">
      {(who || words) && (
        <Card title="Customer">
          <div className="px-4 pt-1 pb-3.5">
            {who && (
              <p className="flex items-start gap-2.5 text-[13px]">
                <UserRound size={14} className="mt-0.5 shrink-0 text-ink-3" aria-hidden />
                <span className="min-w-0">
                  <span className="font-medium text-ink">{who.name ?? who.company ?? "Someone we don't know yet"}</span>
                  {reach && <span className="block break-words text-ink-3">{reach}</span>}
                </span>
              </p>
            )}
            {words && (
              <div className="mt-2 flex items-start gap-2.5 text-[13px]">
                <MessageSquareQuote size={14} className="mt-0.5 shrink-0 text-ink-3" aria-hidden />
                <blockquote className="max-h-56 min-w-0 flex-1 overflow-y-auto break-words whitespace-pre-wrap text-ink" tabIndex={words.length > 600 ? 0 : undefined}>
                  {words}
                </blockquote>
              </div>
            )}
          </div>
        </Card>
      )}

      <Card title={WHY_HEADING[kindOf(a)]}>
        {a.agent_note && (
          <p className="px-4 py-2 text-[13px] text-ink">
            <span className="font-medium">{a.agent_name ?? "The agent"}:</span> <span className="break-words whitespace-pre-wrap">{a.agent_note}</span>
          </p>
        )}
        <ul>
          {a.risk_reasons.map((r) => (
            <li key={r} className="flex items-start gap-2.5 px-4 py-2 text-[13px] text-ink-2">
              <Icon size={14} className="mt-0.5 shrink-0 text-hold" aria-hidden />
              <span className="block first-letter:uppercase">{r}</span>
            </li>
          ))}
        </ul>
        <Link to={`/runs/${a.run_id}`} className="flex items-center justify-between gap-3 border-t border-line/70 px-4 py-2.5 text-[13px] text-ink hover:bg-fill">
          <span className="truncate">{a.run_title ?? "View run"}</span>
          <ChevronRight size={14} className="shrink-0 text-ink-3" aria-hidden />
        </Link>
      </Card>

      {args.length > 0 && (
        <Card title={a.status === "pending" ? "What it will do" : "What it asked to do"}>
          <dl className="px-4 pt-1 pb-3 text-[13px]">
            {args.map(([label, value]) => (
              <div key={label} className="py-1 sm:flex sm:gap-3">
                <dt className="shrink-0 text-ink-3 sm:w-28">{label}</dt>
                <dd className="max-h-56 min-w-0 flex-1 overflow-y-auto break-words whitespace-pre-wrap text-ink">{value}</dd>
              </div>
            ))}
          </dl>
        </Card>
      )}
    </div>
  );
}
