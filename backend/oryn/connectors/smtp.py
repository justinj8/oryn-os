"""Real email via SMTP (any provider). Enabled when SMTP_URL is set, e.g. smtp://user:pass@host:587."""

import asyncio
import ssl
import uuid
from email.message import EmailMessage
from urllib.parse import unquote, urlparse

from oryn.connectors.base import MessageDTO
from oryn.connectors.delivery import delivered, mark_delivered
from oryn.connectors.errors import NonRetryableConnectorError, RetryableConnectorError
from oryn.connectors.sandbox.messaging import SandboxMessaging

CHECK = "Whoever runs Oryn OS should check"


class MailError(Exception):
    """An email that didn't go. The message says why, in words for the person who set email up."""

    def __init__(self, message: str, *, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused  # this address will never work, so there is no use in trying again


def _why(e: BaseException, to: str, from_addr: str) -> MailError:
    import aiosmtplib as smtp

    if isinstance(e, smtp.SMTPAuthenticationError):
        return MailError(f"The mail server didn't accept the username and password. {CHECK} them in SMTP_URL.")
    if isinstance(e, smtp.SMTPRecipientsRefused | smtp.SMTPRecipientRefused):
        r = e.recipients[0] if isinstance(e, smtp.SMTPRecipientsRefused) else e
        return MailError(
            f"The mail server wouldn't take email for {to}. It said: {r.message[:200]}", refused=r.code >= 500
        )
    if isinstance(e, smtp.SMTPSenderRefused):
        return MailError(f"The mail server won't send email from {from_addr}. {CHECK} SMTP_FROM.")
    if isinstance(e, TimeoutError):
        return MailError(f"The mail server didn't answer in time. {CHECK} the address and port in SMTP_URL.")
    if isinstance(e, ssl.SSLError) or isinstance(e.__cause__, ssl.SSLError) or "certificate" in str(e).lower():
        return MailError(f"The mail server's security certificate isn't trusted. {CHECK} the address in SMTP_URL.")
    if isinstance(e, ValueError):  # after the certificate, which is one too
        return MailError(f"{to} isn't an address email can be sent to.", refused=True)
    if "STARTTLS" in str(e):
        return MailError(
            f"The mail server doesn't offer a secure connection. {CHECK} the port in SMTP_URL (587 usually works)."
        )
    if isinstance(e, OSError):
        return MailError(f"Couldn't reach the mail server. {CHECK} the address and port in SMTP_URL.")
    return MailError(f"The mail server didn't take the email. It said: {str(getattr(e, 'message', e))[:200]}")


class SmtpServer:
    def __init__(self, smtp_url: str, from_addr: str) -> None:
        u = urlparse(smtp_url)
        self.host, self.port = u.hostname or "localhost", u.port or (465 if u.scheme == "smtps" else 587)
        self.user, self.password = unquote(u.username or ""), unquote(u.password or "")
        self.tls = u.scheme == "smtps"
        self.from_addr = from_addr

    async def send(self, to: str, subject: str, body: str, key: str, within_s: float = 60) -> None:
        """Sends one email or raises ``MailError``. The same ``key`` gives the same Message-ID, so a mail program
        can tell that a second copy is the same email."""
        import aiosmtplib

        msg = EmailMessage()
        msg.set_content(body)
        try:
            msg["From"], msg["To"], msg["Subject"] = self.from_addr, to, " ".join(subject.split())
            msg["Message-ID"] = f"<{key.replace(':', '.')}@oryn>"
            async with asyncio.timeout(within_s):
                await aiosmtplib.send(
                    msg,
                    hostname=self.host,
                    port=self.port,
                    username=self.user or None,
                    password=self.password or None,
                    use_tls=self.tls,
                    start_tls=not self.tls,
                )
        except (aiosmtplib.SMTPException, OSError, ValueError) as e:
            raise _why(e, to, self.from_addr) from e


class SmtpMessaging:
    provider = "smtp"

    def __init__(self, smtp_url: str, from_addr: str, outbox: SandboxMessaging) -> None:
        self.server, self.outbox = SmtpServer(smtp_url, from_addr), outbox

    async def send_email(
        self, to: str, subject: str, body: str, idempotency_key: str, conversation_id: uuid.UUID | None = None
    ) -> MessageDTO:
        if (prior := await self.outbox._replay(idempotency_key)) is not None:
            return MessageDTO.model_validate(prior)
        if (sent := await delivered(self.outbox.tenant_id, idempotency_key)) is None:
            try:
                await self.server.send(to, subject, body, idempotency_key)
            except MailError as e:
                kind = NonRetryableConnectorError if e.refused else RetryableConnectorError
                raise kind(str(e), provider="smtp") from e
            sent = {"subject": subject, "body": body}
            await mark_delivered(self.outbox.tenant_id, idempotency_key, "smtp", sent)
        return await self.outbox.send_email(
            to, sent.get("subject", subject), sent.get("body", body), idempotency_key, conversation_id
        )
