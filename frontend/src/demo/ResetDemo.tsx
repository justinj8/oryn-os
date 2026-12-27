import { useQueryClient } from "@tanstack/react-query";
import { Button, Section } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { clearSimulators } from "@/components/sim/lines";

/** In Settings, in the hosted demo only. */
export function ResetDemo() {
  const qc = useQueryClient();
  const toast = useToast();
  async function reset() {
    if (!window.confirm("Reset the demo? Everything you changed here goes back to how it was.")) return;
    const { resetDemo } = await import("./server");
    resetDemo();
    clearSimulators();
    await qc.invalidateQueries();
    toast("The demo is back to how it started");
  }
  return (
    <Section title="Demo" className="lg:col-span-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-[60ch] text-sm text-ink-3">What you do in this demo is kept in this browser and nowhere else. Resetting brings back the runs, requests and settings it started with.</p>
        <Button onClick={reset}>Reset demo</Button>
      </div>
    </Section>
  );
}
