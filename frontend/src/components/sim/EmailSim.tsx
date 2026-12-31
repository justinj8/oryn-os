import { useState, type FormEvent } from "react";
import { api, type S } from "@/api/client";
import { Button, ErrorNote } from "@/components/ui";
import { useKept, useSentTo, withLater } from "./lines";

export function EmailSim({ slug }: { slug: string }) {
  const [from, setFrom] = useState("ann.lee@example.com");
  const [subject, setSubject] = useState("Question about my service");
  const [body, setBody] = useState("What is your refund policy?");
  const [reply, setReply] = useKept<{ to: string; text: string; at: number } | null>(`${slug}/email`, null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setReply(null);
    const at = Date.now();
    try {
      const { text } = await api.post<S["AgentReply"]>(`/api/webhooks/${slug}/email/inbound`, {
        from,
        to: `help@${slug}.test`,
        subject,
        text: body,
        message_id: `<${crypto.randomUUID()}@sim>`,
      });
      setReply({ to: from, text, at });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }
  const later = useSentTo(reply?.to.trim().toLowerCase() ?? "", "email", reply?.at ?? null);
  return (
    <form onSubmit={submit} className="space-y-2 text-sm">
      <input aria-label="From" value={from} onChange={(e) => setFrom(e.target.value)} className="w-full field" />
      <input aria-label="Subject" value={subject} onChange={(e) => setSubject(e.target.value)} className="w-full field" />
      <textarea aria-label="Body" rows={3} value={body} onChange={(e) => setBody(e.target.value)} className="w-full field" />
      <Button type="submit" variant="primary" disabled={busy}>
        {busy ? "Sending…" : "Send email to the business"}
      </Button>
      <ErrorNote error={error} />
      {reply && (
        <div className="rounded-xl border border-line bg-fill p-3" aria-live="polite">
          <p className="text-ink-3">Reply sent to {reply.to}</p>
          {withLater([{ who: "agent", text: reply.text, at: reply.at }], later).map((l) => (
            <p key={l.at} className="mt-1">
              {l.text}
            </p>
          ))}
        </div>
      )}
    </form>
  );
}
