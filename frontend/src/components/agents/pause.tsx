import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CirclePlay, Pause } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { useAgents } from "@/components/agents/form";
import { Button, Dialog } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { ago } from "@/lib/format";

type Agent = S["AgentOut"];

const names = (agents: Agent[]) => new Intl.ListFormat("en-US").format(agents.map((a) => a.name));
const runs = (n: number) => (n === 1 ? "1 run is" : `${n} runs are`);

/** Pauses or resumes one agent, or all of them when none is named. */
function usePause(agent?: Agent) {
  const toast = useToast();
  const qc = useQueryClient();
  const at = agent ? `/api/agents/${agent.id}` : "/api/agents";
  const who = agent?.name ?? "All agents";
  const options = (did: string) => ({
    onSuccess: () => {
      toast(`${who} ${agent ? "is" : "are"} ${did}`);
      for (const key of ["agents", "runs", "run"]) qc.invalidateQueries({ queryKey: [key] });
    },
    onError: (e: Error) => toast(e.message, "error"),
  });
  const pause = useMutation({ mutationFn: (reason: string) => api.post(`${at}/pause`, { reason }), ...options("paused") });
  const resume = useMutation({ mutationFn: () => api.post(`${at}/resume`), ...options("working again") });
  return { pause, resume };
}

/** Asks once, says what happens to the work in hand, and takes a reason for whoever finds it paused. */
function PauseDialog({ agent, onClose, onPause }: { agent?: Agent; onClose: () => void; onPause: (reason: string) => void }) {
  const [reason, setReason] = useState("");
  const it = agent ? "it" : "them";
  return (
    <Dialog open onClose={onClose} title={agent ? `Pause ${agent.name}?` : "Pause all agents?"}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          onPause(reason.trim());
        }}
      >
        <p className="text-[13px] leading-relaxed text-ink-2">
          {agent ? "It stops before its next action." : "They stop before their next action."} Work in progress waits, and carries on by itself once someone resumes {it}. Customers who
          write meanwhile are passed to a person. Anything a person has already approved still happens.
        </p>
        <label className="mt-3 block text-[12px] text-ink-3">
          Why (optional)
          <input data-autofocus className="field mt-1 w-full" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. It quotes last year's prices" />
        </label>
        <div className="mt-4 flex flex-wrap justify-end gap-2">
          <Button onClick={onClose} type="button">
            {agent ? "Keep it working" : "Keep them working"}
          </Button>
          <Button variant="danger" type="submit">
            <Pause size={13} aria-hidden /> {agent ? `Pause ${agent.name}` : "Pause all agents"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** The switch an operator reaches for when one agent is getting something wrong. */
export function PauseAgent({ agent }: { agent: Agent }) {
  const { can } = useAuth();
  const [asking, setAsking] = useState(false);
  const { pause } = usePause(agent);
  if (!can("operator") || agent.paused_at || !agent.enabled) return null;
  return (
    <>
      <Button onClick={() => setAsking(true)} disabled={pause.isPending}>
        <Pause size={13} aria-hidden /> Pause
      </Button>
      {asking && (
        <PauseDialog
          agent={agent}
          onClose={() => setAsking(false)}
          onPause={(reason) => {
            setAsking(false);
            pause.mutate(reason);
          }}
        />
      )}
    </>
  );
}

/** Who paused this agent, why, and what is waiting for it. */
export function PausedNote({ agent }: { agent: Agent }) {
  const { can } = useAuth();
  const { resume } = usePause(agent);
  if (!agent.paused_at) return null;
  const waiting = agent.waiting_runs ?? 0;
  return (
    <section aria-label={`${agent.name} is paused`} className="card relative flex flex-wrap items-center gap-x-4 gap-y-3 overflow-hidden py-4 pr-4 pl-5 text-[13px]">
      <span className="absolute inset-y-0 left-0 w-1 bg-hold" aria-hidden />
      <div className="min-w-60 flex-1">
        <p className="text-[14px] font-semibold text-ink">{agent.name} is paused</p>
        <p className="mt-0.5 break-words text-ink-2">
          {agent.paused_by ? `Paused by ${agent.paused_by}` : "Paused"} {ago(agent.paused_at)}
          {agent.paused_reason ? `: “${agent.paused_reason}”` : "."}
        </p>
        <p className="mt-0.5 text-ink-3">
          {waiting ? `${runs(waiting)} waiting for it. ` : "Nothing is waiting for it yet. "}
          Customers who write are passed to a person. You can still practice with it below.
        </p>
      </div>
      {can("operator") && (
        <Button variant="primary" onClick={() => resume.mutate()} disabled={resume.isPending}>
          <CirclePlay size={14} aria-hidden /> Resume {agent.name}
        </Button>
      )}
    </section>
  );
}

/** Beside something that calls these agents: which of them are paused, and what that means for its runs. */
export function PausedHere({ roles }: { roles: string[] }) {
  const paused = (useAgents().data ?? []).filter((a) => a.enabled && a.paused_at && roles.includes(a.key));
  if (!paused.length) return null;
  const [one, their] = paused.length === 1 ? ["is", "its"] : ["are", "their"];
  return (
    <p className="mb-4 rounded-xl bg-hold/10 px-3.5 py-2.5 text-sm">
      {names(paused)} {one} paused. A run that reaches one of {their} steps waits there until someone resumes {paused.length === 1 ? "it" : "them"}.{" "}
      {paused.map((a) => (
        <Link key={a.id} className="mr-3 text-accent" to={`/agents/${a.id}`}>
          Open {a.name}
        </Link>
      ))}
    </p>
  );
}

/** Stopping everything at once, for when it isn't clear which agent is the problem. */
export function PauseEveryone({ agents }: { agents: Agent[] }) {
  const { can } = useAuth();
  const [asking, setAsking] = useState(false);
  const { pause, resume } = usePause();
  const on = agents.filter((a) => a.enabled);
  const paused = agents.filter((a) => a.paused_at);
  if (!can("admin") || on.length < 2) return null;
  const working = on.some((a) => !a.paused_at);
  return (
    <>
      {paused.length > 1 && (
        <Button className="max-sm:px-2" onClick={() => resume.mutate()} disabled={resume.isPending} title={`Resumes ${names(paused)}`}>
          <CirclePlay size={14} aria-hidden /> <span className="max-sm:sr-only">Resume all</span>
        </Button>
      )}
      {working && (
        <Button className="max-sm:px-2" onClick={() => setAsking(true)} disabled={pause.isPending} title="Pause all agents">
          <Pause size={13} aria-hidden /> <span className="max-sm:sr-only">Pause all</span>
        </Button>
      )}
      {asking && (
        <PauseDialog
          onClose={() => setAsking(false)}
          onPause={(reason) => {
            setAsking(false);
            pause.mutate(reason);
          }}
        />
      )}
    </>
  );
}
