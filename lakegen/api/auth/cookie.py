"""Signed-cookie authenticator for the single LakeGen account."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable

from starlette.requests import Request

from lakegen.api.auth.authenticator import Principal
from lakegen.api.auth.config import AuthConfig
from lakegen.api.auth.throttle import LoginThrottle
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class CookieAuth:
    """Authenticator that verifies a signed, HttpOnly session cookie."""

    def __init__(
        self,
        config: AuthConfig,
        *,
        throttle: LoginThrottle | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._clock = clock
        self._throttle = (
            throttle
            if throttle is not None
            else LoginThrottle(
                max_failures=config.max_failures,
                window_seconds=config.failure_window_seconds,
                clock=clock,
            )
        )

    @classmethod
    def from_env(cls) -> CookieAuth:
        return cls(AuthConfig.from_env())

    @property
    def config(self) -> AuthConfig:
        return self._config

    @property
    def throttle(self) -> LoginThrottle:
        return self._throttle

    @property
    def cookie_name(self) -> str:
        return self._config.cookie_name

    def check_credentials(self, username: str, password: str) -> bool:
        """Compare both fields in constant time; both are always checked."""
        expected_user = self._config.username.encode("utf-8")
        expected_password = self._config.password.encode("utf-8")
        user_ok = hmac.compare_digest(username.encode("utf-8"), expected_user)
        password_ok = hmac.compare_digest(password.encode("utf-8"), expected_password)
        return bool(user_ok & password_ok)

    def _sign(self, payload_part: str) -> bytes:
        return hmac.new(
            self._config.secret.encode("utf-8"),
            payload_part.encode("ascii"),
            hashlib.sha256,
        ).digest()

    def issue_token(
        self, username: str, *, now: float | None = None
    ) -> tuple[str, int]:
        """Create a signed token with a random session id."""
        issued_at = int(self._clock() if now is None else now)
        payload = {
            "sub": username,
            "sid": secrets.token_urlsafe(16),
            "iat": issued_at,
            "exp": issued_at + self._config.token_ttl_seconds,
        }
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        payload_part = _b64encode(raw)
        token = f"{payload_part}.{_b64encode(self._sign(payload_part))}"
        return token, self._config.token_ttl_seconds

    def principal_from_token(
        self, token: str, *, now: float | None = None
    ) -> Principal | None:
        """Return the principal for a valid token, else ``None``."""
        if not token or not token.isascii() or token.count(".") != 1:
            return None
        payload_part, signature_part = token.split(".", 1)
        try:
            signature = _b64decode(signature_part)
        except (binascii.Error, ValueError):
            return None
        if not hmac.compare_digest(signature, self._sign(payload_part)):
            return None
        try:
            payload = json.loads(_b64decode(payload_part))
        except (binascii.Error, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        subject = payload.get("sub")
        expires_at = payload.get("exp")
        session_id = payload.get("sid")
        if not isinstance(subject, str) or not isinstance(session_id, str):
            return None
        if not isinstance(expires_at, int):
            return None
        if subject != self._config.username:
            return None
        current = int(self._clock() if now is None else now)
        if expires_at <= current:
            return None
        return Principal(id=subject, display_name=subject)

    def resolve(self, request: Request) -> Principal:
        token = request.cookies.get(self.cookie_name)
        principal = self.principal_from_token(token) if token else None
        if principal is None:
            raise BaseError(ErrorCode.UNAUTHENTICATED, "Authentication required.")
        return principal
