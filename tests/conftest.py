"""Shared fixtures: an isolated valid config + env for building Settings."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_YAML = PROJECT_ROOT / "config" / "settings.yaml.example"
# The example's contact address is a placeholder the loader refuses; a copy has to replace it, as
# a real one does.
EXAMPLE_CONTACT = "you@example.com"
TEST_CONTACT = "owner@example.org"


@pytest.fixture
def valid_yaml(tmp_path: Path) -> Path:
    """A copy of the shipped example settings in a temp dir, with its contact address filled in."""
    text = EXAMPLE_YAML.read_text(encoding="utf-8")
    assert EXAMPLE_CONTACT in text
    dst = tmp_path / "settings.yaml"
    dst.write_text(text.replace(EXAMPLE_CONTACT, TEST_CONTACT), encoding="utf-8")
    return dst


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    """A minimal valid .env with the required IBKR_ACCOUNT_ID."""
    dst = tmp_path / ".env"
    dst.write_text("IBKR_ACCOUNT_ID=DU1000001\nLOG_LEVEL=INFO\n", encoding="utf-8")
    return dst


@pytest.fixture
def write_yaml(tmp_path: Path) -> Callable[[str], Path]:
    """Factory: write arbitrary YAML text to a temp settings file."""

    def _write(text: str) -> Path:
        dst = tmp_path / "custom_settings.yaml"
        dst.write_text(text, encoding="utf-8")
        return dst

    return _write


@pytest.fixture(autouse=True)
def _no_keys_from_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings read keys from the process environment before the file a test writes: a key
    exported in the shell — `set -a; source .env` — would turn sources on in every test; and the
    selection's client id, which the tests take as its default unless they set it."""
    for name in ("ALPHAVANTAGE_API_KEY", "TIINGO_API_KEY", "IBKR_SELECTION_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
