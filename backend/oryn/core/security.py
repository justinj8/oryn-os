"""Password hashing, JWTs and API keys."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from oryn.core.config import get_settings

_hasher = PasswordHasher()
API_KEY_PREFIX = "oryn_"
DEVICE_DAYS = 180


class AuthError(Exception):
    pass


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def create_access_token(user_id: uuid.UUID, issued_at: datetime | None = None) -> str:
    s = get_settings()
    at = issued_at or datetime.now(UTC)
    # Fractions of a second matter: a password change ends the sign-ins made just before it, not the one it makes.
    payload = {"sub": str(user_id), "iat": at.timestamp(), "exp": at + timedelta(minutes=s.jwt_ttl_minutes)}
    return jwt.encode(payload, s.jwt_secret.get_secret_value(), algorithm="HS256")


def decode_access_token(token: str) -> tuple[uuid.UUID, datetime]:
    """Who signed in, and when."""
    try:
        payload = jwt.decode(token, get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"])
        return uuid.UUID(payload["sub"]), datetime.fromtimestamp(payload["iat"], UTC)
    except (jwt.PyJWTError, KeyError, ValueError) as e:
        raise AuthError("invalid token") from e


def create_device_token(email: str) -> str:
    """Marks a browser this person has signed in from. It only sorts sign-in tries (see core/throttle.py): having no
    ``sub``, it can't be used to sign in."""
    exp = datetime.now(UTC) + timedelta(days=DEVICE_DAYS)
    payload = {"device": secrets.token_hex(16), "email": email, "exp": exp}
    return jwt.encode(payload, get_settings().jwt_secret.get_secret_value(), algorithm="HS256")


def read_device_token(token: str | None, email: str) -> str | None:
    """The browser's id, if it has signed in as this person before."""
    try:
        payload = jwt.decode(token or "", get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return payload.get("device") if payload.get("email") == email else None


def hash_api_key(full_key: str) -> str:
    return hashlib.sha256(full_key.encode()).hexdigest()


def generate_invite_token() -> tuple[str, str]:
    """Returns (token, token_hash). Only the hash is stored."""
    token = secrets.token_urlsafe(32)
    return token, hash_invite_token(token)


def hash_invite_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    """Returns (full_key, prefix, key_hash). Only the hash is stored."""
    prefix = secrets.token_hex(4)
    full = f"{API_KEY_PREFIX}{prefix}_{secrets.token_urlsafe(24)}"
    return full, prefix, hash_api_key(full)


def parse_api_key_prefix(full_key: str) -> str | None:
    if not full_key.startswith(API_KEY_PREFIX):
        return None
    parts = full_key[len(API_KEY_PREFIX) :].split("_", 1)
    return parts[0] if len(parts) == 2 and len(parts[0]) == 8 else None
