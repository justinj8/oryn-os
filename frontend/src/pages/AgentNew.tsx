import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { AgentForm, AUTONOMY_SHORT, BUILT_ON, fieldsOf, KEY_PATTERN, keyFrom, useAgents, useTools, type AgentFields } from "@/components/agents/form";
import { Button, cx, ErrorNote, PageHeader, Section, Segmented, Skeleton } from "@/components/ui";
import { useToast } from "@/components/ui/toast";

type Start = "describe" | "template" | "copy";

const fromTemplate = (t: S["TemplateOut"], taken: string[]): AgentFields => ({
  name: t.name,
  key: keyFrom(t.name, taken),
  role: t.role,
  description: t.description,
  autonomy: t.autonomy,
  model: "",
  fallback_models: [],
  max_tokens_per_run: 20000,
  max_cost_usd_per_run: "0.50",
  allowed_tools: t.allowed_tools,
  system_prompt: t.instructions,
  enabled: true,
});

const fromDraft = (d: S["AgentDraft"]): AgentFields => ({
  name: d.name,
  key: d.key,
  role: d.role,
  description: d.description ?? "",
  autonomy: d.autonomy ?? "act_with_approval",
  model: d.model ?? "",
  fallback_models: [],
  max_tokens_per_run: d.max_tokens_per_run ?? 20000,
  max_cost_usd_per_run: String(d.max_cost_usd_per_run ?? "0.50"),
  allowed_tools: d.allowed_tools ?? [],
  system_prompt: d.system_prompt ?? "",
  enabled: true,
});

