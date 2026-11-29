import { useQuery } from "@tanstack/react-query";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { modelHint, ModelSelect, useModels } from "@/components/models/ModelSelect";
import { cx, Switch, Tag } from "@/components/ui";

export const AUTONOMY_SHORT: Record<string, string> = {
  suggest: "Suggests only",
  act_with_approval: "Asks before acting",
  autonomous: "Acts on its own",
};

const AUTONOMY = {
  suggest: { title: "Suggest only", body: "Every action waits for a person's approval." },
  act_with_approval: { title: "Ask before acting", body: "Reads freely, asks before changing anything." },
  autonomous: { title: "Act on its own", body: "Only high-risk or over-policy actions need approval." },
} as const;

export const BUILT_ON: Record<S["AgentRole"], string> = {
  sales: "Sales",
  support: "Support",
  scheduler: "Scheduler",
  reporting: "Reporting",
  ops: "Billing ops",
};

/** Everything a person sets on an agent, in the shape the create and update calls take. */
export type AgentFields = {
  name: string;
  key: string;
  role: S["AgentRole"];
  description: string;
  autonomy: S["Autonomy"];
  model: string;
  fallback_models: string[];
  max_tokens_per_run: number;
  max_cost_usd_per_run: string;
  allowed_tools: string[];
  system_prompt: string;
  enabled: boolean;
};

export const fieldsOf = (a: S["AgentOut"]): AgentFields => ({
  name: a.name,
  key: a.key,
  role: a.role,
  description: a.description ?? "",
  autonomy: a.autonomy,
  model: a.model,
  fallback_models: a.fallback_models ?? [],
  max_tokens_per_run: a.max_tokens_per_run,
  max_cost_usd_per_run: String(a.max_cost_usd_per_run),
  allowed_tools: a.allowed_tools,
  system_prompt: a.system_prompt,
  enabled: a.enabled,
});

/** A key like the server makes: lowercase words joined by "_", never one that's taken. */
export function keyFrom(name: string, taken: Iterable<string>): string {
  const used = new Set(taken);
  let base = name.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  if (!base || !/^[a-z]/.test(base)) base = base ? `agent_${base}` : "agent";
  base = base.slice(0, 28).replace(/_+$/, "") || "agent";
  if (base.length < 2) base = `${base}_agent`;
  let key = base;
  for (let n = 2; used.has(key); n++) key = `${base}_${n}`;
  return key;
}

export const KEY_PATTERN = /^[a-z][a-z0-9_]{1,31}$/;

export function useTools() {
  return useQuery({ queryKey: ["tools"], queryFn: () => api.get<S["ToolOut"][]>("/api/tools"), staleTime: 60_000 });
}

export function useAgents() {
  const { tenant } = useAuth();
  return useQuery({ queryKey: ["agents", tenant?.tenant_id], queryFn: () => api.get<S["AgentOut"][]>("/api/agents") });
}

function matches(pattern: string, name: string) {
  return pattern === name || (pattern.endsWith(".*") && name.startsWith(pattern.slice(0, -1)));
}

