import { useQuery } from "@tanstack/react-query";
import { Send } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, type S } from "@/api/client";
import { Button, cx } from "@/components/ui";
import { useKept, withLater, type Line } from "./lines";

export function Thread({ lines }: { lines: Omit<Line, "at">[] }) {
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => {
    if (list.current) list.current.scrollTop = list.current.scrollHeight; // the newest line is the one to read
  }, [lines.length]);
  return (
    <ol ref={list} className="flex h-72 flex-col gap-2 overflow-y-auto rounded-xl bg-fill p-3" aria-live="polite">
      {lines.map((l, i) => (
        <li key={i} className={cx("max-w-[85%] rounded-lg px-3 py-2 text-sm", l.who === "you" ? "self-end bg-ink text-paper" : "self-start border border-line bg-panel")}>
          {l.text}
          {l.status && l.status !== "ok" && <span className="mt-1 block text-xs text-hold">{l.status.replace("_", " ")}</span>}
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

const NONE: Line[] = [];

export function ChatSim({ slug }: { slug: string }) {
  const [session, setSession] = useKept<string | null>(`${slug}/chat/session`, null);
  const [lines, setLines] = useKept<Line[]>(`${slug}/chat`, NONE);
  const [busy, setBusy] = useState(false);
  const add = (line: Omit<Line, "at">) => setLines((l) => [...l, { ...line, at: Date.now() }]);
  const transcript = useQuery({
    queryKey: ["sandbox", "chat", slug, session],
    queryFn: () => api.get<S["TranscriptItem"][]>(`/api/chat/${slug}/sessions/${session}/messages`),
    enabled: !!session && lines.some((l) => l.status),
  });
  async function send(text: string) {
    setBusy(true);
    add({ who: "you", text });
    try {
      const sid = session ?? (await api.post<{ session_id: string }>(`/api/chat/${slug}/sessions`)).session_id;
      setSession(sid);
      const r = await api.post<S["AgentReply"]>(`/api/chat/${slug}/sessions/${sid}/messages`, { text });
      add({ who: "agent", text: r.text, status: r.status });
    } catch (e) {
      add({ who: "agent", text: (e as Error).message, status: "error" });
    } finally {
      setBusy(false);
    }
  }
  const all = withLater(lines, (transcript.data ?? []).filter((m) => m.direction === "out"));
  return (
    <div>
      <Thread lines={all.length ? all : [{ who: "agent", text: "Try “I'd like to book an appointment” or “What is your refund policy?”" }]} />
      <Composer onSend={send} busy={busy} placeholder="Message as a website visitor" />
    </div>
  );
}
