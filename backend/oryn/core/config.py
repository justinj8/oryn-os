"""Runtime configuration. Every setting has an offline-friendly default."""

import base64
import binascii
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"

    database_url_app: str = "postgresql+asyncpg://oryn_app:oryn_app@localhost:55432/oryn"
    database_url_owner: str = "postgresql+asyncpg://oryn_owner:oryn_owner@localhost:55432/oryn"
    redis_url: str = "redis://localhost:56379/0"

    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    temporal_task_queue: str = "oryn-main"
    temporal_backfill_queue: str | None = None  # default: "<task queue>-backfill"

    # The defaults of these two are published in this file, so get_settings() refuses them when ENV=prod.
    jwt_secret: SecretStr = SecretStr("dev-only-change-me-oryn-jwt-secret-32b")
    jwt_ttl_minutes: int = 720
    # Fernet key for connector secrets; dev default is a fixed, documented, non-secret key.
    fernet_key: SecretStr = SecretStr("b3J5bi1kZXYtb25seS1mZXJuZXQta2V5LTMyYnl0ZXM=")

    # replay: every model runs on the offline Replay model. auto: each model goes to its provider
    # ("anthropic" is the older name for auto). See oryn/llm/catalog.py for the models.
    llm_provider: Literal["replay", "anthropic", "auto"] = "replay"
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    xai_api_key: SecretStr | None = None
    xai_base_url: str = "https://api.x.ai/v1"
    # Any OpenAI-compatible server for open-weight models: Ollama (http://localhost:11434/v1), vLLM, OpenRouter…
    open_models_base_url: str | None = None
    open_models_api_key: SecretStr | None = None
    open_model_aliases: dict[str, str] = {}  # JSON, e.g. {"open/gpt-oss-20b": "gpt-oss:20b"}
    # A model whose provider has no key: run it on the Replay model (labelled simulated), or fail clearly.
    llm_unconfigured: Literal["replay", "fail"] = "replay"
    default_model: str = "claude-opus-5-5"

    twilio_account_sid: str | None = None
    twilio_auth_token: SecretStr | None = None
    twilio_from_number: str | None = None
    smtp_url: str | None = None
    smtp_from: str = "agents@oryn.local"

    sandbox_failure_rate: float = 0.0
    sandbox_latency_ms: int = 0
    demo_time_scale: float = 1.0

    public_base_url: str = "http://localhost:8800"

    def provider_configured(self, provider: str) -> bool:
        return bool(
            {
                "anthropic": self.anthropic_api_key,
                "openai": self.openai_api_key,
                "xai": self.xai_api_key,
                "open": self.open_models_base_url,
            }.get(provider)
        )

    @property
    def effective_llm_provider(self) -> Literal["replay", "live"]:
        """live when real providers are switched on and at least one is configured."""
        if self.llm_provider != "replay" and any(
            self.provider_configured(p) for p in ("anthropic", "openai", "xai", "open")
        ):
            return "live"
        return "replay"


class InsecureSettings(RuntimeError):
    pass


def _is_fernet_key(value: str) -> bool:
    try:
        return len(base64.urlsafe_b64decode(value.encode())) == 32
    except (binascii.Error, ValueError):
        return False


def _require_own_secrets(s: Settings) -> None:
    """Anyone who has read this repository could sign in as anyone if production ran on its default secrets."""
    published = {name: Settings.model_fields[name].default.get_secret_value() for name in ("jwt_secret", "fernet_key")}
    jwt, fernet = s.jwt_secret.get_secret_value(), s.fernet_key.get_secret_value()
    missing = []
    if jwt == published["jwt_secret"] or len(jwt) < 32:
        missing.append('JWT_SECRET, made with: python -c "import secrets; print(secrets.token_urlsafe(48))"')
    if fernet == published["fernet_key"] or not _is_fernet_key(fernet):
        missing.append(
            "FERNET_KEY, made with: "
            'python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"'
        )
    if missing:
        raise InsecureSettings(
            "Oryn OS won't start with ENV=prod until it has its own secrets. Set these in .env or your host's "
            "settings, and keep them the same between restarts:\n  " + "\n  ".join(missing)
        )


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if s.env == "prod":
        _require_own_secrets(s)
    return s
