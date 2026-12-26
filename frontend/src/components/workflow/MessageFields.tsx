import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type S } from "@/api/client";
import { humanize } from "@/lib/format";
import type { Step } from "./edit";
import { Field } from "./Field";

const OWN_WORDS = "own_words"; // the template's name when `message` carries the text
const TEAM = [
  ["role:owner", "Owners of this workspace"],
  ["role:admin", "Admins of this workspace"],
  ["role:operator", "Managers of this workspace"],
  ["role:viewer", "Viewers of this workspace"],
] as const;

/** Who a message goes to, and what it says: a ready-made message or the person's own words. */
export function MessageFields({ step, set }: { step: Step; set: (p: Partial<Step>) => void }) {
  const ready = useQuery({ queryKey: ["ready-messages"], queryFn: () => api.get<S["ReadyMessage"][]>("/api/workflows/messages"), staleTime: Infinity });
  const to = String(step.to ?? "");
  const known = to === "" || to === "customer" || TEAM.some(([v]) => v === to);
  const [address, setAddress] = useState(!known);
  const sms = step.channel === "sms";
  const template = String(step.template ?? "");
  const messages = ready.data ?? [];
  // Older workflows can hold the text itself where the name of a ready-made message goes.
  const own = step.message != null || template === OWN_WORDS || /\s|\{\{/.test(template);
  const words = String(step.message ?? (template === OWN_WORDS || !own ? "" : template));
  const picked = messages.find((m) => m.template === template);
  return (
    <>
      <div className="grid gap-2 sm:grid-cols-2">
        <Field label="Send">
          <select className="field w-full" value={String(step.channel ?? "email")} onChange={(e) => set({ channel: e.target.value })}>
            <option value="email">An email</option>
            <option value="sms">A text</option>
          </select>
        </Field>
        <Field label="Who gets it">
          <select
            className="field w-full"
            value={address ? "address" : to || "customer"}
            onChange={(e) => {
              setAddress(e.target.value === "address");
              set({ to: e.target.value === "address" ? null : e.target.value });
            }}
          >
            <option value="customer">The customer it's about</option>
            {TEAM.filter(([v]) => v !== "role:viewer" || to === v).map(([v, l]) => (
              <option key={v} value={v} disabled={sms && to !== v}>
                {l}
                {sms ? " (no phone numbers)" : ""}
              </option>
            ))}
            <option value="address">{sms ? "Another phone number" : "Another email address"}</option>
          </select>
        </Field>
      </div>
      {address && (
        <Field label={sms ? "Phone number" : "Email address"}>
          <input className="field w-full" value={known ? "" : to} onChange={(e) => set({ to: e.target.value.trim() || null })} />
        </Field>
      )}
      <Field label="Message">
        <select
          className="field w-full"
          value={own ? OWN_WORDS : template}
          onChange={(e) => set(e.target.value === OWN_WORDS ? { template: OWN_WORDS, message: words || null } : { template: e.target.value, message: undefined })}
        >
          {!own && !picked && <option value={template}>{ready.data ? `${template} (not a ready-made message)` : humanize(template)}</option>}
          {messages.map((m) => (
            <option key={m.template} value={m.template}>
              {humanize(m.template)}
              {m.for_team ? " (for your team)" : ""}
            </option>
          ))}
          <option value={OWN_WORDS}>Your own words</option>
        </select>
      </Field>
      {own ? (
        <Field label="What it says" hint="{{first_name}} becomes the customer's name">
          <textarea rows={3} maxLength={2000} className="field w-full" value={words} onChange={(e) => set({ template: OWN_WORDS, message: e.target.value || null })} />
        </Field>
      ) : (
        picked && <p className="rounded-lg bg-sunk px-3 py-2 text-[13px] whitespace-pre-wrap text-ink-2">{picked.for_team ? "What came in, and what the agents have done so far." : picked.body}</p>
      )}
    </>
  );
}
