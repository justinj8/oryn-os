import type { S } from "@/api/client";
import { humanize, sentence } from "@/lib/format";

type Explanation = {
  /** The step it stopped at, when the run says. */
  step: string | null;
  cause: string;
  /** The original error, when ``cause`` puts it in other words. */
  detail: string | null;
  next: string;
};

// What a technical error means for the person reading, and what they can do about it.
const PLAIN: [RegExp, string, string][] = [
  [/\b(401|403)\b|unauthori[sz]ed|forbidden|api.key|authentication/i, "A service this step needs refused our sign-in details.", "Ask an admin to check the sign-in details under Connectors."],
  [/\b429\b|rate.?limit|overloaded/i, "A service this step needs was too busy to answer.", "This usually passes in a few minutes."],
  [/time[ds]?.?out|deadline/i, "It took too long to get an answer from a service this step needs.", "This usually passes in a few minutes."],
  [/connect|unreachable|refused|\b50[234]\b|transient|temporar/i, "A service this step needs couldn't be reached.", "This usually passes in a few minutes."],
];

/** Why a failed or escalated run stopped, in words, and what a person can do next. */
export function explain(run: S["RunDetail"], spans: S["SpanOut"][]): Explanation {
  const summary = run.outcome_summary ?? "";
  const failures = spans.map((s) => (s.kind === "decision" && s.status === "error" ? s.name.match(/^(.+?) failed \(attempt \d+\): (.*)$/s) : null)).filter((m) => m !== null);
  const last = failures.at(-1);
  const step = last?.[1] ?? summary.match(/Failed at step '([^']+)'/)?.[1] ?? null;
  const again = run.rerunnable ? " Run it again: it starts from the beginning with the same details." : "";

  // Only a technical error is translated. An agent's own reason already is words, and must not be guessed at.
  const plain = run.error ? PLAIN.find(([re]) => re.test(run.error!)) : undefined;
  if (plain) return { step: step && humanize(step), cause: plain[1], detail: run.error, next: plain[2] + again };

  const said = (last?.[2] ?? run.error ?? summary).replace(/^(Escalated|Failed at step '[^']+'): /, "").trim();
  const cause = said.startsWith("Stuck:") ? "The agent kept repeating the same step without getting anywhere." : said ? sentence(said) : "It didn't record a reason.";
  return { step: step && humanize(step), cause, detail: null, next: nextStep(run, summary, again) };
}

function nextStep(run: S["RunDetail"], summary: string, again: string): string {
  const customer = run.approvals.filter((a) => a.kind === "customer");
  if (customer.some((a) => a.status === "pending")) return "The customer is waiting for a person. The agent stays quiet until someone answers them or hands the chat back.";
  if (customer.at(-1)?.status === "approved") return "Nothing more: a person has dealt with it. If the customer writes again, an agent answers.";
  if (run.kind === "conversation") return "The agent has stopped replying. Get back to the customer yourself.";
  if (/No one decided in time/.test(summary)) return `Nobody decided in time.${run.rerunnable ? " Run it again and it will ask again." : ""}`;
  if (/A person chose to stop/.test(summary)) return `Someone chose to stop it here, so nothing else will happen.${again}`;
  if (/reached its .*limit|more than \d+ agent steps/.test(summary)) return "It hit a limit set to keep it from running on. If this work needs more, an admin can raise the limit first.";
  if (run.status === "escalated") return `The agent needs a person to take it from here.${again && ` If something has changed since,${again.replace(" Run", " run")}`}`;
  return `Fix the cause first.${again}`;
}
