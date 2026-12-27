"""Starting points for a new agent: the five built-in kinds, plus a few common jobs built on them."""

from dataclasses import dataclass

from oryn.models import AgentRole, Autonomy


@dataclass(frozen=True)
class AgentTemplate:
    id: str
    name: str
    role: AgentRole  # what it's built on
    description: str
    allowed_tools: tuple[str, ...]
    autonomy: Autonomy
    instructions: str
    example_goal: str
    keywords: tuple[str, ...]  # words that point the offline drafter at this template


TEMPLATES: tuple[AgentTemplate, ...] = (
    AgentTemplate(
        id="sales",
        name="Sales",
        role=AgentRole.sales,
        description="Qualifies new leads and turns them into deals.",
        allowed_tools=("crm.*", "docs.search"),
        autonomy=Autonomy.act_with_approval,
        instructions="Qualify on budget and need. Never promise a discount yourself; ask first.",
        example_goal="Qualify Dana Reyes, who wants a heat pump installed, and propose a quote.",
        keywords=("lead", "quote", "deal", "prospect", "sell", "sales", "pricing", "upsell"),
    ),
    AgentTemplate(
        id="support",
        name="Support",
        role=AgentRole.support,
        description="Answers customer questions from the knowledge base.",
        allowed_tools=("docs.search", "db.query", "billing.*", "crm.find_contact", "messaging.send_email"),
        autonomy=Autonomy.act_with_approval,
        instructions="Answer only from the knowledge base. Refunds follow the refund policy.",
        example_goal="A customer asks whether unused parts can be refunded.",
        keywords=("question", "ticket", "support", "help", "complaint", "customer service", "policy"),
    ),
    AgentTemplate(
        id="scheduler",
        name="Scheduler",
        role=AgentRole.scheduler,
        description="Books, moves and confirms appointments.",
        allowed_tools=("calendar.*", "messaging.*", "crm.get_contact"),
        autonomy=Autonomy.act_with_approval,
        instructions="Book inside business hours and confirm every booking by text.",
        example_goal="Book Dana Reyes a consultation next week and text her the time.",
        keywords=("book", "appointment", "calendar", "schedule", "reschedule", "visit", "slot", "meeting"),
    ),
    AgentTemplate(
        id="reporting",
        name="Reporting",
        role=AgentRole.reporting,
        description="Sends summaries of how the business is doing.",
        allowed_tools=("db.query", "messaging.send_email"),
        autonomy=Autonomy.act_with_approval,
        instructions="Lead with what changed since last time. Keep it to five lines and real numbers.",
        example_goal="Email the owner a summary of this week's leads, bookings and revenue.",
        keywords=("report", "summary", "numbers", "metrics", "kpi", "digest", "revenue", "dashboard"),
    ),
    AgentTemplate(
        id="ops",
        name="Billing ops",
        role=AgentRole.ops,
        description="Chases overdue invoices and keeps billing tidy.",
        allowed_tools=("billing.*", "crm.get_contact", "messaging.send_sms"),
        autonomy=Autonomy.act_with_approval,
        instructions="Be polite and specific: the invoice, the amount and the due date.",
        example_goal="Find invoices more than 14 days overdue and send a polite reminder.",
        keywords=("invoice", "billing", "payment", "overdue", "refund", "bill"),
    ),
    AgentTemplate(
        id="collections",
        name="Collections",
        role=AgentRole.ops,
        description="Follows up on overdue invoices by email and text, firmly but politely.",
        allowed_tools=(
            "billing.list_overdue",
            "crm.get_contact",
            "crm.add_note",
            "messaging.send_email",
            "messaging.send_sms",
        ),
        autonomy=Autonomy.act_with_approval,
        instructions=(
            "Start friendly. On a second reminder, name the amount and the due date. Never threaten. "
            "Note every contact on the customer's record. Offer a payment plan only if a person agrees."
        ),
        example_goal="Chase every invoice more than 30 days overdue.",
        keywords=(
            "collect",
            "collections",
            "chase",
            "debt",
            "owe",
            "owed",
            "unpaid",
            "late payment",
            "overdue",
            "invoice",
        ),
    ),
    AgentTemplate(
        id="receptionist",
        name="Receptionist",
        role=AgentRole.scheduler,
        description="Greets new callers and messages, finds out what they need, and books them in.",
        allowed_tools=(
            "crm.find_contact",
            "crm.upsert_contact",
            "calendar.*",
            "messaging.send_sms",
            "docs.search",
        ),
        autonomy=Autonomy.act_with_approval,
        instructions="Find out who they are and what they need before booking. Answer hours and prices from the docs.",
        example_goal="A new caller wants their furnace looked at this week.",
        keywords=("receptionist", "front desk", "greet", "caller", "intake", "inbound", "phone"),
    ),
    AgentTemplate(
        id="winback",
        name="Win-back",
        role=AgentRole.sales,
        description="Reaches out to past customers who've gone quiet with a timely offer.",
        allowed_tools=("crm.list_deals", "crm.get_contact", "crm.add_note", "messaging.send_email"),
        autonomy=Autonomy.act_with_approval,
        instructions="One short, personal email per customer. Mention their last job. Never discount on your own.",
        example_goal="Email customers whose last service was over a year ago about a tune-up.",
        keywords=("win back", "winback", "lapsed", "past customer", "re-engage", "reactivate", "gone quiet"),
    ),
    AgentTemplate(
        id="knowledge",
        name="Knowledge helper",
        role=AgentRole.support,
        description="Drafts answers from the knowledge base for a person to send.",
        allowed_tools=("docs.search", "crm.find_contact", "messaging.send_email"),
        autonomy=Autonomy.suggest,
        instructions="Quote the policy you relied on. If the docs don't answer it, say so instead of guessing.",
        example_goal="Draft a reply to a customer asking about the maintenance plan.",
        keywords=("draft", "knowledge", "faq", "answers", "kb"),
    ),
)

BY_ID = {t.id: t for t in TEMPLATES}
BY_ROLE = {t.role: t for t in TEMPLATES if t.id == t.role.value}
