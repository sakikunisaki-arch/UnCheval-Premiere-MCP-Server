"""Port and shared token. Both sides must use the same values."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

HOST = "127.0.0.1"  # Fixed on purpose: the bridge must never be reachable from another machine.
DEFAULT_PORT = 47653
MIN_TOKEN_LENGTH = 16


class SettingsError(ValueError):
    """The port or token cannot be used."""


@dataclass(frozen=True)
class Settings:
    port: int
    token: str = field(repr=False)  # Never let the token reach a log line through repr().


def token_path() -> Path:
    return Path.home() / ".uncheval-premiere-mcp" / "token"


def _read_port() -> int:
    raw = os.environ.get("PREMIERE_MCP_PORT")
    if raw is None or raw == "":
        return DEFAULT_PORT
    if not (raw.isascii() and raw.isdigit()) or not 1024 <= int(raw) <= 65535:
        raise SettingsError("PREMIERE_MCP_PORT must be a whole number from 1024 to 65535.")
    return int(raw)


def _check_token(token: str, source: str) -> str:
    if len(token) < MIN_TOKEN_LENGTH or not token.isascii() or any(c.isspace() for c in token):
        raise SettingsError(
            f"The token in {source} must be at least {MIN_TOKEN_LENGTH} ASCII characters without spaces."
        )
    return token


def _read_or_create_token(path: Path) -> str:
    """Create the token once. O_EXCL keeps two servers starting together from writing two tokens."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _check_token(path.read_text(encoding="ascii", errors="replace").strip(), str(path))
    token = secrets.token_urlsafe(32)
    with os.fdopen(descriptor, "w", encoding="ascii") as file:
        file.write(token + "\n")
    return token


def load_settings() -> Settings:
    port = _read_port()
    token = os.environ.get("PREMIERE_MCP_TOKEN")
    if token is not None:  # An empty value is a mistake, not a request to run without a token.
        return Settings(port, _check_token(token, "PREMIERE_MCP_TOKEN"))
    return Settings(port, _read_or_create_token(token_path()))
