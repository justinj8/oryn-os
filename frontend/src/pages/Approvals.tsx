import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, ChevronLeft, ChevronRight } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, ApiError } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { KIND_ICON, RequestDecision } from "@/components/approvals/RequestDecision";
import { Button, cx, Empty, ErrorNote, PANE, Segmented, Skeleton, Toolbar } from "@/components/ui";
import { useWaiting } from "@/hooks/useWaiting";
import { ago } from "@/lib/format";
import { isPageKey } from "@/lib/keys";
import { canDecide, decidedWords, headline, KIND_LABEL, kindOf, type Request } from "@/lib/requests";
import { usePageTitle } from "@/lib/title";

const notFound = (e: unknown) => e instanceof ApiError && [404, 422].includes(e.status);

/** The right-hand pane when there is no request to show in it. */
function Blank({ children, onBack }: { children: ReactNode; onBack?: () => void }) {
  return (
    <div className={cx(PANE, "min-w-0 flex-1", !onBack && "hidden lg:flex")}>
      <Toolbar
        leading={
          onBack && (
            <button onClick={onBack} className="-ml-1 flex items-center text-[13px] text-accent lg:hidden" aria-label="Back to requests">
              <ChevronLeft size={18} /> Approvals
            </button>
          )
        }
      />
      <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-center">{children}</div>
    </div>
  );
}

function Row({ a, on, onOpen }: { a: Request; on: boolean; onOpen: () => void }) {
  const amount = headline(a);
  const kind = kindOf(a);
  const Icon = KIND_ICON[kind];
  return (
    <button
      type="button"
      data-request={a.id}
      onClick={onOpen}
      aria-current={on ? "true" : undefined}
      className={cx("mx-2 block w-[calc(100%-16px)] cursor-default rounded-lg px-3 py-2.5 text-left select-none", on ? "bg-select text-white" : "hover:bg-fill")}
    >
      <span className="flex items-baseline gap-2">
        <span className={cx("h-2 w-2 shrink-0 translate-y-[-1px] rounded-full", a.status === "pending" ? "bg-hold" : a.status === "approved" ? "bg-clear" : "bg-idle")} aria-hidden />
        <span className="min-w-0 flex-1 truncate text-[13px] font-semibold">{a.description}</span>
        {amount && <span className={cx("shrink-0 font-figure text-[13px]", on ? "text-white" : "text-ink")}>{amount}</span>}
      </span>
      <span className={cx("mt-0.5 flex items-center gap-2 pl-4 text-[12px]", on ? "text-white/85" : "text-ink-3")}>
        <span className="flex shrink-0 items-center gap-1" title={KIND_LABEL[kind]}>
          <Icon size={11} aria-hidden />
          <span className="sr-only">{KIND_LABEL[kind]}</span>
        </span>
        <span className="min-w-0 flex-1 truncate">{a.status === "pending" ? a.run_title : decidedWords(a)}</span>
        <span className="shrink-0">{ago(a.requested_at)}</span>
      </span>
    </button>
  );
}

