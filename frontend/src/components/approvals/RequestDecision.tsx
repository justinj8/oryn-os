import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Brain,
  Check,
  ChevronLeft,
  ChevronRight,
  Clock,
  Gauge,
  Lock,
  MessageCircle,
  MessageCircleQuestionMark,
  OctagonX,
  Pencil,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  SkipForward,
  TriangleAlert,
  X,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { TeachLesson } from "@/components/agents/TeachLesson";
import { CustomerChat } from "@/components/approvals/CustomerChat";
import { RequestFacts } from "@/components/approvals/RequestFacts";
import { Button, cx, Kbd, PANE, Tag, Toolbar } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { useDecisionDraft } from "@/lib/drafts";
import { ago, humanize, moment } from "@/lib/format";
import { isPageKey } from "@/lib/keys";
import {
  canDecide,
  changedFields,
  coerceEdits,
  decidedWords,
  dueWords,
  headline,
  KIND_LABEL,
  kindOf,
  outcome,
  tooLate,
  unfinishedFields,
  whyBlocked,
  type Request,
  type RequestKind,
} from "@/lib/requests";

export const KIND_ICON: Record<RequestKind, LucideIcon> = {
  action: ShieldAlert,
  gate: ShieldCheck,
  question: MessageCircleQuestionMark,
  failure: TriangleAlert,
  budget: Gauge,
  customer: MessageCircle,
};

type Body = { approved: boolean; comment?: string | null; answer?: string; choice?: string; edited_args?: Record<string, unknown> };

const TOAST: Record<RequestKind, (b: Body, res: Request) => string> = {
  customer: (b, res) => (b.choice === "hand_back" ? `Handed back to ${res.agent_name ?? "the agent"}.` : "Closed. If they write again, an agent answers."),
  action: (b, res) =>
    res.status !== "approved" ? "Rejected — the agent will continue without it." : b.edited_args ? "Approved with your changes — the agent is continuing." : "Approved — the agent is continuing.",
  gate: (_b, res) => (res.status === "approved" ? "Approved — the run is continuing." : "Rejected — the run stops here."),
  question: (b) => (b.approved ? "Answer sent — the agent is continuing." : "Dismissed — the agent will use its own judgment."),
  failure: (b) => ({ retry: "Retrying the step.", skip: "Skipped — the run is moving on." }[b.choice ?? ""] ?? "Stopped the run."),
  budget: (b) => (b.approved ? "Allowed — the agent is continuing." : "Stopped the run."),
};

type ArgEditorProps = { a: Request; drafts: Record<string, string>; unfinished: string[]; setDrafts: (d: Record<string, string>) => void };

function ArgEditor({ a, drafts, unfinished, setDrafts }: ArgEditorProps) {
  const args = (a.action_args ?? {}) as Record<string, unknown>;
  const editable = a.editable_fields ?? [];
  const locked = Object.keys(args).filter((k) => !editable.includes(k));
  return (
    <div className="mt-4 rounded-xl bg-group p-4 shadow-[inset_0_0_0_0.5px_var(--line)]">
      <p className="text-[11.5px] font-semibold text-ink-3">Change before approving</p>
      <div className="mt-2 grid gap-3 sm:grid-cols-2">
        {editable.map((k) => {
          const was = args[k];
          const id = `edit-${a.id}-${k}`;
          const missing = unfinished.includes(k);
          return (
            <label key={k} htmlFor={id} className="block text-[12.5px] text-ink-2">
              {humanize(k)}
              <input
                id={id}
                className="field mt-1 w-full"
                type={typeof was === "number" ? "number" : "text"}
                step="any"
                value={drafts[k] ?? String(was ?? "")}
                onChange={(e) => setDrafts({ ...drafts, [k]: e.target.value })}
                aria-invalid={missing || undefined}
                aria-describedby={missing ? `${id}-missing` : undefined}
              />
              {missing && (
                <span id={`${id}-missing`} className="mt-1 block text-fail">
                  Enter a number.
                </span>
              )}
            </label>
          );
        })}
      </div>
      {locked.length > 0 && (
        <p className="mt-3 flex items-center gap-1.5 text-[12px] text-ink-3">
          <Lock size={12} aria-hidden /> Stays the same: {locked.map(humanize).join(", ")}. Edits can't point the action at a different record or recipient.
        </p>
      )}
    </div>
  );
}