export default function AgentNew() {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const agents = useAgents();
  const tools = useTools();
  const templates = useQuery({ queryKey: ["agent-templates"], queryFn: () => api.get<S["TemplateOut"][]>("/api/agents/templates"), staleTime: 300_000 });
  const taken = agents.data?.map((a) => a.key) ?? [];
  const [start, setStart] = useState<Start>("describe");
  const [text, setText] = useState("");
  const [notes, setNotes] = useState<string[]>([]);
  const [form, setForm] = useState<AgentFields | null>(null);
  const [note, setNote] = useState("");
  const [copiedFrom, setCopiedFrom] = useState<string | null>(null);
  const pick = (f: AgentFields, why: string, assumed: string[] = [], original: string | null = null) => {
    setForm(f);
    setNote(why);
    setCopiedFrom(original); // a copy starts with what the original was taught
    setNotes(assumed);
  };
  const draft = useMutation({
    mutationFn: () => api.post<S["AgentDraftResult"]>("/api/agents/draft", { text }),
    onSuccess: (r) => pick(fromDraft(r.draft), r.source === "model" ? "Drafted by a model from a description" : "Drafted from a description", r.notes ?? []),
    onError: (e) => toast((e as Error).message, "error"),
  });
  const create = useMutation({
    mutationFn: (f: AgentFields) =>
      api.post<S["AgentOut"]>("/api/agents", {
        name: f.name,
        key: f.key,
        role: f.role,
        description: f.description,
        autonomy: f.autonomy,
        model: f.model || null,
        fallback_models: f.fallback_models,
        max_tokens_per_run: f.max_tokens_per_run,
        max_cost_usd_per_run: f.max_cost_usd_per_run,
        allowed_tools: f.allowed_tools,
        system_prompt: f.system_prompt,
        note,
        copied_from: copiedFrom,
      }),
    onSuccess: (a) => {
      toast(`${a.name} is ready. Try it before you put it to work.`);
      qc.invalidateQueries({ queryKey: ["agents"] });
      navigate(`/agents/${a.id}`);
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  if (!can("admin")) {
    return (
      <>
        <PageHeader title="New agent" />
        <p className="text-sm text-ink-3">Only admins and owners can make agents.</p>
      </>
    );
  }
  const ready = !!form && !!form.name.trim() && KEY_PATTERN.test(form.key) && !taken.includes(form.key);
  return (
    <>
      <PageHeader title="New agent" sub="Start from a description, a template or an agent you already have. Nothing exists until you create it." />
      <div className="mx-auto max-w-[880px] space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Segmented<Start>
            label="Start from"
            value={start}
            onChange={setStart}
            options={[
              { value: "describe", label: "Describe it" },
              { value: "template", label: "From a template" },
              { value: "copy", label: "Copy an agent" },
            ]}
          />
          <Link to="/agents" className="text-[13px] text-ink-3 hover:text-ink">
            Cancel
          </Link>
        </div>

        {start === "describe" && (
          <Section title="What should it do?">
            <label htmlFor="agent-text" className="sr-only">
              Describe the agent
            </label>
            <textarea
              id="agent-text"
              rows={4}
              className="w-full field"
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="An agent that chases overdue invoices by email and text. Check with me before sending anything. Never contact customers on weekends."
            />
            <div className="mt-3 flex items-center gap-3">
              <Button variant="primary" onClick={() => draft.mutate()} disabled={text.trim().length < 3 || draft.isPending}>
                <Sparkles size={15} aria-hidden /> {draft.isPending ? "Drafting…" : "Draft it"}
              </Button>
              <span className="text-[13px] text-ink-3">It picks what to build on, the tools, how much it may do alone and a budget. You check every field.</span>
            </div>
          </Section>
        )}

        {start === "template" && (
          <Section title="Templates">
            {templates.isLoading ? (
              <Skeleton className="h-40" />
            ) : (
              <div className="grid gap-2 sm:grid-cols-2">
                {templates.data?.map((t) => (
                  <button
                    key={t.id}
                    onClick={() => pick(fromTemplate(t, taken), `From the ${t.name} template`)}
                    className={cx("rounded-xl border p-3.5 text-left text-sm transition-colors hover:border-accent", note === `From the ${t.name} template` ? "border-accent bg-accent-soft/60" : "border-line")}
                  >
                    <span className="font-medium">{t.name}</span>
                    <span className="mt-0.5 block text-ink-2">{t.description}</span>
                    <span className="mt-1 block text-[12.5px] text-ink-3">
                      Built on {BUILT_ON[t.role]} · {AUTONOMY_SHORT[t.autonomy]} · {t.allowed_tools.length} tools
                    </span>
                  </button>
                ))}
              </div>
            )}
          </Section>
        )}

        {start === "copy" && (
          <Section title="Copy an agent">
            <label className="block text-sm">
              <span className="sr-only">Agent to copy</span>
              <select
                className="field w-full"
                value=""
                onChange={(e) => {
                  const a = agents.data?.find((x) => x.id === e.target.value);
                  if (a) pick({ ...fieldsOf(a), name: `${a.name} (copy)`, key: keyFrom(`${a.name} copy`, taken), enabled: true }, `Copied from ${a.name}`, [], a.id);
                }}
              >
                <option value="">Choose an agent to start from…</option>
                {agents.data?.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </label>
          </Section>
        )}

        <ErrorNote error={templates.error ?? agents.error} />

        {form && tools.data && (
          <Section
            title={note || "Your agent"}
            aside={
              <Button variant="primary" onClick={() => create.mutate(form)} disabled={!ready || create.isPending}>
                {create.isPending ? "Creating…" : "Create agent"}
              </Button>
            }
          >
            {notes.length > 0 && (
              <div className="mb-5 rounded-xl bg-group p-3.5 text-sm shadow-[inset_0_0_0_0.5px_var(--line)]">
                <p className="font-medium">What the draft assumed</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-5 text-ink-2">
                  {notes.map((n) => (
                    <li key={n}>{n}</li>
                  ))}
                </ul>
              </div>
            )}
            <AgentForm value={form} onChange={setForm} tools={tools.data} mode="create" takenKeys={taken} />
          </Section>
        )}
      </div>
    </>
  );
}
