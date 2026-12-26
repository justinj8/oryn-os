"""Practice runs: what a tool with a side effect answers when it isn't really run.

The agent reads real data and decides for real, so the trace shows what it would do. Anything that
would send, book, charge, change a record or save a memory is answered with a plausible result that
says it wasn't done, with placeholder ids so the agent can carry on as if it had worked.
"""

import uuid
from typing import Any

NOTE = "Practice run: this wasn't really done. Carry on as if it worked."


def practice_id(idempotency_key: str) -> str:
    """A stable stand-in id (a real UUID, so the next tool call that names it still validates)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"oryn-practice:{idempotency_key}"))


def simulated_result(tool: str, args: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
    fake = practice_id(idempotency_key)
    out: dict[str, Any] = {"practice": True, "performed": False, "note": NOTE}
    if tool == "crm.upsert_contact":
        out["contact"] = {"id": fake, **args}
    elif tool == "crm.create_deal":
        out["deal"] = {"id": fake, "discount_pct": 0, "stage": "open", **args}
    elif tool == "crm.apply_discount":
        out["deal"] = {"id": args.get("deal_id"), "discount_pct": args.get("discount_pct")}
    elif tool == "calendar.book":
        keep = ("starts_at", "ends_at", "title", "contact_id")
        out |= {"id": fake, "status": "confirmed", **{k: args[k] for k in keep if k in args}}
    elif tool.startswith("messaging."):
        out["message"] = {"id": fake, "status": "not sent (practice)", **args}
    elif tool == "billing.create_invoice":
        out["invoice"] = {"id": fake, "status": "open", **args}
    elif tool == "billing.issue_refund":
        out["invoice"] = {"id": args.get("invoice_id"), "refunded_usd": args.get("amount_usd")}
    else:
        out["ok"] = True
    return out


def would_send(step_id: str, channel: str, to: list[str], subject: str, body: str) -> dict[str, Any]:
    """What a message step writes down instead of sending."""
    message = {"channel": channel, "to": to, "subject": subject, "body": body}
    return {"practice": True, "performed": False, "step": step_id, **message}


def declined_result() -> dict[str, Any]:
    """What an agent hears when the person asked says no, as it would in a real run."""
    return {"practice": True, "performed": False, "approved": False, "declined": True, "comment": "declined (practice)"}


def would_ask(min_role: str, tool: str, reasons: list[str]) -> str:
    who = {"operator": "an operator", "admin": "an admin", "owner": "the owner"}.get(min_role, min_role)
    why = f" ({'; '.join(reasons)})" if reasons else ""
    return f"practice: would ask {who} to approve {tool}{why}"
