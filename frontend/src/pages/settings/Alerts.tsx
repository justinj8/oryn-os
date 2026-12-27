import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, DEMO, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button, ErrorNote, Section, Skeleton } from "@/components/ui";

const CHOICES: { value: S["Wants"]; label: string; what: string }[] = [
  { value: "reaches_me", label: "When it reaches me", what: "Once, when nobody in a role below yours can decide it, or none of them has answered a waiting customer." },
  { value: "every", label: "Every request I can decide", what: "As soon as it comes in, and again each time it moves up a role." },
  { value: "never", label: "Never", what: "You find them in Approvals yourself." },
];

/** Which emails this person gets about requests in this workspace, and whether they arrive. */
export function Alerts() {
  const { tenant } = useAuth();
  const qc = useQueryClient();
  const key = ["my-alerts", tenant?.tenant_id];
  const mine = useQuery({ queryKey: key, queryFn: () => api.get<S["AlertsOut"]>("/api/me/alerts") });
  // Held here so the click shows at once; without it the old choice comes back until the answer arrives.
  const [picked, setPicked] = useState<S["Wants"] | null>(null);
  const change = useMutation({
    mutationFn: (requests: S["Wants"]) => api.patch<S["AlertsOut"]>("/api/me/alerts", { requests }),
    onSuccess: (now) => qc.setQueryData(key, now),
    onError: () => setPicked(null),
  });
  const test = useMutation({ mutationFn: () => api.post<S["TestEmailOut"]>("/api/me/alerts/test") });
  const now = mine.data;
  const chosen = picked ?? now?.requests;
  return (
    <Section title="Emails about waiting requests" aside="Only for you">
      {mine.isPending && <Skeleton className="h-40" />}
      <ErrorNote error={mine.error} />
      {now && !now.can_decide && <p className="text-sm text-ink-2">Viewers can't decide requests, so there is nothing to email you about.</p>}
      {now?.can_decide && (
        <div className="grid gap-4 text-sm">
          {!now.email_on && (
            <p className="rounded-2xl border border-hold/40 bg-hold/10 px-4 py-3">
              Email isn't set up, so nothing is sent yet. Whoever runs Oryn OS should set <code>SMTP_URL</code> and <code>SMTP_FROM</code>, then restart it. Your
              choice is kept until then.
            </p>
          )}
          <fieldset className="grid gap-3">
            <legend className="mb-3 text-ink-2">
              Email {now.email} when a request is waiting. Several within a few minutes come as one email.
              {DEMO && " This demo keeps your choice but sends no email."}
            </legend>
            {CHOICES.map((c) => (
              <label key={c.value} className="flex items-start gap-2.5">
                <input type="radio" name="request-emails" checked={chosen === c.value} onChange={() => (setPicked(c.value), change.mutate(c.value))} className="mt-1" />
                <span>
                  <span className="block font-medium">{c.label}</span>
                  <span className="block text-[12.5px] text-ink-3">{c.what}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <ErrorNote error={change.error} />
          {now.email_on && (
            <div className="grid gap-3 border-t border-line pt-4">
              <div className="flex flex-wrap items-center gap-3">
                <Button disabled={test.isPending} onClick={() => test.mutate()}>
                  Send me a test email
                </Button>
                <span role="status" className="text-[12.5px] text-ink-3">
                  {test.isPending ? "Sending" : test.data && !test.data.problem ? `Sent to ${test.data.sent_to}. If it isn't there in a minute, look in spam.` : ""}
                </span>
              </div>
              <ErrorNote error={test.error ?? (test.data?.problem ? new Error(test.data.problem) : null)} />
            </div>
          )}
        </div>
      )}
    </Section>
  );
}
