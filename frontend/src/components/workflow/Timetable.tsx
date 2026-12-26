import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { CadencePicker, defaultsFor, type Cadence } from "@/components/schedules/CadencePicker";
import { Button } from "@/components/ui";
import type { Definition } from "./WorkflowGraph";

export const isScheduled = (event: string) => event.startsWith("schedule.");

/** The days and times a scheduled workflow runs, when it says nothing itself (as the server reads it). */
function cadenceOf(d: Definition): Cadence {
  if (d.trigger.cadence) return d.trigger.cadence;
  return d.trigger.event === "schedule.daily" ? { kind: "daily", times: ["08:00"] } : defaultsFor("weekly");
}

/** Change when a scheduled workflow runs. Saving moves the schedule that was made for it. */
export function Timetable({ definition, onChange }: { definition: Definition; onChange: (d: Definition) => void }) {
  const { tenant } = useAuth();
  const [open, setOpen] = useState(false);
  const tz = useQuery({ queryKey: ["schedule-defaults", tenant?.tenant_id], queryFn: () => api.get<S["DefaultsOut"]>("/api/schedules/defaults"), enabled: open });
  if (!open)
    return (
      <Button size="sm" onClick={() => setOpen(true)}>
        Change days and times
      </Button>
    );
  const set = (cadence: Cadence) => {
    const event = ["daily", "weekly", "monthly", "interval"].includes(cadence.kind) ? `schedule.${cadence.kind}` : definition.trigger.event;
    onChange({ ...definition, trigger: { ...definition.trigger, event, cadence } });
  };
  return (
    <section aria-label="Days and times" className="w-full min-w-0 space-y-3 rounded-xl border border-accent/40 bg-accent-soft/20 p-4">
      {/* The row of choices is wider than a phone; it scrolls instead of pushing the page. */}
      <div className="overflow-x-auto">
        <CadencePicker value={cadenceOf(definition)} onChange={set} timezone={tz.data?.timezone ?? "UTC"} />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[12.5px] text-ink-3">If someone changed this workflow's schedule on the Schedules page, it keeps their days and times.</p>
        <Button size="sm" onClick={() => setOpen(false)}>
          Done
        </Button>
      </div>
    </section>
  );
}
