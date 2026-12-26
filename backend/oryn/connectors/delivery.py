"""Exactly-once guard for real outbound messages (Twilio SMS, SMTP email).

An agent step runs in one transaction that rolls back when Temporal retries the step. If the
"already sent" record lived in that transaction, a rollback would erase it and the retry would
text the customer again. So the delivery record is written in its own, separately committed
transaction, on the short-lived 'spans' pool (never the step pool), right after the provider
accepts the message. It keeps what was sent, so the record of a retried step shows the words the
customer really got rather than the ones the retry came up with.
"""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from oryn.core.db import tenant_session
from oryn.models import SbActionLog


def _key(idempotency_key: str) -> str:
    return f"{idempotency_key}:delivered"


async def delivered(tenant_id: uuid.UUID, idempotency_key: str) -> dict[str, Any] | None:
    """What an earlier attempt already sent under this key, or None if it's still to go."""
    async with tenant_session(tenant_id, pool="spans") as s:
        row = await s.execute(select(SbActionLog.result).where(SbActionLog.idempotency_key == _key(idempotency_key)))
        return row.scalar_one_or_none()


async def mark_delivered(tenant_id: uuid.UUID, idempotency_key: str, provider: str, sent: dict[str, Any]) -> None:
    async with tenant_session(tenant_id, pool="spans") as s:
        await s.execute(
            insert(SbActionLog)
            .values(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                tool=f"delivered:{provider}",
                idempotency_key=_key(idempotency_key),
                result=sent,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
        )
