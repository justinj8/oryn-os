import { Plus, Trash2, X } from "lucide-react";
import { useState } from "react";
import { useAgents } from "@/components/agents/form";
import { ModelSelect } from "@/components/models/ModelSelect";
import { Button } from "@/components/ui";
import { deleteStep, END, insertAfter, nextOf, renameStep, STEP_ID, updateStep, type Step, type StepType } from "./edit";
import type { Definition } from "./WorkflowGraph";

const TYPE_LABEL: Record<StepType, string> = {
  agent: "An agent does something",
  condition: "A yes/no check",
  approval: "A person approves",
  wait: "Wait",
  notify: "Send an email or text",
  parallel: "Agents in parallel",
};
const ROLES = [
  ["operator", "an operator"],
  ["admin", "an admin"],
  ["owner", "the owner"],
] as const;
const UNITS = [
  [60, "minutes"],
  [3600, "hours"],
  [86400, "days"],
] as const;

type Failure = { then?: "stop" | "ask" | "skip" | "goto"; retries?: number; goto?: string | null; ask_role?: string };

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="font-medium">{label}</span>
      {hint && <span className="ml-2 text-ink-3">{hint}</span>}
      <span className="mt-1 block">{children}</span>
    </label>
  );
}

/** Where to go: another step, the end, or (for plain steps) simply the next one in order. */
function Target({ label, value, onChange, steps, self, allowDefault }: { label: string; value: string | null | undefined; onChange: (v: string | null) => void; steps: Step[]; self: string; allowDefault?: string }) {
  return (
    <Field label={label}>
      <select className="field w-full" value={value ?? ""} onChange={(e) => onChange(e.target.value || null)}>
        {allowDefault && <option value="">{allowDefault}</option>}
        {steps
          .filter((s) => s.id !== self)
          .map((s) => (
            <option key={s.id} value={s.id}>
              {s.id}
            </option>
          ))}
        <option value={END}>The end</option>
      </select>
    </Field>
  );
}