/** The agent's model and the models it falls back to, in order, if a call fails. */
function ModelPicker({ value, set, id }: { value: AgentFields; set: (p: Partial<AgentFields>) => void; id: string }) {
  const models = useModels();
  const info = models.data?.find((m) => m.id === value.model);
  const fallbacks = value.fallback_models;
  const move = (i: number, d: number) => {
    const next = [...fallbacks];
    [next[i], next[i + d]] = [next[i + d], next[i]];
    set({ fallback_models: next });
  };
  return (
    <fieldset className="space-y-2">
      <legend className="mb-1 text-sm font-medium">Model</legend>
      <ModelSelect id={`model-${id}`} value={value.model || null} emptyLabel={value.model ? undefined : "The workspace default"} onChange={(m) => set({ model: m ?? "" })} />
      {info && <p className="text-[12.5px] text-ink-3">{modelHint(info)}</p>}
      <p className="pt-1 text-[12.5px] text-ink-2">If it fails (an outage, a missing key), try these in order:</p>
      <ol className="space-y-1">
        {fallbacks.map((m, i) => (
          <li key={m} className="flex items-center gap-2 rounded-lg bg-group px-2.5 py-1.5 text-[13px] shadow-[inset_0_0_0_0.5px_var(--line)]">
            <span className="w-4 text-ink-3 tabular-nums">{i + 1}.</span>
            <span className="min-w-0 flex-1 truncate">{models.data?.find((x) => x.id === m)?.label ?? m}</span>
            <button type="button" className="text-ink-3 hover:text-ink disabled:opacity-30" aria-label={`Move ${m} up`} disabled={i === 0} onClick={() => move(i, -1)}>
              ↑
            </button>
            <button type="button" className="text-ink-3 hover:text-ink disabled:opacity-30" aria-label={`Move ${m} down`} disabled={i === fallbacks.length - 1} onClick={() => move(i, 1)}>
              ↓
            </button>
            <button type="button" className="text-ink-3 hover:text-fail" aria-label={`Remove ${m}`} onClick={() => set({ fallback_models: fallbacks.filter((x) => x !== m) })}>
              ×
            </button>
          </li>
        ))}
      </ol>
      {fallbacks.length < 5 && (
        <label className="block text-[12.5px] text-ink-3">
          <span className="sr-only">Add a fallback model</span>
          <ModelSelect value={null} emptyLabel="Add a fallback model…" exclude={[value.model, ...fallbacks]} onChange={(m) => m && set({ fallback_models: [...fallbacks, m] })} />
        </label>
      )}
    </fieldset>
  );
}

/**
 * The agent's settings. ``mode="create"`` adds the key and what it's built on (both fixed once it
 * exists); ``mode="edit"`` adds the on/off switch.
 */
