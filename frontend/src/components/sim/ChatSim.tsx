import { useQuery } from "@tanstack/react-query";
import { Send } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, type S } from "@/api/client";
import { Button, cx } from "@/components/ui";
import type { Line as Kept } from "./lines";

type Line = Omit<Kept, "at">;

export function Thread({ lines }: { lines: Line[] }) {
  const box = useRef<HTMLOListElement>(null);
  useEffect(() => {
    box.current?.scrollTo?.({ top: box.current.scrollHeight });
  }, [lines.length]);
  return (
    <ol ref={box} className="flex h-72 flex-col gap-2 overflow-y-auto rounded-xl bg-fill p-3" aria-live="polite">
      {lines.map((l, i) => (
        <li key={i} className={cx("max-w-[85%] rounded-lg px-3 py-2 text-sm", l.who === "you" ? "self-end bg-ink text-paper" : "self-start border border-line bg-panel")}>
          {l.text}
          {l.status && <span className="mt-1 block text-xs text-hold">{l.status}</span>}
        </li>
      ))}
    </ol>
  );
}

export function Composer({ onSend, busy, placeholder }: { onSend: (t: string) => void; busy: boolean; placeholder: string }) {
  const [text, setText] = useState("");
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!text.trim()) return;
    onSend(text.trim());
    setText("");
  }
  return (
    <form onSubmit={submit} className="mt-2 flex gap-2">
      <input value={text} onChange={(e) => setText(e.target.value)} placeholder={placeholder} aria-label={placeholder} className="min-w-0 flex-1 field text-sm" />
      <Button type="submit" variant="primary" disabled={busy} aria-label="Send">
        <Send size={15} />
      </Button>
    </form>
  );
}

const WAITING: Partial<Record<S["AgentReply"]["status"], string>> = {
  pending_approval: "Waiting for the team to decide",
  escalated: "A person will reply here",
  with_person: "A person will reply here",
};

/** The website chat as a visitor has it: close the page and open it again, and it is still there with what was said since. */
export function ChatSim({ slug }: { slug: string }) {
  const kept = `oryn.chat.${slug}`;
  const [session, setSession] = useState(() => localStorage.getItem(kept));
  const [sending, setSending] = useState<{ text: string; after: number; error?: string } | null>(null);
  const [left, setLeft] = useState<{ status: S["AgentReply"]["status"]; answers: number } | null>(null); // how the last message was left
  const chat = useQuery({
    queryKey: ["visitor-chat", slug, session],
    queryFn: () => api.get<S["TranscriptItem"][]>(`/api/chat/${slug}/sessions/${session}/messages`),
    enabled: !!session,
    refetchInterval: 4000, // a visitor has no live events
  });
  const said = chat.data ?? [];
  const written = said.filter((m) => m.direction === "in").length;
  const answers = (lines: typeof said) => lines.filter((m) => m.direction === "out").length;

  async function send(text: string) {
    setSending({ text, after: written });
    try {
      const sid = session ?? (await api.post<{ session_id: string }>(`/api/chat/${slug}/sessions`)).session_id;
      localStorage.setItem(kept, sid);
      setSession(sid);
      const r = await api.post<S["AgentReply"]>(`/api/chat/${slug}/sessions/${sid}/messages`, { text });
      const now = await chat.refetch();
      setLeft({ status: r.status, answers: answers(now.data ?? []) });
      setSending(null);
    } catch (e) {
      setSending({ text, after: written, error: (e as Error).message });
    }
  }
  function startOver() {
    localStorage.removeItem(kept);
    setSession(null);
    setSending(null);
    setLeft(null);
  }

  const lines: Line[] = said.map((m) => ({ who: m.direction === "in" ? "you" : "agent", text: m.body, status: m.from_person ? "From a person" : undefined }));
  if (sending && written === sending.after) lines.push({ who: "you", text: sending.text });
  if (sending?.error) lines.push({ who: "agent", text: sending.error, status: "Not sent" });
  const waiting = left?.answers === answers(said) && WAITING[left.status]; // until anyone answers
  return (
    <div>
      <Thread lines={lines.length ? lines : [{ who: "agent", text: "Try “I'd like to book an appointment” or “What is your refund policy?”" }]} />
      <Composer onSend={send} busy={!!sending && !sending.error} placeholder="Message as a website visitor" />
      <div className="mt-2 flex min-h-7 items-center justify-between gap-3 text-[12.5px] text-ink-3">
        <span>{waiting}</span>
        {session && (
          <Button size="sm" variant="ghost" onClick={startOver}>
            Start a new chat
          </Button>
        )}
      </div>
    </div>
  );
}
