import { Check } from "lucide-react";
import type { S } from "@/api/client";
import { Button } from "@/components/ui";

/** The workflow in plain sentences, written from the steps themselves rather than from the request. */
export function ReadBack({ lines, title = "What it will do" }: { lines?: string[]; title?: string }) {
  if (!lines?.length) return null;
  return (
    <section aria-label={title} className="rounded-xl bg-group p-4 shadow-[inset_0_0_0_0.5px_var(--line)]">
      <h3 className="text-[13px] font-semibold">{title}</h3>
      <ol className="mt-1.5 space-y-1 text-[13.5px] leading-relaxed text-ink-2">
        {lines.map((line, i) => (
          <li key={i}>{line}</li>
        ))}
      </ol>
    </section>
  );
}

/** Their words are already quoted above the reason, so it doesn't repeat them. */
const why = (x: S["LeftOut"]) => x.reason.replace(`Didn't understand: '${x.text}' — it was not added.`, "The builder didn't understand this.");

/** What was asked for that the draft doesn't do. */
export function LeftOut({ items, onHandled }: { items: S["LeftOut"][]; onHandled: (text: string) => void }) {
  if (!items.length) return null;
  return (
    <section aria-label="Not in this draft" className="rounded-xl bg-hold/10 p-4">
      <h3 className="text-[13px] font-semibold">Not in this draft</h3>
      <ul className="mt-1.5 space-y-2.5 text-[13.5px]">
        {items.map((x, i) => (
          <li key={i} className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1">
            <span className="min-w-0 flex-1 basis-60">
              <q className="block font-medium break-words [quotes:none]">“{x.text}”</q>
              <span className="text-ink-2">{why(x)}</span>
            </span>
            <Button size="sm" variant="ghost" onClick={() => onHandled(x.text)}>
              <Check size={13} aria-hidden /> I've added this
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