function FailureFields({ step, steps, set }: { step: Step; steps: Step[]; set: (p: Partial<Step>) => void }) {
  const p = (step.on_failure ?? null) as Failure | null;
  const update = (patch: Partial<Failure>) => {
    const next = { then: "stop", retries: 0, goto: null, ask_role: "operator", ...(p ?? {}), ...patch } as Failure;
    if (next.then !== "goto") next.goto = null;
    set({ on_failure: next as Step["on_failure"] });
  };
  return (
    <fieldset className="space-y-2 rounded-lg border border-line p-3">
      <legend className="px-1 text-sm font-medium">If it fails</legend>
      <select
        aria-label="If it fails"
        className="field w-full"
        value={p ? p.then : ""}
        onChange={(e) => (e.target.value ? update({ then: e.target.value as Failure["then"], goto: e.target.value === "goto" ? (steps.find((s) => s.id !== step.id)?.id ?? END) : null }) : set({ on_failure: null }))}
      >
        <option value="">Do what the workflow does by default</option>
        <option value="stop">Stop the run</option>
        <option value="ask">Ask a person: retry, skip or stop</option>
        <option value="skip">Skip it and carry on</option>
        <option value="goto">Go to another step</option>
      </select>
      {p && (
        <div className="grid gap-2 sm:grid-cols-2">
          <Field label="Try again first">
            <select className="field w-full" value={p.retries ?? 0} onChange={(e) => update({ retries: Number(e.target.value) })}>
              {[0, 1, 2, 3].map((n) => (
                <option key={n} value={n}>
                  {n === 0 ? "No" : n === 1 ? "Once" : `${n} times`}
                </option>
              ))}
            </select>
          </Field>
          {p.then === "ask" && (
            <Field label="Ask">
              <select className="field w-full" value={p.ask_role ?? "operator"} onChange={(e) => update({ ask_role: e.target.value })}>
                {ROLES.map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            </Field>
          )}
          {p.then === "goto" && <Target label="Go to" value={p.goto} onChange={(v) => update({ goto: v ?? END })} steps={steps} self={step.id} />}
        </div>
      )}
    </fieldset>
  );
}

/** Change one step of the workflow: what it does, where it goes next, and what happens if it fails. */
export function StepEditor({ definition, stepId, onChange, onSelect, onClose }: { definition: Definition; stepId: string; onChange: (d: Definition) => void; onSelect: (id: string | null) => void; onClose: () => void }) {
  const agents = useAgents();
  const keys = agents.data?.map((a) => a.key) ?? [];
  const step = definition.steps.find((s) => s.id === stepId);
  const [id, setId] = useState(stepId);
  const [problem, setProblem] = useState<string | null>(null);
  const [adding, setAdding] = useState<StepType>("agent");
  if (!step) return null;
  const type = step.type as StepType;
  const set = (patch: Partial<Step>) => onChange(updateStep(definition, step.id, patch));
  const attempt = (fn: () => void) => {
    try {
      setProblem(null);
      fn();
    } catch (e) {
      setProblem((e as Error).message);
    }
  };
  const agentSelect = (value: unknown, onPick: (v: string) => void, label = "Agent") => (
    <Field label={label}>
      <select className="field w-full" value={String(value ?? "")} onChange={(e) => onPick(e.target.value)}>
        {!keys.includes(String(value)) && <option value={String(value ?? "")}>{String(value ?? "")} (no such agent)</option>}
        {agents.data?.map((a) => (
          <option key={a.key} value={a.key}>
            {a.name}
            {a.enabled ? "" : " (turned off)"}
          </option>
        ))}
      </select>
    </Field>
  );
  const seconds = Number(step.seconds ?? 3600);
  const unit = [...UNITS].reverse().find(([s]) => seconds % s === 0)?.[0] ?? 60;
  const branches = (step.branches as Step[] | undefined) ?? [];
  return (
    <section aria-label={`Edit step ${step.id}`} className="mt-4 space-y-4 rounded-xl border border-accent/40 bg-accent-soft/20 p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-[12px] font-medium tracking-wide text-ink-3 uppercase">{TYPE_LABEL[type] ?? type}</p>
          <p className="text-sm text-ink-2">Changes show on the diagram right away and are checked as you go. Nothing is saved until you save the workflow.</p>
        </div>
        <button type="button" className="text-ink-3 hover:text-ink" aria-label="Close the step editor" onClick={onClose}>
          <X size={16} />
        </button>
      </div>

      <Field label="Step id" hint="Links to it are renamed too">
        <input
          className="field w-full font-mono"
          value={id}
          aria-invalid={!STEP_ID.test(id)}
          onChange={(e) => setId(e.target.value)}
          onBlur={() => {
            if (id !== step.id)
              attempt(() => {
                onChange(renameStep(definition, step.id, id));
                onSelect(id);
              });
          }}
        />
      </Field>

      {type === "agent" && (
        <>
          {agentSelect(step.role, (role) => set({ role }))}
          <Field label="Goal">
            <textarea rows={3} className="field w-full" value={String(step.goal ?? "")} onChange={(e) => set({ goal: e.target.value })} />
          </Field>
          <Field label="Model" hint="Its fallbacks still apply">
            <ModelSelect value={(step.model as string | null) ?? null} emptyLabel="The agent's own model" onChange={(m) => set({ model: m })} />
          </Field>
        </>
      )}

      {type === "condition" && (
        <>
          <Field label="If" hint="e.g. blackboard.qualified == true and trigger.budget_usd > 5000">
            <input className="field w-full font-mono text-[13px]" value={String(step.if ?? "")} onChange={(e) => set({ if: e.target.value })} />
          </Field>
          <div className="grid gap-2 sm:grid-cols-2">
            <Target label="Then (yes)" value={step.then} onChange={(v) => set({ then: v ?? END })} steps={definition.steps} self={step.id} />
            <Target label="Otherwise (no)" value={step.else} onChange={(v) => set({ else: v ?? END })} steps={definition.steps} self={step.id} />
          </div>
        </>
      )}

      {type === "approval" && (
        <>
          <Field label="What they approve">
            <input className="field w-full" value={String(step.description ?? "")} onChange={(e) => set({ description: e.target.value })} />
          </Field>
          <Field label="Who can approve">
            <select className="field w-full" value={String(step.min_role ?? "operator")} onChange={(e) => set({ min_role: e.target.value })}>
              {ROLES.map(([v, l]) => (
                <option key={v} value={v}>
                  {l} or above
                </option>
              ))}
            </select>
          </Field>
        </>
      )}

      {type === "wait" && (
        <div className="grid grid-cols-2 gap-2">
          <Field label="Wait for">
            <input type="number" min={1} className="field w-full" value={seconds / unit} onChange={(e) => set({ seconds: Math.max(1, Math.round(Number(e.target.value) || 1)) * unit })} />
          </Field>
          <Field label="Unit">
            <select className="field w-full" value={unit} onChange={(e) => set({ seconds: (seconds / unit) * Number(e.target.value) })}>
              {UNITS.map(([s, l]) => (
                <option key={s} value={s}>
                  {l}
                </option>
              ))}
            </select>
          </Field>
        </div>
      )}

      {type === "notify" && (
        <>
          <Field label="Send">
            <select className="field w-full" value={String(step.channel ?? "email")} onChange={(e) => set({ channel: e.target.value })}>
              <option value="email">An email</option>
              <option value="sms">A text</option>
            </select>
          </Field>
          <Field label="Template">
            <input className="field w-full" value={String(step.template ?? "")} onChange={(e) => set({ template: e.target.value })} />
          </Field>
          <Field label="To" hint="Leave empty to reply to whoever the event is about">
            <input className="field w-full" value={String(step.to ?? "")} onChange={(e) => set({ to: e.target.value || null })} />
          </Field>
        </>
      )}

      {type === "parallel" && (
        <fieldset className="space-y-3">
          <legend className="text-sm font-medium">Agents that work at the same time</legend>
          {branches.map((b, i) => (
            <div key={b.id} className="space-y-2 rounded-lg border border-line p-3">
              <div className="flex items-center justify-between">
                <span className="font-mono text-[12.5px] text-ink-3">{b.id}</span>
                {branches.length > 2 && (
                  <button type="button" className="text-ink-3 hover:text-fail" aria-label={`Remove ${b.id}`} onClick={() => set({ branches: branches.filter((_, j) => j !== i) })}>
                    <Trash2 size={14} />
                  </button>
                )}
              </div>
              {agentSelect(b.role, (role) => set({ branches: branches.map((x, j) => (j === i ? { ...x, role } : x)) }), `Agent ${i + 1}`)}
              <Field label={`Goal ${i + 1}`}>
                <input className="field w-full" value={String(b.goal ?? "")} onChange={(e) => set({ branches: branches.map((x, j) => (j === i ? { ...x, goal: e.target.value } : x)) })} />
              </Field>
            </div>
          ))}
          {branches.length < 5 && (
            <Button
              size="sm"
              onClick={() => {
                const role = keys[0] ?? "sales";
                const taken = new Set([...definition.steps.map((s) => s.id), ...branches.map((b) => b.id)]);
                let bid = `${role}_${branches.length + 1}`;
                for (let n = 2; taken.has(bid); n++) bid = `${role}_${branches.length + n}`;
                set({ branches: [...branches, { id: bid, type: "agent", role, goal: "Describe what it should do" }] });
              }}
            >
              <Plus size={14} aria-hidden /> Add an agent
            </Button>
          )}
        </fieldset>
      )}

      {type !== "condition" && (
        <Target
          label="Then go to"
          value={step.next}
          onChange={(v) => set({ next: v })}
          steps={definition.steps}
          self={step.id}
          allowDefault={`The next step in order (${nextOf({ ...definition, steps: definition.steps.map((s) => (s.id === step.id ? { ...s, next: null } : s)) }, step.id)})`}
        />
      )}

      {(type === "agent" || type === "notify" || type === "parallel") && <FailureFields step={step} steps={definition.steps} set={set} />}

      {problem && (
        <p role="alert" className="text-sm text-fail">
          {problem}
        </p>
      )}

      <div className="flex flex-wrap items-end gap-2 border-t border-line pt-3">
        {type !== "condition" && (
          <>
            <label className="text-sm">
              <span className="sr-only">Type of step to add</span>
              <select className="field" value={adding} onChange={(e) => setAdding(e.target.value as StepType)}>
                {(Object.keys(TYPE_LABEL) as StepType[]).map((t) => (
                  <option key={t} value={t}>
                    {TYPE_LABEL[t]}
                  </option>
                ))}
              </select>
            </label>
            <Button onClick={() => attempt(() => {
              const r = insertAfter(definition, step.id, adding, keys);
              onChange(r.definition);
              onSelect(r.id);
            })}>
              <Plus size={14} aria-hidden /> Add after this step
            </Button>
          </>
        )}
        <Button variant="danger" className="ml-auto" onClick={() => attempt(() => {
          onChange(deleteStep(definition, step.id));
          onSelect(null);
        })}>
          <Trash2 size={14} aria-hidden /> Delete step
        </Button>
      </div>
    </section>
  );
}
