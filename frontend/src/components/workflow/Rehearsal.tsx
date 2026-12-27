import { useMutation, useQuery } from "@tanstack/react-query";
import { Check, CircleDashed, Loader, Mail, MessageSquare, Minus, TriangleAlert, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, DEMO, type S } from "@/api/client";
import { Button, cx, ErrorNote, Segmented, Skeleton } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { ago, cost } from "@/lib/format";
import { type Example, type ExampleField, fieldsOf, parseExample, valueAt, withValue } from "./example";
import { Field } from "./Field";
import { isScheduled } from "./Timetable";
import type { Definition } from "./WorkflowGraph";

type Result = S["RehearsalOut"];
type Step = S["RehearsalStep"];
type Answer = Result["if_asked"];

/** Runs the whole workflow on an example, saved or not, and says what every step would have done. Reaches nobody. */
export function Rehearsal({ definition, workflowId, unsaved, onClose }: { definition: Definition; workflowId?: string; unsaved: boolean; onClose: () => void }) {
  const box = useRef<HTMLElement>(null);
  const toast = useToast();
  const [changed, setChanged] = useState<Example | null>(null); // null: the invented example as it came
  const [raw, setRaw] = useState<string | null>(null); // null: the form
  const [picked, setPicked] = useState("");
  const [answer, setAnswer] = useState<Answer>("approve");
  const [going, setGoing] = useState<{ runId: string; of: string } | null>(null);
  useEffect(() => {
    box.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }); // may answer with a promise, so not returned
  }, []);

  const made = useQuery({
    queryKey: ["rehearsal-example", JSON.stringify([definition.trigger, definition.steps])],
    queryFn: () => api.post<S["ExampleOut"]>("/api/workflows/rehearse/example", { definition }),
    enabled: !DEMO,
    staleTime: Infinity, // it's only a starting point: don't change it under somebody's hands
    placeholderData: (previous) => previous,
  });
  const example = changed ?? made.data?.example ?? {};
  const typed = raw === null ? example : parseExample(raw);
  const start = useMutation({
    mutationFn: () => {
      const body = { example: typed, if_asked: answer };
      return unsaved
        ? api.post<S["RehearsalStarted"]>("/api/workflows/rehearse", { ...body, definition, workflow_id: workflowId ?? null })
        : api.post<S["RehearsalStarted"]>(`/api/workflows/${workflowId}/rehearse`, body);
    },
    onSuccess: (r) => setGoing({ runId: r.run_id, of: JSON.stringify(definition) }),
  });
  const result = useQuery({
    queryKey: ["rehearsal", going?.runId],
    queryFn: () => api.get<Result>(`/api/workflows/rehearsals/${going!.runId}`),
    enabled: !!going,
    refetchInterval: (q) => (q.state.data?.ended_at ? false : 1000),
  });
  const stop = useMutation({
    mutationFn: () => api.post(`/api/runs/${going!.runId}/cancel`),
    onError: (e) => toast((e as Error).message, "error"),
  });
  const running = !!going && !result.data?.ended_at;
  const event = made.data?.past_events.find((e) => e.id === picked);
  const limit = (definition.policies as { limits?: { max_cost_usd?: number } } | undefined)?.limits?.max_cost_usd;
  const pick = (id: string) => {
    setPicked(id);
    setChanged(made.data?.past_events.find((e) => e.id === id)?.payload ?? null);
    if (raw !== null) setRaw(JSON.stringify(made.data?.past_events.find((e) => e.id === id)?.payload ?? made.data?.example ?? {}, null, 2));
  };

  return (
    <section ref={box} aria-label="Rehearse this workflow" className="card mb-4 scroll-mt-20">
      <div className="flex items-start justify-between gap-3 px-5 pt-4 pb-1">
        <div>
          <h2 className="text-[14px] font-semibold tracking-[-0.01em]">Rehearse this workflow</h2>
          <p className="mt-0.5 text-[13px] text-ink-3">It reads your real data and decides for real, but it can't send, book, charge, save or ask anyone anything.</p>
        </div>
        <button onClick={onClose} aria-label="Close the rehearsal" className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-sunk text-ink-3 hover:text-ink">
          <X size={14} strokeWidth={2.5} aria-hidden />
        </button>
      </div>
      {DEMO ? (
        <p className="p-5 pt-3 text-sm text-ink-3">Rehearsals need the real system; this hosted demo replays a recording.</p>
      ) : (
        <div className="grid grid-cols-[minmax(0,1fr)] gap-6 p-5 pt-3 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
          <div>
            {made.error ? (
              <ErrorNote error={made.error} what="The example" onRetry={made.refetch} />
            ) : !made.data ? (
              <Skeleton className="h-48" />
            ) : (
              <>
                {made.data.past_events.length > 0 && (
                  <Field label="Start from">
                    <select className="field w-full" value={picked} onChange={(e) => pick(e.target.value)}>
                      <option value="">An invented example</option>
                      {made.data.past_events.map((e) => (
                        <option key={e.id} value={e.id}>
                          {e.label}, {ago(e.received_at)}
                        </option>
                      ))}
                    </select>
                  </Field>
                )}
                {event && <p className="mt-1.5 text-[12.5px] text-ink-3">These are real details from a past event. {event.label} still won't hear from this.</p>}
                <div className="mt-3">
                  {raw === null ? (
                    <Form example={example} fields={fieldsOf(example, made.data.fields)} definition={definition} onChange={setChanged} />
                  ) : (
                    <label className="block text-sm">
                      <span className="font-medium">The example as JSON</span>
                      <textarea
                        rows={10}
                        className="mt-1 w-full field font-mono text-[12.5px]"
                        value={raw}
                        aria-invalid={typed === null}
                        onChange={(e) => {
                          setRaw(e.target.value);
                          const v = parseExample(e.target.value);
                          if (v) setChanged(v);
                        }}
                      />
                      {typed === null && <span className="mt-1 block text-[12.5px] text-fail">That isn't a JSON object yet.</span>}
                    </label>
                  )}
                  <button
                    className="mt-2 text-[13px] text-accent hover:underline disabled:text-ink-3 disabled:no-underline"
                    disabled={typed === null}
                    onClick={() => setRaw(raw === null ? JSON.stringify(example, null, 2) : null)}
                  >
                    {raw === null ? "Edit as JSON" : "Back to the form"}
                  </button>
                </div>
                <div className="mt-4">
                  <p className="mb-1 text-sm font-medium">When it would ask a person</p>
                  <Segmented<Answer>
                    label="When it would ask a person"
                    value={answer}
                    onChange={setAnswer}
                    options={[
                      { value: "approve", label: "Approve everything" },
                      { value: "decline", label: "Decline everything" },
                    ]}
                  />
                </div>
                <div className="mt-4 flex flex-wrap items-center gap-2">
                  <Button variant="primary" onClick={() => start.mutate()} disabled={typed === null || start.isPending || running}>
                    {start.isPending ? "Starting…" : going && !running ? "Rehearse again" : "Start the rehearsal"}
                  </Button>
                  {running && (
                    <Button variant="ghost" onClick={() => stop.mutate()} disabled={stop.isPending || stop.isSuccess}>
                      Stop
                    </Button>
                  )}
                </div>
                <p className="mt-2 text-[12.5px] text-ink-3">
                  The agents think with their own models, so it costs about what a real run would
                  {limit ? `, and stops at this workflow's $${limit} limit` : ""}.
                </p>
                <ErrorNote error={start.error} />
              </>
            )}
          </div>
          <div aria-live="polite" className="min-w-0 border-line max-lg:border-t max-lg:pt-5 lg:border-l lg:pl-6">
            {result.data ? (
              <Reading result={result.data} outdated={going!.of !== JSON.stringify(definition)} />
            ) : result.error ? (
              <ErrorNote error={result.error} what="The rehearsal" onRetry={result.refetch} />
            ) : going ? (
              <Skeleton className="h-48" />
            ) : (
              <p className="text-sm text-ink-3">What each step would have done shows up here, as it happens.</p>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

function Form({ example, fields, definition, onChange }: { example: Example; fields: ExampleField[]; definition: Definition; onChange: (e: Example) => void }) {
  if (!fields.length)
    return (
      <p className="text-sm text-ink-3">
        {isScheduled(definition.trigger.event)
          ? "It starts on its days and times, so nothing comes in with it and there's nothing to fill in."
          : `Nothing is known yet about what comes in with ${definition.trigger.event}. If the steps use something from it, add it as JSON.`}
      </p>
    );
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-2">
      {fields.map((f) => {
        const value = valueAt(example, f.path);
        const set = (v: unknown) => onChange(withValue(example, f.path, v));
        const text = value === undefined || value === null ? "" : String(value);
        return (
          <label key={f.path} className={cx("block text-sm", f.kind === "long_text" && "sm:col-span-2")}>
            <span className="font-medium">{f.label}</span>
            {f.kind === "yes_no" ? (
              <select className="mt-1 w-full field" value={value === true ? "yes" : value === false ? "no" : ""} onChange={(e) => set(e.target.value ? e.target.value === "yes" : undefined)}>
                <option value="">Not said</option>
                <option value="yes">Yes</option>
                <option value="no">No</option>
              </select>
            ) : f.kind === "long_text" ? (
              <textarea rows={3} className="mt-1 w-full field" value={text} onChange={(e) => set(e.target.value)} />
            ) : (
              <input
                className="mt-1 w-full field"
                type={f.kind === "number" ? "number" : "text"}
                step={f.kind === "number" ? "any" : undefined}
                value={text}
                onChange={(e) => set(f.kind === "number" && e.target.value ? Number(e.target.value) : e.target.value)}
              />
            )}
            {f.hint && <span className="mt-1 block text-[12.5px] text-ink-3">{f.hint}</span>}
          </label>
        );
      })}
    </div>
  );
}

/** Problems first, then every step, then what this can't tell you. */
function Reading({ result: r, outdated }: { result: Result; outdated: boolean }) {
  const titles = new Map(r.steps.map((s) => [s.id, s.title]));
  const n = r.problems.length;
  return (
    <>
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <p className="text-[15px] font-semibold tracking-[-0.01em]">{r.ended_at ? r.ending : "Rehearsing…"}</p>
        <p className="text-[13px] text-ink-3">
          {Number(r.cost_usd) > 0 && `${r.simulated_cost ? "Would cost about" : "Cost"} ${cost(r.cost_usd)} · `}
          <Link className="text-accent hover:underline" to={`/runs/${r.run_id}`}>
            Open the full trace
          </Link>
        </p>
      </div>
      {outdated && <p className="mt-1 text-[13px] text-hold">The workflow has changed since this rehearsal.</p>}
      {n > 0 && (
        <div className="mt-3 rounded-xl bg-hold/10 px-3.5 py-3 text-sm">
          <p className="flex items-center gap-2 font-medium">
            <TriangleAlert size={15} className="shrink-0 text-hold" aria-hidden />
            {n === 1 ? "1 thing to look at" : `${n} things to look at`}
          </p>
          <ul className="mt-1.5 space-y-1.5">
            {r.problems.map((p, i) => (
              <li key={i} className="break-words">
                {p.step_id && <span className="block text-[12.5px] text-ink-2">{titles.get(p.step_id) ?? p.step_id}</span>}
                {p.text}
              </li>
            ))}
          </ul>
        </div>
      )}
      <ol className="mt-4 space-y-4">
        {r.steps.map((s) => (
          <StepReading key={s.id} step={s} />
        ))}
      </ol>
      {r.ended_at && r.cannot_tell.length > 0 && (
        <div className="mt-5 border-t border-line pt-3 text-[13px] text-ink-2">
          <p className="font-medium text-ink">What a rehearsal can't tell you</p>
          <ul className="mt-1 list-disc space-y-1 pl-4 marker:text-ink-3">
            {r.cannot_tell.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}

const MARK: Record<Step["status"], { icon: typeof Check; tone: string; says: string }> = {
  done: { icon: Check, tone: "text-clear", says: "Done" },
  problem: { icon: TriangleAlert, tone: "text-hold", says: "Has a problem" },
  running: { icon: Loader, tone: "text-accent motion-safe:animate-spin", says: "Happening now" },
  waiting: { icon: CircleDashed, tone: "text-ink-3", says: "Still to come" },
  not_reached: { icon: Minus, tone: "text-ink-3", says: "Not reached" },
};

function StepReading({ step: s }: { step: Step }) {
  const { icon: Icon, tone, says } = MARK[s.status];
  const quiet = s.status === "waiting" || s.status === "not_reached";
  const several = new Set(s.lines.map((x) => x.who).filter(Boolean)).size > 1;
  return (
    <li className="flex gap-2.5 text-sm">
      <Icon size={15} className={cx("mt-0.5 shrink-0", tone)} aria-hidden />
      <div className="min-w-0 flex-1">
        <p className={cx("break-words", quiet ? "text-ink-3" : "font-medium")}>
          {s.title}
          {quiet ? <span className="ml-2 text-[12.5px] font-normal">{says}</span> : <span className="sr-only"> ({says})</span>}
        </p>
        {s.lines.length > 0 && (
          <ul className="mt-1 space-y-1.5">
            {s.lines.map((x, i) => (
              <li key={i} className={cx("break-words", x.problem ? "text-hold" : x.would ? "text-ink" : "text-ink-2")}>
                {several && x.who && x.who !== s.lines[i - 1]?.who && <span className="block pt-1 text-[12px] font-semibold text-ink-3">{x.who}</span>}
                {x.text}
                {x.message && <Message message={x.message} />}
              </li>
            ))}
          </ul>
        )}
      </div>
    </li>
  );
}

function Message({ message: m }: { message: S["RehearsalMessage"] }) {
  const Icon = m.channel === "email" ? Mail : MessageSquare;
  return (
    <blockquote className="mt-1.5 rounded-xl bg-group px-3.5 py-2.5 text-[13px] text-ink shadow-[inset_0_0_0_0.5px_var(--line)]">
      <p className="flex items-start gap-1.5 text-[12px] text-ink-3">
        <Icon size={13} className="mt-0.5 shrink-0" aria-hidden />
        <span className="min-w-0 break-words">To {m.to.join(", ")}</span>
      </p>
      {m.subject && <p className="mt-1 font-medium">{m.subject}</p>}
      <p className="mt-0.5 whitespace-pre-wrap break-words">{m.body}</p>
    </blockquote>
  );
}
