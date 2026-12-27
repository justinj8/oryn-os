/** The messages a workflow sends: ready-made ones and people's own words (backend/oryn/orchestration/templates.py). */
import type { S } from "@/api/client";
import type { Json } from "./world";

/** Where a message goes when it isn't an address: whoever the run is about, or everyone with a role ("role:owner"). */
export const CUSTOMER = "customer";
export const OWN_WORDS = "own_words";
export const TEAM = "team_update";

export const TEMPLATES: Record<string, [subject: string, body: string]> = {
  nurture: ["Thanks for reaching out, {{first_name}}", "Hi {{first_name}}, thanks for your interest! We'll send a few helpful resources and follow up when you're ready to talk."],
  follow_up: ["Following up, {{first_name}}", "Hi {{first_name}}, just checking in on your recent request. Reply any time."],
  appointment_reminder: ["Appointment reminder", "Hi {{first_name}}, a reminder about your upcoming appointment. Reply to reschedule."],
  payment_reminder: ["Payment reminder", "Hi {{first_name}}, a friendly reminder that an invoice is past due."],
  thank_you: ["Thank you!", "Hi {{first_name}}, thank you for choosing us."],
  // For the team, not a customer: what this run is about and what the agents have done so far.
  [TEAM]: ["{{run_title}}", "{{run_title}}\n\n{{update}}"],
};
export const readyMessages = (): S["ReadyMessage"][] => Object.entries(TEMPLATES).map(([template, [subject, body]]) => ({ template, subject, body, for_team: template === TEAM }));

/** A ready-made message, or (in older workflows) the text itself typed where the name goes. */
export const isKnown = (template: string) => template in TEMPLATES || template.trim().includes(" ") || template.includes("{{");

const ROLES = ["viewer", "operator", "admin", "owner"];
export function recipientRole(to: string | null | undefined): S["Role"] | null {
  const role = to?.startsWith("role:") ? to.slice(5) : "";
  return ROLES.includes(role) ? (role as S["Role"]) : null;
}

/** The first sentence of a message someone wrote themselves, short enough for a subject line. */
function subjectOf(text: string): string {
  const first = text.trim().split(/(?<=[.!?])\s|\n/)[0].replace(/\.+$/, "");
  return first.length <= 70 ? first : `${first.slice(0, 70).replace(/ [^ ]*$/, "")}…`;
}

export function render(template: string, scope: Json, message?: string | null): { subject: string; body: string } {
  const [subject, body] = message ? [subjectOf(message), message] : (TEMPLATES[template] ?? [template.replace(/_/g, " ").toLowerCase().replace(/^./, (x) => x.toUpperCase()), template]);
  const fill = (s: string) => s.replace(/\{\{\s*([\w.]+)\s*\}\}/g, (_, path: string) => String(path.split(".").reduce<unknown>((v, k) => (v as Json | null | undefined)?.[k], scope) ?? ""));
  return { subject: fill(subject), body: fill(body) };
}

export function scopeOf(trigger: Json, blackboard: Json): Json {
  const name = String(trigger.name || blackboard.contact_name || "there");
  return { trigger, blackboard, name, first_name: name.split(/\s+/)[0] };
}

/** What came in, then what each agent reported, as plain lines. */
export function teamUpdate(trigger: Json, done: [agent: string, summary: string][]): string {
  const label = (k: string) => k.replace(/_usd$/, "").replace(/_/g, " ").toLowerCase().replace(/^./, (x) => x.toUpperCase());
  const cameIn = Object.entries(trigger)
    .filter(([k, v]) => ["string", "number"].includes(typeof v) && String(v).trim() && !k.endsWith("_id"))
    .map(([k, v]) => `- ${label(k)}: ${k.endsWith("_usd") ? "$" : ""}${v}`);
  const soFar = done.filter(([, summary]) => summary).map(([agent, summary]) => `- ${agent}: ${summary}`);
  return [...(cameIn.length ? [["What came in:", ...cameIn]] : []), soFar.length ? ["So far:", ...soFar] : ["Nothing has been done yet."]].map((p) => p.join("\n")).join("\n\n");
}
