"""A mail server on this computer that keeps what it is given, or refuses it on request. Nothing leaves the machine."""

import asyncio
import datetime
import email
import ssl
from contextlib import asynccontextmanager
from email.message import Message
from pathlib import Path
from urllib.parse import quote

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def make_certificate(folder: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    crt, pem = folder / "cert.pem", folder / "key.pem"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return crt, pem


class MailServer:
    def __init__(self, tls: ssl.SSLContext) -> None:
        self.tls = tls
        self.port = 0
        self.password = "right"
        self.refuses: set[str] = set()  # addresses it doesn't know
        self.greylists: set[str] = set()  # addresses it says to try again later for
        self.offers_tls = True
        self.answers = True
        self.tried = 0
        self.mail: list[Message] = []

    def url(self, password: str = "right") -> str:
        return f"smtp://oryn:{quote(password)}@localhost:{self.port}"

    def to(self, address: str) -> list[Message]:
        return [m for m in self.mail if m["To"] == address]

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        import base64

        async def say(line: str) -> None:
            writer.write(f"{line}\r\n".encode())
            await writer.drain()

        self.tried += 1
        if not self.answers:
            await reader.read()
            return
        await say("220 localhost ready")
        while line := (await reader.readline()).decode().strip():
            verb = line.split(" ")[0].upper()
            if verb == "EHLO":
                secured = writer.get_extra_info("sslcontext") is not None
                extra = "AUTH PLAIN" if secured else "STARTTLS" if self.offers_tls else "SIZE 1000000"
                await say(f"250-localhost\r\n250 {extra}")
            elif verb == "STARTTLS":
                await say("220 go ahead")
                await writer.start_tls(self.tls)
            elif verb == "AUTH":
                given = base64.b64decode(line.split(" ")[2]).decode().split("\0")[2]
                await say("235 welcome" if given == self.password else "535 bad username or password")
            elif verb == "RCPT":
                to = line.split("<")[1].split(">")[0]
                await say(
                    "550 no such user"
                    if to in self.refuses
                    else "451 try again later"
                    if to in self.greylists
                    else "250 ok"
                )
            elif verb == "DATA":
                await say("354 go on")
                body = await reader.readuntil(b"\r\n.\r\n")
                self.mail.append(email.message_from_bytes(body[:-3]))
                await say("250 kept")
            elif verb == "QUIT":
                await say("221 bye")
                break
            else:
                await say("250 ok")
        writer.close()


@asynccontextmanager
async def mail_server(folder: Path, port: int = 0):
    """``SSL_CERT_FILE`` must point at the certificate for a client to trust it (see the ``mail`` fixture)."""
    crt, pem = make_certificate(folder)
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.load_cert_chain(crt, pem)
    box = MailServer(tls)
    server = await asyncio.start_server(box.serve, "localhost", port)
    box.port = server.sockets[0].getsockname()[1]
    try:
        yield box
    finally:
        server.close()
