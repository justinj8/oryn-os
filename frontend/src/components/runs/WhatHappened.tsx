import { RotateCcw } from "lucide-react";
import type { S } from "@/api/client";
import { Button } from "@/components/ui";
import { explain } from "@/lib/failure";
import { moment } from "@/lib/format";
import { decidedWords } from "@/lib/requests";

/** The top of a run that failed or needs a person: where it stopped and why, who decided what, and what to do now. */
export function WhatHappened({ run, spans, onRerun, rerunning }: { run: S["RunDetail"]; spans: S["SpanOut"][]; onRerun?: () => void; rerunning: boolean }) {
  const e = explain(run, spans);
  const decisions = run.approvals.filter((a) => a.status !== "pending" && a.status !== "cancelled");
  const color = run.status === "failed" ? "bg-fail" : "bg-divert";
  return (
    <section aria-label="What happened" className="relative mt-5 overflow-hidden rounded-xl bg-group py-4 pr-4 pl-5 text-[13.5px] shadow-[inset_0_0_0_0.5px_var(--line)]">
      <span className={`absolute inset-y-0 left-0 w-1 ${color}`} aria-hidden />
      <h3 className="text-[13px] font-semibold text-ink">What happened</h3>
      <p className="mt-1 break-words text-ink-2">
        {e.step && <>It stopped at “{e.step}”. </>}
        {e.cause}
      </p>
      {e.detail && <p className="mt-1 font-mono text-[11.5px] break-words text-ink-3">{e.detail}</p>}
      {decisions.length > 0 && (
        <ul className="mt-2 space-y-1 text-ink-2">
          {decisions.map((a) => (
            <li key={a.id} className="break-words">
              {a.description.replace(/[.?]$/, "")}: {decidedWords(a)}
              {a.decided_at && `, ${moment(a.decided_at)}`}
              {a.comment && a.decided_by ? ` (“${a.comment}”)` : ""}
            </li>
          ))}
        </ul>
      )}
      <h3 className="mt-3.5 text-[13px] font-semibold text-ink">What to do</h3>
      <p className="mt-1 text-ink-2">{e.next}</p>
      {onRerun && (
        <Button size="sm" variant="primary" className="mt-3" onClick={onRerun} disabled={rerunning}>
          <RotateCcw size={13} aria-hidden /> {rerunning ? "Starting…" : "Run again"}
        </Button>
      )}
    </section>
  );
}
