"""Which parts of a held action a reviewer may change before approving it.

Approve-with-edits lets a manager say "yes, but 10% rather than 15%" without bouncing the decision
back to the agent. The edit must stay the *same* action: a reviewer may tune amounts, percentages and
wording, but may not point the action at a different record (any ``id`` / ``*_id`` field) or a
different recipient (``to``, ``email``, ``phone``, ``cc``, an address, …), add arguments the agent
never proposed, or touch structured values. The service layer then re-validates the edited arguments
against the tool's schema and re-runs the approval policy for the reviewer's role.
"""

import re
from typing import Any

# Fields that say *which* record or *who*: changing one would make it a different action.
_IDENTIFIER = re.compile(
    r"(^|_)id$|^idempotency_key$"
    r"|(^|_)(to|cc|bcc|email|phone|address|recipients?|url|webhook)$",
)


class EditError(ValueError):
    pass


def is_identifier(field: str) -> bool:
    return bool(_IDENTIFIER.search(field))


def editable_fields(args: dict[str, Any]) -> list[str]:
    """The argument names a reviewer may change: scalar values that don't identify a record or recipient."""
    return [
        k for k, v in args.items() if not is_identifier(k) and (v is None or isinstance(v, str | int | float | bool))
    ]


def apply_edits(original: dict[str, Any], edited: dict[str, Any]) -> dict[str, Any]:
    """The arguments to run: ``original`` with ``edited`` applied. Omitted keys keep their value."""
    added = sorted(set(edited) - set(original))
    if added:
        raise EditError(f"cannot add arguments the agent did not propose: {', '.join(added)}")
    allowed = set(editable_fields(original))
    locked = sorted(k for k, v in edited.items() if v != original[k] and k not in allowed)
    if locked:
        raise EditError(f"these arguments cannot be edited: {', '.join(locked)}")
    return {**original, **edited}