/** What became of a request: who decided, what they said, and the way on to the next one. */
function Decided({ a, late, onNext }: { a: Request; late: boolean; onNext?: () => void }) {
  const words = decidedWords(a);
  const yes = a.status === "approved";
  const said = outcome(a);
  return (
    <div className="mt-5 flex flex-wrap items-center gap-3 rounded-xl bg-fill px-4 py-3">
      <span className={cx("flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-white", yes ? "bg-clear" : "bg-ink-3")} aria-hidden>
        {yes ? <Check size={14} strokeWidth={2.5} /> : <X size={14} strokeWidth={2.5} />}
      </span>
      <div className="min-w-48 flex-1 text-[13px]">
        <p className="font-medium text-ink">
          {late && a.decided_by ? `Already ${words.charAt(0).toLowerCase()}${words.slice(1)}` : words}
          {a.decided_at && <span className="font-normal text-ink-3"> · {moment(a.decided_at)}</span>}
        </p>
        {said && <p className="mt-0.5 break-words text-ink-2">{said}</p>}
        {a.comment && a.decided_by && <p className="mt-0.5 break-words text-ink-2">“{a.comment}”</p>}
      </div>
      {onNext && (
        <Button size="sm" variant="primary" onClick={onNext}>
          Next request <ChevronRight size={13} aria-hidden />
        </Button>
      )}
    </div>
  );
}

/** A decision fixes this one case; a lesson fixes the next ones. Starts from what the person already wrote. */
function Teach({ a, suggestion }: { a: Request; suggestion: string }) {
  const { can } = useAuth();
  const [open, setOpen] = useState(false);
  if (!a.agent_id || !can("operator")) return null;
  return (
    <div className="mt-6 border-t border-line/70 pt-4">
      {open ? (
        <TeachLesson agentId={a.agent_id} runId={a.run_id} suggestion={suggestion} onDone={() => setOpen(false)} />
      ) : (
        <Button size="sm" onClick={() => setOpen(true)}>
          <Brain size={13} aria-hidden /> Teach {a.agent_name ?? "the agent"} for next time
        </Button>
      )}
    </div>
  );
}

/** How long a request that just took another's place ignores presses, so a double-press can't decide both. */
const SETTLE_MS = 800;

type Props = {
  a: Request;
  onDecided: (id: string) => void;
  onBack: () => void;
  /** Where to go from a request that is already decided; only while working through the waiting list. */
  onNext?: () => void;
  settle?: boolean;
  className?: string;
};

