import { useQuery } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { KIND_ICON, RequestDecision } from "@/components/approvals/RequestDecision";
import { cx, Empty, ErrorNote, PANE, Segmented, Skeleton, Toolbar } from "@/components/ui";
import { ago } from "@/lib/format";
import { isPageKey } from "@/lib/keys";
import { headline, KIND_LABEL, kindOf } from "@/lib/requests";

type Approval = S["ApprovalOut"];

export default function Approvals() {
  const { tenant } = useAuth();
  const navigate = useNavigate();
  const { approvalId } = useParams();
  const [params] = useSearchParams();
  const view = params.get("view") === "history" ? "all" : "pending";
  const q = useQuery({
    queryKey: ["approvals", view, tenant?.tenant_id],
    queryFn: () => api.get<Approval[]>("/api/approvals", { status: view === "pending" ? "pending" : undefined }),
  });
  const items = useMemo(() => q.data ?? [], [q.data]);
  // With no request in the address the first one shows, and stays: a new arrival must not take its place under a finger.
  const [held, setHeld] = useState<string | null>(null);
  const shownId = approvalId ?? held;
  if (!shownId && items.length) setHeld(items[0].id);
  const index = items.findIndex((a) => a.id === shownId);
  const current = items[index];
  const [settleId, setSettleId] = useState<string | null>(null);
  const list = useRef<HTMLUListElement>(null);

  const go = (id: string | null, replace: boolean) => {
    setHeld(id);
    navigate({ pathname: id ? `/approvals/${id}` : "/approvals", search: params.toString() }, { replace });
  };
  const open = (a: Approval) => {
    setSettleId(null);
    go(a.id, !!approvalId);
  };

  useEffect(() => {
    document.title = "Approvals · Oryn OS";
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isPageKey(e)) return;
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
    const next = items[index + 1] ?? items[index - 1] ?? null;
    setSettleId(next?.id ?? null);
    go(next?.id ?? null, true);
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
              { value: "pending", label: view === "pending" && q.data ? `Waiting ${items.length}` : "Waiting" },
              { value: "all", label: "History" },
            ]}
          />
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto py-1.5">
          <ErrorNote error={q.error} />
          {q.isLoading ? (
            <div className="space-y-2 px-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-[72px]" />
              ))}
            </div>
          ) : items.length ? (
            <ul ref={list} aria-label="Approval requests" className="space-y-px">
              {items.map((a) => {
                const on = a.id === current?.id;
                const amount = headline(a);
                const kind = kindOf(a);
                const Icon = KIND_ICON[kind];
                return (
                  <li key={a.id}>
                    <button
                      type="button"
                      data-request={a.id}
                      onClick={() => open(a)}
                      aria-current={on ? "true" : undefined}
                      className={cx("mx-2 block w-[calc(100%-16px)] cursor-default rounded-lg px-3 py-2.5 text-left select-none", on ? "bg-select text-white" : "hover:bg-fill")}
                    >
                      <span className="flex items-baseline gap-2">
                        <span className={cx("h-2 w-2 shrink-0 translate-y-[-1px] rounded-full", a.status === "pending" ? "bg-hold" : a.status === "approved" ? "bg-clear" : "bg-idle")} aria-hidden />
                        <span className="min-w-0 flex-1 truncate text-[13px] font-semibold">{a.description}</span>
                        {amount && <span className={cx("shrink-0 font-figure text-[13px]", on ? "text-white" : "text-ink")}>{amount}</span>}
                      </span>
                      <span className={cx("mt-0.5 flex items-center gap-2 pl-4 text-[12px]", on ? "text-white/80" : "text-ink-3")}>
                        <span className="flex shrink-0 items-center gap-1" title={KIND_LABEL[kind]}>
                          <Icon size={11} aria-hidden />
                          <span className="sr-only">{KIND_LABEL[kind]}</span>
                        </span>
                        <span className="min-w-0 flex-1 truncate">{a.run_title}</span>
                        <span className="shrink-0">{ago(a.requested_at)}</span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : (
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
          onBack={() => navigate({ pathname: "/approvals", search: params.toString() })}
          className={approvalId ? undefined : "hidden lg:flex"}
        />
      ) : (
        <div className={cx(PANE, "hidden min-w-0 flex-1 lg:flex")}>
          <Toolbar />
          <div className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
            <span className="flex h-14 w-14 items-center justify-center rounded-2xl bg-clear/12 text-clear">
              <CheckCircle2 size={28} strokeWidth={1.7} />
            </span>
            <p className="text-[15px] font-semibold">Nothing waiting on you</p>
            <p className="max-w-[34ch] text-[13px] text-ink-3">
              Agents pause here before risky actions, when they have a question, when a step fails or when they run out of budget. Nothing
              happens until a person decides.
            </p>
          </div>
        </div>
      )}
    </>
  );
}
