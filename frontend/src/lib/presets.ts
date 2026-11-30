/** Scripted outside-world events. Used by the Simulators page and the command palette. */
export type Preset = { id: string; label: string; hint: string; type: string; payload: (slug: string | undefined) => Record<string, unknown> };

type LeadNeeds = { large: string; small: string };

/** What a simulated lead asks for, by workspace slug. Same verticals as the backend's traffic profiles
 * (backend/oryn/services/traffic.py), so an HVAC workspace never gets a dental lead. */
const LEAD_NEEDS: Record<string, LeadNeeds> = {
  northwind: { large: "heat pump install", small: "AC tune-up" },
  brightsmile: { large: "invisalign consult", small: "new patient cleaning" },
};
const GENERIC_NEEDS: LeadNeeds = { large: "ongoing service plan", small: "price quote" };

const needsFor = (slug: string | undefined): LeadNeeds => (slug && LEAD_NEEDS[slug]) || GENERIC_NEEDS;

export const PRESETS: Preset[] = [
  {
    id: "lead-discount",
    label: "New lead asking for a 15% discount",
    hint: "Sales qualifies, asks a manager about the discount, then hands off to scheduling.",
    type: "lead.created",
    payload: (slug) => ({
      name: "Dana Reyes",
      email: `dana.${Date.now()}@example.com`,
      phone: "+15550101",
      company: "Reyes Co",
      need: needsFor(slug).large,
      budget_usd: 8200,
      requested_discount_pct: 15,
      source: "web",
    }),
  },
  {
    id: "lead-small",
    label: "New lead with a small budget",
    hint: "Not qualified yet, so it goes to the nurture email.",
    type: "lead.created",
    payload: (slug) => ({ name: "Sam Patel", email: `sam.${Date.now()}@example.com`, need: needsFor(slug).small, budget_usd: 600, source: "web" }),
  },
  {
    id: "ticket-refund",
    label: "Support ticket: refund of $750",
    hint: "Over the admin threshold, so an admin has to approve it.",
    type: "ticket.created",
    payload: () => ({ name: "Ann Lee", email: "ann.lee@example.com", subject: "Refund", body: "Please refund $750 on INV-1001" }),
  },
  {
    id: "ticket-unknown-invoice",
    label: "Support ticket: refund on an invoice we can't find",
    hint: "Support can't find INV-1097, so it asks the team which invoice they meant, then carries on.",
    type: "ticket.created",
    payload: () => ({ name: "Marcus Johnson", email: "marcus.j@example.com", subject: "Refund", body: "Please refund $180 on INV-1097" }),
  },
  {
    id: "invoices-overdue",
    label: "Overdue invoices",
    hint: "The ops agent texts payment reminders.",
    type: "invoice.overdue",
    payload: () => ({}),
  },
  {
    id: "weekly-report",
    label: "Weekly report",
    hint: "The reporting agent queries the warehouse and emails a summary.",
    type: "schedule.weekly",
    payload: () => ({}),
  },
];
