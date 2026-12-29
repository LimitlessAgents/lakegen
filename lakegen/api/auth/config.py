"""Single-account login settings read from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass

ENV_USERNAME = "LAKEGEN_AUTH_USERNAME"
ENV_PASSWORD = "LAKEGEN_AUTH_PASSWORD"
ENV_SECRET = "LAKEGEN_AUTH_SECRET"
ENV_COOKIE_SECURE = "LAKEGEN_AUTH_COOKIE_SECURE"

COOKIE_NAME = "lakegen_auth"
TOKEN_TTL_SECONDS = 7 * 24 * 60 * 60
USERNAME_MAX_LENGTH = 200
PASSWORD_MAX_LENGTH = 1024
_MAX_FAILURES = 5
_FAILURE_WINDOW_SECONDS = 15 * 60

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in _TRUE_VALUES


@dataclass(frozen=True, slots=True)
class AuthConfig:
    """Credentials and cookie settings for the single LakeGen account."""

    username: str
    password: str
    secret: str
    cookie_secure: bool = False
    cookie_name: str = COOKIE_NAME
    token_ttl_seconds: int = TOKEN_TTL_SECONDS
    max_failures: int = _MAX_FAILURES
    failure_window_seconds: int = _FAILURE_WINDOW_SECONDS

    @classmethod
    def from_env(cls) -> AuthConfig:
        """Read auth settings. Missing values fail startup; there are no defaults."""
        missing = [
            name
            for name in (ENV_USERNAME, ENV_PASSWORD, ENV_SECRET)
            if not os.environ.get(name)
        ]
        if missing:
            names = ", ".join(missing)
            raise RuntimeError(
                f"Missing required auth environment variable(s): {names}."
            )
        # Login requests strip the username, so strip it here too.
        # Password and secret stay exact; spaces can be part of them.
        username = os.environ[ENV_USERNAME].strip()
        password = os.environ[ENV_PASSWORD]
        secret = os.environ[ENV_SECRET]
        # Reject settings that no login request could ever match.
        if not 1 <= len(username) <= USERNAME_MAX_LENGTH:
            raise RuntimeError(
                f"{ENV_USERNAME} must be 1 to {USERNAME_MAX_LENGTH} characters "
                "after trimming spaces."
            )
        if not 1 <= len(password) <= PASSWORD_MAX_LENGTH:
            raise RuntimeError(
                f"{ENV_PASSWORD} must be 1 to {PASSWORD_MAX_LENGTH} characters."
            )
        return cls(
            username=username,
            password=password,
            secret=secret,
            cookie_secure=_parse_bool(os.environ.get(ENV_COOKIE_SECURE, "false")),
        )
