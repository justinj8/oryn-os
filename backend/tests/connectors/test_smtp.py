"""Real email, against a mail server on this computer."""

import pytest

from oryn.connectors.smtp import MailError, SmtpServer


def _server(url: str) -> SmtpServer:
    return SmtpServer(url, "agents@acme.test")


async def test_an_email_arrives(mail) -> None:
    await _server(mail.url()).send("maria@acme.test", "Hello", "A line.\nAnother.", "k:1")
    (m,) = mail.mail
    assert (m["From"], m["To"], m["Subject"], m["Message-ID"]) == (
        "agents@acme.test",
        "maria@acme.test",
        "Hello",
        "<k.1@oryn>",
    )
    assert m.get_payload().split() == ["A", "line.", "Another."]


async def _why(server: SmtpServer, to: str = "maria@acme.test") -> MailError:
    with pytest.raises(MailError) as e:
        await server.send(to, "Hello", "Hi", "k", within_s=1)
    return e.value


async def test_a_failure_says_what_went_wrong_and_what_to_check(mail) -> None:
    wrong = await _why(_server(mail.url("wrong")))
    assert str(wrong) == (
        "The mail server didn't accept the username and password. Whoever runs Oryn OS should check them in SMTP_URL."
    )
    assert "wrong" not in str(wrong)  # never the password
    mail.refuses.add("gone@acme.test")
    refused = await _why(_server(mail.url()), "gone@acme.test")
    assert str(refused) == "The mail server wouldn't take email for gone@acme.test. It said: no such user"
    mail.offers_tls = False
    assert "secure connection" in str(await _why(_server(mail.url())))
    mail.answers = False
    assert "didn't answer in time" in str(await _why(_server(mail.url())))
    nobody = _server("smtp://localhost:1")
    assert str(await _why(nobody)) == (
        "Couldn't reach the mail server. Whoever runs Oryn OS should check the address and port in SMTP_URL."
    )


async def test_only_an_address_that_will_never_work_is_given_up_on(mail) -> None:
    mail.refuses.add("gone@acme.test")
    mail.greylists.add("later@acme.test")
    assert (await _why(_server(mail.url()), "gone@acme.test")).refused
    assert not (await _why(_server(mail.url()), "later@acme.test")).refused
    assert not (await _why(_server(mail.url("wrong")))).refused


async def test_an_untrusted_certificate_is_named(mail, monkeypatch) -> None:
    monkeypatch.delenv("SSL_CERT_FILE")
    assert "certificate" in str(await _why(_server(mail.url())))
