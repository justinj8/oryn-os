"""What happens when nobody answers a request.

Everything here is pure and deterministic on purpose: it is called from *inside Temporal workflow code*, which must
replay identically after a crash. It can't read the clock, the database or random state — so the workflow passes in
everything it needs.

Behaviour: walk up a role ladder (operator → admin → owner), doubling the wait at each rung so senior people are
interrupted less often. Then:

* **Nothing is turned down before people had a fair chance to see it.** The last people asked get at least a day from
  the moment the request reached them (``final_wait_seconds``), nights included. Before that, only who is asked changes.
* A request with a safe answer then takes it: an action or approval step is rejected, a failed step or a spent budget
  stops. Rejecting (rather than auto-approving) is the safe default: a stalled approval means the agent continues
  *without* the risky action, and the decision is recorded with its reason.
* A request without one, such as an agent's question or a customer waiting for a reply, is never answered by a timer.
  It stays with the last people asked until one of them deals with it or the run ends.
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from oryn.core.tenancy import Role
from oryn.models import RequestKind

DAY = 86400
# The kinds that "no" is a safe answer to. Listed, so that a kind added later waits for a person by default.
LAPSES = frozenset({RequestKind.action, RequestKind.gate, RequestKind.failure, RequestKind.budget})


class EscalationPolicy(BaseModel):
    timeout_seconds: int = 3600
    ladder: tuple[Role, ...] = (Role.operator, Role.admin, Role.owner)
    # The least the last people asked get before a request lapses. Left out when it's the default, so definitions stored
    # before this existed read back as they were.
    final_wait_seconds: int = Field(DAY, ge=0, exclude_if=lambda v: v == DAY)


@dataclass(frozen=True)
class EscalationDecision:
    action: Literal["escalate", "auto_reject"]
    next_role: Role | None
    timeout_seconds: int | None
    reason: str


def next_escalation(current_role: Role, level: int, policy: EscalationPolicy) -> EscalationDecision:
    higher = [r for r in policy.ladder if r.rank > current_role.rank]
    if not higher:
        return EscalationDecision("auto_reject", None, None, f"no decision after {level} escalations")
    nxt = min(higher, key=lambda r: r.rank)
    return EscalationDecision(
        "escalate",
        nxt,
        policy.timeout_seconds * 2**level,
        f"no decision from {current_role.value} within the time limit; escalated to {nxt.value}",
    )


def wait_seconds(role: Role, seconds: int, policy: EscalationPolicy) -> int:
    """How long the people at ``role`` really get, given the ladder's own ``seconds`` for them."""
    if any(r.rank > role.rank for r in policy.ladder):
        return seconds
    return max(seconds, policy.final_wait_seconds)


def may_lapse(kind: str) -> bool:
    return kind in LAPSES