export default function Approvals() {
  const { tenant, can } = useAuth();
  const navigate = useNavigate();
  const { approvalId } = useParams();
  const [params] = useSearchParams();
  const view = params.get("view") === "history" ? "all" : "pending";
  const waiting = useWaiting();
  const history = useQuery({
    queryKey: ["approvals", "all", tenant?.tenant_id],
    queryFn: () => api.get<Request[]>("/api/approvals"),
    enabled: view === "all",
  });
  const q = view === "all" ? history : waiting.query;
  // What this person can decide comes first; the rest waits on somebody else.
  const items = useMemo(() => {
    const rows = q.data ?? [];
    if (view === "all") return rows;
    return [...rows.filter((a) => canDecide(a, can)), ...rows.filter((a) => !canDecide(a, can))];
  }, [q.data, view, can]);
  // With no request in the address the first one shows, and stays: a new arrival must not take its place under a finger.
  const [held, setHeld] = useState<string | null>(null);
  const shownId = approvalId ?? held;
  if (!shownId && items.length) setHeld(items[0].id);
  const index = items.findIndex((a) => a.id === shownId);
  // A link can point at a request that is not on this list any more: ask for it, never show another in its place.
  const one = useQuery({
    queryKey: ["approvals", "one", shownId, tenant?.tenant_id],
    queryFn: () => api.get<Request>(`/api/approvals/${encodeURIComponent(shownId!)}`),
    enabled: !!shownId && index < 0 && !q.isLoading,
    retry: (n, e) => n < 1 && !notFound(e),
  });
  const current = items[index] ?? (one.data?.id === shownId ? one.data : undefined);
  const [settleId, setSettleId] = useState<string | null>(null);
  const list = useRef<HTMLUListElement>(null);

  const go = (id: string | null, replace: boolean) => {
    setHeld(id);
    navigate({ pathname: id ? `/approvals/${id}` : "/approvals", search: params.toString() }, { replace });
  };
  const next = waiting.mine.find((a) => a.id !== shownId);
  const toNext = next && (() => open(next));
  const back = () => {
    setHeld(null);
    navigate({ pathname: "/approvals", search: params.toString() });
  };
  const open = (a: Request) => {
    setSettleId(null);
    go(a.id, !!approvalId);
  };

  usePageTitle("Approvals");
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isPageKey(e)) return;
      if (e.key.startsWith("Arrow") && (e.target as HTMLElement).closest?.('[role="log"]')) return; // they scroll what was said
      const move = (d: number) => {
        e.preventDefault();
        const next = items[Math.min(Math.max(index + d, 0), items.length - 1)];
        if (next) open(next);
      };
      if (e.key === "j" || e.key === "ArrowDown") move(1);
      if (e.key === "k" || e.key === "ArrowUp") move(-1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });
  // The open row stays in sight, and keeps the focus when it moved there from another row.
  useEffect(() => {
    const rows = list.current?.querySelectorAll<HTMLElement>("[data-request]") ?? [];
    const row = [...rows].find((el) => el.dataset.request === shownId);
    row?.scrollIntoView?.({ block: "nearest" });
    if (list.current?.contains(document.activeElement)) row?.focus();
  }, [shownId]);

  // After a decision the next request takes its place, the way an inbox moves on, unless the person already did.
  const onDecided = (id: string) => {
    if (id !== shownNow.current) return;
    const after = items[index + 1] ?? items[index - 1] ?? null;
    setSettleId(after?.id ?? null);
    go(after?.id ?? null, true);
  };
  const shownNow = useRef(shownId);
  useEffect(() => {
    shownNow.current = shownId;
  }, [shownId]);

  return (
    <>
      <section aria-label="Requests" className={cx(PANE, "w-full shrink-0 lg:w-[360px]", approvalId && "hidden lg:flex")}>
        <Toolbar title="Approvals" local />
        <div className="border-b border-line/70 px-3 py-2.5">
          <Segmented
            label="Show"
            value={view}
            onChange={(v) => {
              setHeld(null);
              navigate({ pathname: "/approvals", search: v === "all" ? "view=history" : "" }, { replace: true });
            }}
            options={[
              { value: "pending", label: waiting.query.data ? `Waiting ${waiting.count}` : "Waiting" },
              { value: "all", label: "History" },
            ]}
          />
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto py-1.5">
          {q.error && (
            <div className="px-3 pb-2">
              <ErrorNote error={q.error} what="The requests" onRetry={q.refetch} />
            </div>
          )}
          {q.isLoading ? (
            <div className="space-y-2 px-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-[72px]" />
              ))}
            </div>
          ) : items.length ? (
            <ul ref={list} aria-label="Approval requests" className="space-y-px">
              {items.map((a, i) => (
                <li key={a.id}>
                  {view === "pending" && !canDecide(a, can) && (i === 0 || canDecide(items[i - 1], can)) && (
                    <p className="px-5 pt-3 pb-1 text-[11.5px] font-semibold text-ink-3">Waiting on someone else</p>
                  )}
                  <Row a={a} on={a.id === current?.id} onOpen={() => open(a)} />
                </li>
              ))}
            </ul>
          ) : q.error ? null : (
            <Empty title={view === "pending" ? "You're all caught up" : "No approvals yet"}>
              When an agent needs a person (an approval, a question, a failed step or more budget), it waits here.
            </Empty>
          )}
        </div>
      </section>

      {current ? (
        // On a phone the list and a decision take turns; the decision shows once one is opened.
        <RequestDecision
          key={current.id}
          a={current}
          settle={settleId === current.id}
          onDecided={onDecided}
          onNext={view === "pending" ? toNext : undefined}
          onBack={back}
          className={approvalId ? undefined : "hidden lg:flex"}
        />
      ) : q.isLoading || one.isLoading ? (
        <Blank onBack={approvalId ? back : undefined}>
          <Skeleton className="h-40 w-full max-w-xl" />
        </Blank>
      ) : one.error ? (
        <Blank onBack={approvalId ? back : undefined}>
          {notFound(one.error) ? (
            <>
              <p className="text-[15px] font-semibold">This request doesn't exist</p>
              <p className="max-w-[38ch] text-[13px] text-ink-3">The link may be cut short, or it belongs to another workspace.</p>
            </>
          ) : (
            <ErrorNote error={one.error} what="This request" onRetry={one.refetch} />
          )}
          {toNext && (
            <Button size="sm" variant="primary" onClick={toNext}>
              Next request <ChevronRight size={13} aria-hidden />
            </Button>
          )}
        </Blank>
      ) : q.error ? (
        <Blank>
          <p className="text-[13px] text-ink-3">We can't tell what is waiting until the requests load.</p>
        </Blank>
      ) : (
        <Blank>
          <span className="flex h-14 w-14 items-center justify-center rounded-2xl bg-clear/12 text-clear">
            <CheckCircle2 size={28} strokeWidth={1.7} />
          </span>
          <p className="text-[15px] font-semibold">Nothing waiting on you</p>
          <p className="max-w-[34ch] text-[13px] text-ink-3">
            Agents pause here before risky actions, when they have a question, when a step fails or when they run out of budget. Nothing
            happens until a person decides.
          </p>
        </Blank>
      )}
    </>
  );
}
