"""Production refuses the secrets that are published in this repository; everywhere else needs no setup."""

import base64

import pytest

from oryn.api.app import create_app
from oryn.core.config import InsecureSettings, get_settings

GOOD_JWT = "x9" * 24
GOOD_FERNET = base64.urlsafe_b64encode(bytes(range(32))).decode()


@pytest.fixture
def start(monkeypatch):
    """Start the API process with this environment, as uvicorn would."""

    def _start(**env: str):
        for name in ("ENV", "JWT_SECRET", "FERNET_KEY"):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()
        return create_app()

    yield _start
    monkeypatch.undo()
    get_settings.cache_clear()


def test_production_will_not_start_with_the_published_secrets(start) -> None:
    with pytest.raises(InsecureSettings) as e:
        start(ENV="prod")
    said = str(e.value)
    assert "JWT_SECRET" in said and "FERNET_KEY" in said and "python -c" in said


@pytest.mark.parametrize("weak", ["", "short"])
def test_a_blank_or_short_secret_is_no_better(start, weak) -> None:
    with pytest.raises(InsecureSettings) as e:
        start(ENV="prod", JWT_SECRET=weak, FERNET_KEY=GOOD_FERNET)
    assert "JWT_SECRET" in str(e.value) and "FERNET_KEY" not in str(e.value)
    with pytest.raises(InsecureSettings) as e:
        start(ENV="prod", JWT_SECRET=GOOD_JWT, FERNET_KEY=weak)
    assert "FERNET_KEY" in str(e.value) and "JWT_SECRET" not in str(e.value)


def test_production_starts_with_its_own_secrets(start) -> None:
    assert start(ENV="prod", JWT_SECRET=GOOD_JWT, FERNET_KEY=GOOD_FERNET).title == "Oryn OS"


def test_local_development_needs_no_setup(start) -> None:
    assert start().title == "Oryn OS"


def test_the_message_gives_commands_that_make_a_working_secret(start) -> None:
    import re
    import subprocess
    import sys

    with pytest.raises(InsecureSettings) as e:
        start(ENV="prod")
    made = [
        subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
        for code in re.findall(r'python -c "(.+)"', str(e.value))
    ]
    assert start(ENV="prod", JWT_SECRET=made[0], FERNET_KEY=made[1]).title == "Oryn OS"
