import { Json, Tag } from "@/components/ui";
import { cost, duration, num } from "@/lib/format";
import { KIND, type SpanLike } from "./TraceWaterfall";

/** What the agent had to go on at the start of this turn (recorded by agents/runner.py). */
type Knew = {
  instructions: string;
  lessons: string[];
  memories: string[] | null; // null on later turns: they're already in the conversation
  agent_version: number | null;
  unsaved_changes: boolean;
  model: string;
};

function Points({ items, none }: { items: string[]; none: string }) {
  if (!items.length) return <p className="text-ink-3">{none}</p>;
  return (
    <ul className="list-disc space-y-0.5 pl-5">
      {items.map((x, i) => (
        <li key={i} className="break-words">
          {x}
        </li>
      ))}
    </ul>
  );
}

function WhatItKnew({ knew }: { knew: Knew }) {
  const version = knew.agent_version ? `Version ${knew.agent_version}` : "—";
  return (
    <section aria-label="What it knew">
      <h3 className="mb-2 text-sm font-medium">What it knew</h3>
      <div className="space-y-3 rounded-2xl bg-sunk p-4 text-[13px] text-ink-2">
        <dl className="grid grid-cols-2 gap-x-4 gap-y-1">
          <dt className="text-ink-3">Settings</dt>
          <dd>{knew.unsaved_changes ? "Changes not saved yet" : version}</dd>
          <dt className="text-ink-3">Model</dt>
          <dd className="break-words">{knew.model}</dd>
        </dl>
        <div>
          <h4 className="mb-0.5 font-medium text-ink">Its instructions</h4>
          {knew.instructions ? <p className="max-h-60 overflow-auto break-words whitespace-pre-wrap">{knew.instructions}</p> : <p className="text-ink-3">Only the standard ones.</p>}
        </div>
        <div>
          <h4 className="mb-0.5 font-medium text-ink">What people taught it</h4>
          <Points items={knew.lessons} none="Nothing yet." />
        </div>
        <div>
          <h4 className="mb-0.5 font-medium text-ink">What it remembered</h4>
          <Points items={knew.memories ?? []} none={knew.memories ? "Nothing about this customer." : "Nothing new: it recalled what it could when this task started."} />
        </div>
      </div>
    </section>
  );
}

export function SpanDetail({ span }: { span: SpanLike }) {
  const dur = span.ended_at ? (new Date(span.ended_at).getTime() - new Date(span.started_at).getTime()) / 1000 : null;
  const { knew, ...input } = (span.input ?? {}) as { knew?: Knew };
  return (
    <div className="space-y-4">
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
        <dt className="text-ink-3">Kind</dt>
        <dd>{KIND[span.kind]?.label ?? span.kind}</dd>
        <dt className="text-ink-3">Status</dt>
        <dd>{span.status === "error" ? <Tag tone="fail">error</Tag> : span.status}</dd>
        <dt className="text-ink-3">Duration</dt>
        <dd>{duration(dur)}</dd>
        <dt className="text-ink-3">Attempt</dt>
        <dd>{span.attempt}</dd>
        {span.kind === "llm_call" && (
          <>
            <dt className="text-ink-3">Tokens in / out</dt>
            <dd>
              {num(span.input_tokens)} / {num(span.output_tokens)}
            </dd>
            <dt className="text-ink-3">Cost</dt>
            <dd>
              {cost(span.cost_usd)} {span.simulated && <Tag>simulated</Tag>}
            </dd>
          </>
        )}
      </dl>
      {knew && <WhatItKnew knew={knew} />}
      <div>
        <h3 className="mb-1 text-sm font-medium">Input</h3>
        <Json value={knew ? input : span.input} />
      </div>
      <div>
        <h3 className="mb-1 text-sm font-medium">Output</h3>
        <Json value={span.output} />
      </div>
    </div>
  );
}
