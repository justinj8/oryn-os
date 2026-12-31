import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Phone, Send, Undo2, X } from "lucide-react";
import { useLayoutEffect, useRef } from "react";
import { api, ApiError, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { useAgents } from "@/components/agents/form";
import { Button, cx, ErrorNote, Skeleton } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import type { DecisionDraft } from "@/lib/drafts";
import { moment } from "@/lib/format";
import type { Request } from "@/lib/requests";

type Chat = S["WaitingChat"];
type Line = Chat["messages"][number];

/** Where a reply goes, so nobody wonders whether the customer will see it. */
function delivery(chat: Chat): string {
  const to = chat.address ? ` to ${chat.address}` : "";
  if (chat.channel === "sms") return `Sent as a text message${to}.`;
  if (chat.channel === "email") return `Sent by email${to}.`;
  if (chat.channel === "chat") return "Shown in their chat, also if they closed the page and open it again later.";
  return "Sent the way they wrote to you.";
}

export function useCustomerChat(a: Request) {
  const { tenant } = useAuth();
  const q = useInfiniteQuery({
    queryKey: ["chat", tenant?.tenant_id, a.id],
    queryFn: ({ pageParam }) => api.get<Chat>(`/api/approvals/${a.id}/conversation`, { before: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (earliest) => (earliest.more ? earliest.messages[0]?.id : undefined),
  });
  return { q, chat: q.data?.pages[0], lines: q.data?.pages.toReversed().flatMap((p) => p.messages) ?? [] };
}

/** What was said, oldest first. New messages keep it at the end; earlier ones load above without moving what is read. */
function Transcript({ lines, a, earlier }: { lines: Line[]; a: Request; earlier?: { load: () => void; loading: boolean } }) {
  const box = useRef<HTMLDivElement>(null);
  const was = useRef({ first: "", height: 0, atEnd: true });
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const first = lines[0]?.id ?? "";
    if (was.current.atEnd) el.scrollTop = el.scrollHeight;
    else if (first !== was.current.first) el.scrollTop += el.scrollHeight - was.current.height;
    was.current = { ...was.current, first, height: el.scrollHeight };
  }, [lines]);
  const who = (m: Line) => (m.said_by === "customer" ? (a.customer?.name ?? "Customer") : m.said_by === "person" ? (m.name ?? "Your team") : `${a.agent_name ?? "The agent"} (agent)`);
  return (
    <div
      ref={box}
      role="log"
      aria-label="Conversation"
      tabIndex={0}
      onScroll={(e) => (was.current.atEnd = e.currentTarget.scrollHeight - e.currentTarget.scrollTop - e.currentTarget.clientHeight < 40)}
      className="max-h-[420px] overflow-y-auto px-4 pb-4 [overflow-anchor:none]"
    >
      {earlier && (
        <div className="flex justify-center py-2">
          <Button size="sm" variant="ghost" onClick={earlier.load} disabled={earlier.loading}>
            {earlier.loading ? "Loading…" : "Show earlier messages"}
          </Button>
        </div>
      )}
      <ol className="flex flex-col gap-2.5 pt-1">
        {lines.map((m) => {
          const theirs = m.said_by === "customer";
          return (
            <li key={m.id} className={cx("flex max-w-[85%] flex-col", theirs ? "items-start self-start" : "items-end self-end")}>
              <span className="px-1 text-[11.5px] text-ink-3">
                {who(m)} · <time dateTime={m.sent_at}>{moment(m.sent_at)}</time>
              </span>
              <span
                className={cx(
                  "mt-0.5 rounded-2xl px-3 py-2 text-[13.5px] break-words whitespace-pre-wrap",
                  theirs ? "bg-fill text-ink" : m.said_by === "person" ? "bg-accent text-white" : "bg-panel text-ink-2 shadow-[inset_0_0_0_0.5px_var(--line-2)]",
                )}
              >
                {m.text}
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

type Props = {
  a: Request;
  allowed: boolean;
  draft: DecisionDraft;
  change: (part: Partial<DecisionDraft>) => void;
  /** Hand the chat back, or finish with it. */
  onSettle: (choice: "hand_back" | "done") => void;
  settling: boolean;
};

/** A customer who is waiting for a person: what was said so far, a place to answer them, and how it goes on after. */
export function CustomerChat({ a, allowed, draft, change, onSettle, settling }: Props) {
  const toast = useToast();
  const qc = useQueryClient();
  const { q, chat, lines } = useCustomerChat(a);
  const agents = useAgents();
  const agent = a.agent_name ?? "the agent";
  const pending = a.status === "pending";
  const text = draft.answer.trim();

  const reply = useMutation({
    // The same words keep the same id, so sending them again after a lost answer can't reach the customer twice.
    mutationFn: (m: { id: string; text: string }) => api.post(`/api/approvals/${a.id}/reply`, { text: m.text, message_id: m.id }),
    onSuccess: () => change({ answer: "", sending: undefined }),
    onError: (e) => {
      toast((e as Error).message, "error");
      if (e instanceof ApiError && e.status === 409) qc.invalidateQueries({ queryKey: ["approvals"] });
    },
    onSettled: () => qc.invalidateQueries({ queryKey: ["chat"] }),
  });
  const send = () => {
    if (!text || reply.isPending) return;
    const sending = draft.sending?.text === text ? draft.sending : { id: crypto.randomUUID(), text };
    change({ sending });
    reply.mutate(sending);
  };

  const call = chat?.channel === "voice";
  const number = chat?.address ?? a.customer?.phone;
  const paused = agents.data?.find((x) => x.id === a.agent_id && x.paused_at);
  const canHandBack = (a.options ?? []).includes("hand_back");
  const busy = settling || reply.isPending;
  return (
    <div className="mt-6">
      {!!chat?.agent_did.length && (
        <div className="mb-4 rounded-xl bg-group px-4 py-3 shadow-[inset_0_0_0_0.5px_var(--line)]">
          <p className="text-[11.5px] font-semibold text-ink-3">What {agent} did before it asked</p>
          <ul className="mt-1.5 space-y-1 text-[13px] text-ink-2">
            {chat.agent_did.map((step, i) => (
              <li key={i} className="flex items-start gap-2">
                {step.ok ? <Check size={13} className="mt-0.5 shrink-0 text-clear" aria-hidden /> : <X size={13} className="mt-0.5 shrink-0 text-fail" aria-hidden />}
                <span className="min-w-0 break-words">
                  {step.what}
                  {!step.ok && <span className="text-ink-3"> (didn't work)</span>}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="overflow-hidden rounded-xl bg-group shadow-[inset_0_0_0_0.5px_var(--line)]">
        <p className="px-4 pt-3 pb-1 text-[11.5px] font-semibold text-ink-3">{call ? "What was said on the call" : "Conversation"}</p>
        {chat ? (
          lines.length ? (
            <Transcript lines={lines} a={a} earlier={q.hasNextPage ? { load: () => q.fetchNextPage(), loading: q.isFetchingNextPage } : undefined} />
          ) : (
            <p className="px-4 pt-1 pb-4 text-[13px] text-ink-3">Nothing was said yet.</p>
          )
        ) : q.error ? (
          <div className="p-3">
            <ErrorNote error={q.error} what="The conversation" onRetry={q.refetch} />
          </div>
        ) : (
          <Skeleton className="m-4 h-32" />
        )}
      </div>

      {pending && call && (
        <div className="mt-4 flex items-start gap-2.5 rounded-xl bg-hold/10 px-4 py-3 text-[13px] text-ink-2">
          <Phone size={14} className="mt-0.5 shrink-0 text-hold" aria-hidden />
          <p>
            They called, so there is no way to answer in writing.{" "}
            {number ? (
              <>
                Call them on{" "}
                <a href={`tel:${number}`} className="font-medium text-accent hover:underline">
                  {number}
                </a>
                , then mark this as done.
              </>
            ) : (
              "Their number wasn't passed on. Mark this as done once you've dealt with it."
            )}
          </p>
        </div>
      )}

      {allowed && chat && !call && (
        <form
          className="mt-4"
          onSubmit={(e) => {
            e.preventDefault();
            send();
          }}
        >
          <label className="text-[12px] text-ink-3" htmlFor={`reply-${a.id}`}>
            Your reply
          </label>
          <textarea
            id={`reply-${a.id}`}
            rows={3}
            maxLength={4000}
            placeholder="The customer reads this"
            value={draft.answer}
            readOnly={reply.isPending}
            onChange={(e) => change({ answer: e.target.value })}
            onKeyDown={(e) => {
              if (e.key !== "Enter" || !(e.metaKey || e.ctrlKey)) return;
              e.preventDefault();
              send();
            }}
            className="field mt-1.5 w-full resize-none"
          />
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-2">
            <Button type="submit" size="lg" variant="primary" className="min-w-32" disabled={!text || busy}>
              <Send size={15} aria-hidden /> {reply.isPending ? "Sending…" : "Send reply"}
            </Button>
            <p className="min-w-48 flex-1 text-[12.5px] text-ink-3">{delivery(chat)}</p>
          </div>
        </form>
      )}

      {allowed && (
        <div className="mt-6 border-t border-line/70 pt-4">
          <p className="text-[13px] font-medium text-ink">{canHandBack ? "When you're done" : "When you've called them"}</p>
          {canHandBack && (
            <p className="mt-0.5 text-[12.5px] text-ink-3">
              {chat && !chat.owes_reply && "You've answered. "}
              {capital(agent)} stays quiet, and the chat stays with your team, until you choose one of these.
            </p>
          )}
          <label className="mt-3 block text-[12px] text-ink-3" htmlFor={`note-${a.id}`}>
            {canHandBack ? `Note for ${agent} (optional). The customer doesn't see it.` : "Note for the record (optional)"}
          </label>
          <textarea
            id={`note-${a.id}`}
            rows={2}
            maxLength={2000}
            placeholder={canHandBack ? "e.g. I gave them 10% off. Book the visit now." : "What you agreed on"}
            value={draft.comment}
            onChange={(e) => change({ comment: e.target.value })}
            className="field mt-1.5 w-full resize-none"
          />
          {paused && canHandBack && <p className="mt-2 text-[12.5px] text-ink-2">{paused.name} is paused, so it can't take this chat back until someone resumes it.</p>}
          {text && !reply.isPending && <p className="mt-2 text-[12.5px] text-hold">You haven't sent your reply yet. Send it or clear it first.</p>}
          <div className="mt-3 flex flex-wrap gap-2.5">
            {canHandBack && (
              <Button size="lg" disabled={busy || !!text || !!paused} onClick={() => onSettle("hand_back")}>
                <Undo2 size={15} aria-hidden /> Hand back to {agent}
              </Button>
            )}
            <Button size="lg" variant={canHandBack ? "secondary" : "primary"} disabled={busy || !!text} onClick={() => onSettle("done")}>
              <Check size={16} aria-hidden /> {canHandBack ? "Close as done" : "Mark as done"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

const capital = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