export function AgentForm({
  value,
  onChange,
  tools,
  mode,
  editable = true,
  takenKeys = [],
}: {
  value: AgentFields;
  onChange: (v: AgentFields) => void;
  tools: S["ToolOut"][];
  mode: "create" | "edit";
  editable?: boolean;
  takenKeys?: string[];
}) {
  const set = (p: Partial<AgentFields>) => onChange({ ...value, ...p });
  const has = (t: string) => value.allowed_tools.some((p) => matches(p, t));
  const toggle = (t: string) =>
    set({
      allowed_tools: has(t)
        ? value.allowed_tools.flatMap((p) => (p === t ? [] : matches(p, t) ? tools.filter((x) => matches(p, x.name) && x.name !== t).map((x) => x.name) : [p]))
        : [...value.allowed_tools, t],
    });
  const groups = Object.entries(tools.reduce<Record<string, S["ToolOut"][]>>((acc, t) => ((acc[t.connector ?? "other"] ??= []).push(t), acc), {}));
  const keyProblem =
    mode === "create" && (!KEY_PATTERN.test(value.key) ? "Lowercase letters, digits and _, starting with a letter (2–32)." : takenKeys.includes(value.key) ? "Another agent already has this key." : null);
  const id = value.key || "new";
  return (
    <fieldset disabled={!editable} className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-sm">
          <span className="font-medium">Name</span>
          <input className="mt-1 w-full field" value={value.name} maxLength={200} onChange={(e) => set({ name: e.target.value })} />
        </label>
        {mode === "create" ? (
          <label className="text-sm">
            <span className="font-medium">Key</span>
            <span className="ml-2 text-ink-3">what workflows call it</span>
            <input
              className="mt-1 w-full field font-mono"
              value={value.key}
              maxLength={32}
              aria-invalid={!!keyProblem}
              aria-describedby={keyProblem ? `key-problem-${id}` : undefined}
              onChange={(e) => set({ key: e.target.value.toLowerCase() })}
            />
            {keyProblem && (
              <span id={`key-problem-${id}`} className="mt-1 block text-[12.5px] text-fail">
                {keyProblem}
              </span>
            )}
          </label>
        ) : (
          <div className="text-sm">
            <span className="font-medium">Key</span>
            <p className="mt-2 text-ink-2">
              Workflows call it <code className="rounded-md bg-sunk px-1.5 py-0.5">{value.key}</code> · built on {BUILT_ON[value.role]}
            </p>
          </div>
        )}
      </div>
      <label className="block text-sm">
        <span className="font-medium">What it's for</span>
        <span className="ml-2 text-ink-3">One line. Its teammates see this when deciding who to hand off to.</span>
        <input className="mt-1 w-full field" value={value.description} maxLength={300} onChange={(e) => set({ description: e.target.value })} />
      </label>
      {mode === "create" && (
        <label className="block text-sm">
          <span className="font-medium">Built on</span>
          <span className="ml-2 text-ink-3">How it behaves offline and the kind of work it knows. Fixed once it exists.</span>
          <select className="field mt-1 w-full" value={value.role} onChange={(e) => set({ role: e.target.value as S["AgentRole"] })}>
            {Object.entries(BUILT_ON).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
      )}
      {mode === "edit" && (
        <Switch showLabel label={value.enabled ? "On: picks up new work" : "Off: new work skips this agent"} checked={value.enabled} disabled={!editable} onChange={(enabled) => set({ enabled })} />
      )}
      <fieldset>
        <legend className="mb-2 text-sm font-medium">How much it may do alone</legend>
        <div className="grid gap-2 sm:grid-cols-3">
          {Object.entries(AUTONOMY).map(([k, v]) => {
            const on = value.autonomy === k;
            return (
              <label
                key={k}
                className={cx(
                  "flex cursor-pointer flex-col gap-1 rounded-xl border p-3.5 text-sm transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-accent",
                  on ? "border-accent bg-accent-soft/60" : "border-line hover:border-line-2",
                )}
              >
                <span className="flex items-center gap-2 font-medium">
                  <input type="radio" name={`autonomy-${id}`} checked={on} onChange={() => set({ autonomy: k as S["Autonomy"] })} className="sr-only" />
                  <span className={cx("h-3.5 w-3.5 rounded-full border-2", on ? "border-accent bg-accent shadow-[inset_0_0_0_2px_var(--panel)]" : "border-line-2")} aria-hidden />
                  {v.title}
                </span>
                <span className="text-ink-3">{v.body}</span>
              </label>
            );
          })}
        </div>
      </fieldset>
      <ModelPicker value={value} set={set} id={id} />
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-sm">
          <span className="font-medium">Token budget per run</span>
          <input type="number" className="mt-1 w-full field" value={value.max_tokens_per_run} onChange={(e) => set({ max_tokens_per_run: Number(e.target.value) })} />
        </label>
        <label className="text-sm">
          <span className="font-medium">Cost budget per run (USD)</span>
          <input type="number" step="0.05" className="mt-1 w-full field" value={value.max_cost_usd_per_run} onChange={(e) => set({ max_cost_usd_per_run: e.target.value })} />
        </label>
      </div>
      <div>
        <p className="mb-2 text-sm font-medium">Tools this agent may use</p>
        <div className="grid gap-x-6 gap-y-4 rounded-xl border border-line p-4 sm:grid-cols-2">
          {groups.map(([connector, list]) => (
            <div key={connector}>
              <p className="mb-1.5 text-[13px] font-medium text-ink-3 capitalize">{connector}</p>
              {list.map((t) => (
                <label key={t.name} className="flex cursor-pointer items-center gap-2.5 rounded-md py-1 text-sm hover:text-ink" title={t.description}>
                  <input type="checkbox" checked={has(t.name)} onChange={() => toggle(t.name)} />
                  <code className="text-[13px] text-ink-2">{t.name}</code>
                  {t.risk === "high" && <Tag tone="fail">money</Tag>}
                  {t.risk === "medium" && <Tag>writes</Tag>}
                </label>
              ))}
            </div>
          ))}
        </div>
      </div>
      <label className="block text-sm">
        <span className="font-medium">Instructions</span>
        <span className="ml-2 text-ink-3">Added to this agent's system prompt</span>
        <textarea rows={4} className="mt-1 w-full field" value={value.system_prompt} onChange={(e) => set({ system_prompt: e.target.value })} />
      </label>
    </fieldset>
  );
}