export function RequestDecision({ a, onDecided, onBack, onNext, settle = false, className }: Props) {
  const { can, tenant, user } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const kind = kindOf(a);
  const Icon = KIND_ICON[kind];
  const { draft, change, forget } = useDecisionDraft(`${user?.id}:${a.id}`);
  const { comment, answer, editing, edits } = draft;
  const [settling, setSettling] = useState(settle);
  const pane = useRef<HTMLElement>(null);
  const answerRef = useRef<HTMLTextAreaElement>(null);
  const allowed = canDecide(a, can);
  const pending = a.status === "pending";
  const args = useMemo(() => (a.action_args ?? {}) as Record<string, unknown>, [a.action_args]);
  const edited = useMemo(() => coerceEdits(args, edits), [args, edits]);
  const changes = editing ? changedFields(args, edited) : [];
  const unfinished = editing ? unfinishedFields(args, edits) : [];
  const canEdit = kind === "action" && (a.editable_fields ?? []).length > 0;

  const decide = useMutation({
    mutationFn: (b: Body) => api.post<Request>(`/api/approvals/${a.id}/decision`, b).then((res) => ({ res, b })),
    onSuccess: ({ res, b }) => {
      toast(TOAST[kind](b, res), "info", { label: kind === "customer" ? "See the run" : "Watch it finish", onClick: () => navigate(`/runs/${a.run_id}`) });
      forget();
      // Gone from the waiting list at once, so nothing offers it again while the list refetches.
      qc.setQueryData<Request[]>(["approvals", "pending", tenant?.tenant_id], (old) => old?.filter((x) => x.id !== a.id));
      for (const key of ["approvals", "runs", "metrics", "activity"]) qc.invalidateQueries({ queryKey: [key] });
      onDecided(a.id);
    },
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409) {
        toast(tooLate(e.message) ?? e.message);
        qc.invalidateQueries({ queryKey: ["approvals"] });
      } else toast((e as Error).message, "error");
    },
  });
  const note = comment.trim() || null;
  const actions = {
    approve: () => {
      if (!unfinished.length) decide.mutate({ approved: true, comment: note, ...(changes.length ? { edited_args: edited } : {}) });
    },
    reject: () => decide.mutate({ approved: false, comment: note }),
    answer: () => {
      if (!answer.trim()) return answerRef.current?.focus();
      decide.mutate({ approved: true, answer: answer.trim() });
    },
    dismiss: () => decide.mutate({ approved: false, comment: note }),
    choose: (choice: "retry" | "skip" | "stop") => decide.mutate({ approved: choice !== "stop", choice, comment: note }),
    settle: (choice: "hand_back" | "done") => decide.mutate({ approved: true, choice, comment: note }),
  };

  useEffect(() => {
    if (!settling) return;
    const t = setTimeout(() => setSettling(false), SETTLE_MS);
    return () => clearTimeout(t);
  }, [settling]);

  const off = !allowed || decide.isPending || settling;
  // A is the positive answer, R the negative one; S skips a failed step. Only for a request you can see and decide.
  // A layout effect, so the keys work from the moment the buttons do.
  useLayoutEffect(() => {
    if (!pending || kind === "customer") return; // no single key ends a customer's chat
    const onKey = (e: KeyboardEvent) => {
      if (!isPageKey(e) || e.repeat || off) return;
      if (!pane.current || getComputedStyle(pane.current).display === "none") return;
      const run = (fn: () => void) => {
        e.preventDefault();
        fn();
      };
      if (e.key === "a") run(kind === "question" ? actions.answer : kind === "failure" ? () => actions.choose("retry") : actions.approve);
      if (e.key === "r") run(kind === "question" ? actions.dismiss : kind === "failure" ? () => actions.choose("stop") : actions.reject);
      if (e.key === "s" && kind === "failure") run(() => actions.choose("skip"));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const amount = headline(a);
  const due = dueWords(a);
  return (
    <section ref={pane} aria-label="Decision" className={cx(PANE, "min-w-0 flex-1", className)}>
      <Toolbar
        leading={
          <button onClick={onBack} className="-ml-1 flex items-center text-[13px] text-accent lg:hidden" aria-label="Back to requests">
            <ChevronLeft size={18} /> Approvals
          </button>
        }
      />
      <div key={a.id} className="min-h-0 flex-1 animate-[fade_180ms_ease-out] overflow-y-auto">
        <div className="mx-auto max-w-2xl px-6 pt-10 pb-12">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12.5px] text-ink-3">
            <Tag tone={kind === "failure" ? "fail" : kind === "question" ? "accent" : "hold"}>
              <Icon size={12} aria-hidden className="mr-1 inline" />
              {kind === "customer" && a.status !== "pending" ? "Customer" : KIND_LABEL[kind]}
            </Tag>
            <span className="flex items-center gap-1.5">
              <Clock size={12} aria-hidden /> Requested {ago(a.requested_at)}
            </span>
            {pending && a.escalation_level > 0 && <span className="font-medium text-hold">Escalated {a.escalation_level}×</span>}
          </div>
          <h2 className="mt-3 text-[26px] leading-tight font-semibold tracking-[-0.022em] text-balance">{a.description}</h2>
          {amount && <p className="mt-4 font-figure text-[56px] text-ink">{amount}</p>}
          {a.about && <p className="mt-2 text-[15px] text-ink-2">{a.about}</p>}
          {!pending && <Decided a={a} late={!!onNext} onNext={onNext} />}
          <RequestFacts a={a} icon={Icon} />
          {kind === "customer" && <CustomerChat a={a} allowed={allowed} draft={draft} change={change} onSettle={actions.settle} settling={off} />}

          {pending && !allowed && (
            <p className="mt-6 flex items-start gap-2.5 rounded-xl bg-fill px-4 py-3 text-[13px] text-ink-2">
              <Lock size={14} className="mt-0.5 shrink-0" aria-hidden />
              <span>
                {whyBlocked(a, can)} {due}
              </span>
            </p>
          )}
          {allowed && kind !== "customer" && (
            <div className="mt-6">
              {kind === "question" ? (
                <>
                  {(a.options ?? []).length > 0 && (
                    <div className="mb-3 flex flex-wrap gap-2" role="group" aria-label="Suggested answers">
                      {a.options.map((o) => (
                        <button
                          key={o}
                          type="button"
                          onClick={() => change({ answer: o })}
                          className={cx("rounded-full border px-3 py-1 text-[13px]", answer === o ? "border-accent bg-accent-soft text-accent" : "border-line text-ink-2 hover:border-ink-3")}
                        >
                          {o}
                        </button>
                      ))}
                    </div>
                  )}
                  <label className="text-[12px] text-ink-3" htmlFor={`ans-${a.id}`}>
                    Your answer
                  </label>
                  <textarea
                    id={`ans-${a.id}`}
                    ref={answerRef}
                    rows={3}
                    maxLength={2000}
                    placeholder="The agent reads this and carries on"
                    value={answer}
                    onChange={(e) => change({ answer: e.target.value })}
                    className="field mt-1.5 w-full resize-none"
                  />
                </>
              ) : (
                <>
                  {canEdit && editing && <ArgEditor a={a} drafts={edits} unfinished={unfinished} setDrafts={(edits) => change({ edits })} />}
                  <label className="mt-4 block text-[12px] text-ink-3" htmlFor={`c-${a.id}`}>
                    {kind === "failure" ? "Note for the agent if it retries (optional)" : "Note (optional). The agent reads it and may tell the customer."}
                  </label>
                  <textarea
                    id={`c-${a.id}`}
                    rows={2}
                    maxLength={2000}
                    placeholder={kind === "failure" ? "e.g. Use the billing contact instead" : "Why you decided"}
                    value={comment}
                    onChange={(e) => change({ comment: e.target.value })}
                    className="field mt-1.5 w-full resize-none"
                  />
                </>
              )}

              {due && <p className="mt-3 text-[12.5px] text-ink-3">{due}</p>}
              <div className="mt-4 flex flex-wrap items-center gap-2.5">
                {kind === "question" && (
                  <>
                    <Button size="lg" variant="primary" className="min-w-36" disabled={off} onClick={actions.answer}>
                      <Check size={16} aria-hidden /> Send answer
                    </Button>
                    <Button size="lg" className="min-w-28" disabled={off} onClick={actions.dismiss}>
                      Dismiss
                    </Button>
                  </>
                )}
                {kind === "failure" && (
                  <>
                    <Button size="lg" variant="primary" className="min-w-28" disabled={off} onClick={() => actions.choose("retry")}>
                      <RotateCcw size={16} aria-hidden /> Retry
                    </Button>
                    <Button size="lg" disabled={off} onClick={() => actions.choose("skip")}>
                      <SkipForward size={16} aria-hidden /> Skip step
                    </Button>
                    <Button size="lg" variant="danger" disabled={off} onClick={() => actions.choose("stop")}>
                      <OctagonX size={16} aria-hidden /> Stop run
                    </Button>
                  </>
                )}
                {(kind === "action" || kind === "gate" || kind === "budget") && (
                  <>
                    <Button size="lg" variant="primary" className="min-w-36" disabled={off || !!unfinished.length} onClick={actions.approve}>
                      <Check size={16} aria-hidden /> {kind === "budget" ? "Allow more" : changes.length ? "Approve with changes" : "Approve"}
                    </Button>
                    <Button size="lg" variant="danger" className="min-w-28" disabled={off} onClick={actions.reject}>
                      <X size={16} aria-hidden /> {kind === "budget" ? "Stop" : "Reject"}
                    </Button>
                    {canEdit && !editing && (
                      <Button size="lg" variant="ghost" disabled={off} onClick={() => change({ editing: true })}>
                        <Pencil size={15} aria-hidden /> Edit
                      </Button>
                    )}
                  </>
                )}
                <span className="ml-auto hidden items-center gap-1.5 text-[12px] text-ink-3 sm:flex">
                  {kind === "failure" ? (
                    <>
                      <Kbd>A</Kbd> retry <Kbd>S</Kbd> skip <Kbd>R</Kbd> stop
                    </>
                  ) : kind === "question" ? (
                    <>
                      <Kbd>A</Kbd> send <Kbd>R</Kbd> dismiss
                    </>
                  ) : (
                    <>
                      <Kbd>A</Kbd> approve <Kbd>R</Kbd> reject
                    </>
                  )}
                </span>
              </div>
              {kind === "question" && <p className="mt-3 text-[12.5px] text-ink-3">If you dismiss it, the agent continues with its own judgment.</p>}
              {changes.length > 0 && <p className="mt-3 text-[12.5px] text-ink-3">Your changes are checked against the approval policy again before anything runs.</p>}
            </div>
          )}
          {(allowed || !pending) && <Teach a={a} suggestion={(pending ? (kind === "question" ? answer : comment) : a.decided_by ? a.comment : null) ?? ""} />}
        </div>
      </div>
    </section>
  );
}
