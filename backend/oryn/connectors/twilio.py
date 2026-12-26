"""Real SMS via Twilio. Enabled when TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN / TWILIO_FROM_NUMBER are set.

Every send is still recorded in the sandbox outbox (so the dashboard shows it) and keyed by the
idempotency key, and a separately committed delivery record means
a Temporal retry (even one that rolls the step back) never texts a customer twice."""

import asyncio
import uuid

from oryn.connectors.base import MessageDTO
from oryn.connectors.delivery import delivered, mark_delivered
from oryn.connectors.errors import ConnectorError
from oryn.connectors.sandbox.messaging import SandboxMessaging


class TwilioMessaging:
    provider = "twilio"

    def __init__(self, account_sid: str, auth_token: str, from_number: str, outbox: SandboxMessaging) -> None:
        from twilio.rest import Client

        self.client = Client(account_sid, auth_token)
        self.from_number = from_number
        self.outbox = outbox

    async def send_sms(
        self, to: str, body: str, idempotency_key: str, conversation_id: uuid.UUID | None = None
    ) -> MessageDTO:
        if (prior := await self.outbox._replay(idempotency_key)) is not None:
            return MessageDTO.model_validate(prior)
        from twilio.base.exceptions import TwilioRestException

        tenant_id = self.outbox.tenant_id
        if (sent := await delivered(tenant_id, idempotency_key)) is None:
            try:
                await asyncio.to_thread(self.client.messages.create, to=to, from_=self.from_number, body=body)
            except TwilioRestException as e:
                raise ConnectorError(str(e.msg), provider="twilio", status_code=e.status) from e
            sent = {"body": body}
            await mark_delivered(tenant_id, idempotency_key, "twilio", sent)
        return await self.outbox.send_sms(to, sent.get("body", body), idempotency_key, conversation_id)
