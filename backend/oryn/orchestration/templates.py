import re
from typing import Any

TEMPLATES: dict[str, tuple[str, str]] = {
    "nurture": (
        "Thanks for reaching out, {{first_name}}",
        "Hi {{first_name}}, thanks for your interest! We'll send a few helpful resources and follow up "
        "when you're ready to talk.",
    ),
    "follow_up": (
        "Following up, {{first_name}}",
        "Hi {{first_name}}, just checking in on your recent request. Reply any time.",
    ),
    "appointment_reminder": (
        "Appointment reminder",
        "Hi {{first_name}}, a reminder about your upcoming appointment. Reply to reschedule.",
    ),
    "payment_reminder": ("Payment reminder", "Hi {{first_name}}, a friendly reminder that an invoice is past due."),
    "thank_you": ("Thank you!", "Hi {{first_name}}, thank you for choosing us."),
    # For the team, not a customer: what this run is about and what the agents have done so far.
    "team_update": ("{{run_title}}", "{{run_title}}\n\n{{update}}"),
}
TEAM_TEMPLATES = {"team_update"}

_VAR = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


def _lookup(scope: dict[str, Any], path: str) -> str:
    cur: Any = scope
    for part in path.split("."):
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(part)
    return "" if cur is None else str(cur)


def is_known(template: str) -> bool:
    """A ready-made message, or (in older workflows) the text itself typed where the name goes."""
    return template in TEMPLATES or " " in template.strip() or "{{" in template


def _subject(text: str) -> str:
    """The first sentence of a message someone wrote themselves, short enough for a subject line."""
    first = re.split(r"(?<=[.!?])\s|\n", text.strip(), maxsplit=1)[0].rstrip(".")
    return first if len(first) <= 70 else first[:70].rsplit(" ", 1)[0] + "…"


def render(template: str, scope: dict[str, Any], message: str | None = None) -> tuple[str, str]:
    """(subject, body) of a ready-made message, or of ``message``, the person's own words."""
    if message is not None:
        subject, body = _subject(message), message
    else:
        subject, body = TEMPLATES.get(template, (template.replace("_", " ").capitalize(), template))
    return _VAR.sub(lambda m: _lookup(scope, m.group(1)), subject), _VAR.sub(lambda m: _lookup(scope, m.group(1)), body)


def notification_scope(trigger: dict[str, Any], blackboard: dict[str, Any]) -> dict[str, Any]:
    name = trigger.get("name") or blackboard.get("contact_name") or "there"
    return {"trigger": trigger, "blackboard": blackboard, "first_name": str(name).split()[0], "name": name}


def team_update(trigger: dict[str, Any], done: list[tuple[str, str]]) -> str:
    """What came in, then what each agent reported, as plain lines."""
    came_in = [
        f"- {k.removesuffix('_usd').replace('_', ' ').capitalize()}: {'$' if k.endswith('_usd') else ''}{v}"
        for k, v in trigger.items()
        if isinstance(v, str | int | float) and not isinstance(v, bool) and str(v).strip() and not k.endswith("_id")
    ]
    so_far = [f"- {agent}: {summary}" for agent, summary in done if summary]
    parts = [["What came in:", *came_in]] if came_in else []
    parts.append(["So far:", *so_far] if so_far else ["Nothing has been done yet."])
    return "\n\n".join("\n".join(p) for p in parts)
