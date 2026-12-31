"""Cookie auth, login throttle, auth routes, and env config tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from lakegen.api.app import create_app
from lakegen.api.auth.client_ip import resolve_client_ip
from lakegen.api.auth.config import AuthConfig, parse_trusted_proxies
from lakegen.api.auth.cookie import CookieAuth
from lakegen.api.auth.throttle import LoginThrottle
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode


def _config(**overrides) -> AuthConfig:
    values = {
        "username": "admin",
        "password": "password",
        "secret": "test-secret",
    }
    values.update(overrides)
    return AuthConfig(**values)


def _client(auth: CookieAuth, runner=None, catalogs=None, peer=None) -> TestClient:
    from unittest.mock import MagicMock

    app = create_app(
        authenticator=auth,
        agent_runner=runner if runner is not None else MagicMock(),
        catalogs_service=catalogs if catalogs is not None else MagicMock(),
        cors_origins=[],
        max_in_flight_turns=2,
    )
    if peer is None:
        return TestClient(app)
    return TestClient(app, client=(peer, 50000))


# --- CookieAuth ---


def test_issue_and_verify_token() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    token, max_age = auth.issue_token("admin")
    assert max_age == 7 * 24 * 60 * 60
    principal = auth.principal_from_token(token)
    assert principal is not None
    assert principal.id == "admin"


def test_tokens_for_same_user_are_unique() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    first, _ = auth.issue_token("admin")
    second, _ = auth.issue_token("admin")
    assert first != second


def test_token_expires_after_seven_days() -> None:
    now = [1_000.0]
    auth = CookieAuth(_config(), clock=lambda: now[0])
    token, _ = auth.issue_token("admin")
    now[0] = 1_000.0 + 7 * 24 * 60 * 60 - 1
    assert auth.principal_from_token(token) is not None
    now[0] = 1_000.0 + 7 * 24 * 60 * 60
    assert auth.principal_from_token(token) is None


def test_token_rejects_tampering_wrong_secret_and_other_user() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    token, _ = auth.issue_token("admin")
    assert auth.principal_from_token(token + "x") is None
    assert auth.principal_from_token("not-a-token") is None
    assert (
        CookieAuth(_config(secret="other"), clock=lambda: 1_000.0).principal_from_token(
            token
        )
        is None
    )
    assert (
        CookieAuth(_config(username="bob"), clock=lambda: 1_000.0).principal_from_token(
            token
        )
        is None
    )


def test_non_ascii_token_is_rejected() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    assert auth.principal_from_token("\u00e9.AAAA") is None


def test_resolve_without_cookie_raises_unauthenticated() -> None:
    from starlette.requests import Request

    auth = CookieAuth(_config())
    request = Request({"type": "http", "headers": [], "method": "GET", "path": "/"})
    with pytest.raises(BaseError) as exc_info:
        auth.resolve(request)
    assert exc_info.value.code == ErrorCode.UNAUTHENTICATED


# --- Throttle ---


def test_throttle_blocks_after_five_failures_then_recovers() -> None:
    now = [100.0]
    throttle = LoginThrottle(clock=lambda: now[0])
    key = "ip:1.2.3.4"
    for _ in range(5):
        assert throttle.retry_after(key) == 0
        throttle.record_failure(key)
    assert throttle.retry_after(key) > 0
    now[0] += 15 * 60
    assert throttle.retry_after(key) == 0


def test_throttle_sweeps_expired_keys_without_reuse() -> None:
    now = [100.0]
    throttle = LoginThrottle(clock=lambda: now[0])
    for index in range(10):
        throttle.record_failure(("pair", "1.2.3.4", f"user{index}"))
    assert len(throttle._failures) == 10
    now[0] += 15 * 60
    throttle.record_failure(("pair", "1.2.3.4", "fresh"))
    assert list(throttle._failures) == [("pair", "1.2.3.4", "fresh")]


def test_throttle_key_cap_evicts_oldest_key() -> None:
    now = [100.0]
    throttle = LoginThrottle(max_keys=3, clock=lambda: now[0])
    for name in ("a", "b", "c", "d"):
        now[0] += 1
        throttle.record_failure(name)
    assert len(throttle._failures) == 3
    assert "a" not in throttle._failures
    assert set(throttle._failures) == {"b", "c", "d"}


def test_throttle_clear_resets_count() -> None:
    throttle = LoginThrottle(clock=lambda: 100.0)
    key = "ip:1.2.3.4"
    for _ in range(4):
        throttle.record_failure(key)
    throttle.clear(key)
    for _ in range(4):
        assert throttle.retry_after(key) == 0
        throttle.record_failure(key)
    assert throttle.retry_after(key) == 0


# --- Auth routes ---


def test_login_sets_cookie_and_me_returns_user() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    client = _client(auth)
    res = client.post(
        "/v1/auth/login", json={"username": "admin", "password": "password"}
    )
    assert res.status_code == 200
    assert res.json() == {"username": "admin"}
    set_cookie = res.headers["set-cookie"].lower()
    assert "lakegen_auth=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
    assert "path=/" in set_cookie
    assert "max-age=604800" in set_cookie
    assert "secure" not in set_cookie

    me = client.get("/v1/auth/me")
    assert me.status_code == 200
    assert me.json() == {"username": "admin"}


def test_login_secure_cookie_flag_comes_from_config() -> None:
    auth = CookieAuth(_config(cookie_secure=True), clock=lambda: 1_000.0)
    client = _client(auth)
    res = client.post(
        "/v1/auth/login", json={"username": "admin", "password": "password"}
    )
    assert res.status_code == 200
    assert "secure" in res.headers["set-cookie"].lower()


def test_login_wrong_password_returns_401_without_cookie() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    client = _client(auth)
    res = client.post("/v1/auth/login", json={"username": "admin", "password": "wrong"})
    assert res.status_code == 401
    assert res.json()["code"] == ErrorCode.UNAUTHENTICATED.value
    assert "set-cookie" not in res.headers


def test_protected_route_requires_login() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    client = _client(auth)
    res = client.get("/v1/catalogs")
    assert res.status_code == 401
    assert res.json()["code"] == ErrorCode.UNAUTHENTICATED.value


def test_expired_cookie_is_rejected() -> None:
    now = [1_000.0]
    auth = CookieAuth(_config(), clock=lambda: now[0])
    client = _client(auth)
    login = client.post(
        "/v1/auth/login", json={"username": "admin", "password": "password"}
    )
    assert login.status_code == 200
    now[0] += 7 * 24 * 60 * 60
    me = client.get("/v1/auth/me")
    assert me.status_code == 401


def test_logout_clears_cookie() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    client = _client(auth)
    client.post("/v1/auth/login", json={"username": "admin", "password": "password"})
    res = client.post("/v1/auth/logout")
    assert res.status_code == 204
    assert "lakegen_auth=" in res.headers["set-cookie"].lower()
    me = client.get("/v1/auth/me")
    assert me.status_code == 401


def test_session_owner_is_logged_in_username_and_ignores_x_user_header() -> None:
    from unittest.mock import MagicMock

    runner = MagicMock()
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    client = _client(auth, runner=runner)
    client.post("/v1/auth/login", json={"username": "admin", "password": "password"})
    res = client.get("/v1/sessions", headers={"X-User": "alice"})
    assert res.status_code == 200
    runner.list_sessions.assert_called_once_with(owner_id="admin", offset=0)


def test_login_throttle_returns_429_on_sixth_attempt() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    client = _client(auth)
    for _ in range(5):
        res = client.post(
            "/v1/auth/login", json={"username": "admin", "password": "wrong"}
        )
        assert res.status_code == 401
    res = client.post(
        "/v1/auth/login", json={"username": "admin", "password": "password"}
    )
    assert res.status_code == 429
    assert res.json()["code"] == ErrorCode.RATE_LIMITED.value
    assert int(res.headers["Retry-After"]) > 0


def test_one_client_lockout_does_not_block_other_clients() -> None:
    auth = CookieAuth(
        _config(trusted_proxies=parse_trusted_proxies("10.0.0.0/8")),
        clock=lambda: 1_000.0,
    )
    client = _client(auth, peer="10.0.0.1")
    for _ in range(5):
        res = client.post(
            "/v1/auth/login",
            json={"username": "admin", "password": "wrong"},
            headers={"X-Real-IP": "1.1.1.1"},
        )
        assert res.status_code == 401
    blocked = client.post(
        "/v1/auth/login",
        json={"username": "admin", "password": "password"},
        headers={"X-Real-IP": "1.1.1.1"},
    )
    assert blocked.status_code == 429
    other = client.post(
        "/v1/auth/login",
        json={"username": "admin", "password": "password"},
        headers={"X-Real-IP": "2.2.2.2"},
    )
    assert other.status_code == 200


def test_untrusted_peer_cannot_reset_limit_with_forwarded_headers() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    client = _client(auth, peer="203.0.113.9")
    for index in range(5):
        res = client.post(
            "/v1/auth/login",
            json={"username": "admin", "password": "wrong"},
            headers={
                "X-Real-IP": f"198.51.100.{index}",
                "X-Forwarded-For": f"192.0.2.{index}",
            },
        )
        assert res.status_code == 401
    blocked = client.post(
        "/v1/auth/login",
        json={"username": "admin", "password": "password"},
        headers={"X-Real-IP": "198.51.100.99", "X-Forwarded-For": "192.0.2.99"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["code"] == ErrorCode.RATE_LIMITED.value


def test_trusted_proxy_uses_client_from_forwarded_chain() -> None:
    from starlette.requests import Request

    proxies = parse_trusted_proxies("10.0.0.0/8")

    def _request(headers: dict[str, str], peer: str | None = "10.0.0.1") -> Request:
        raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        return Request(
            {
                "type": "http",
                "headers": raw,
                "method": "GET",
                "path": "/",
                "client": (peer, 50000) if peer is not None else None,
            }
        )

    # The proxy sets X-Real-IP to the real caller. Earlier XFF entries are forged.
    spoofed = _request(
        {
            "X-Real-IP": "203.0.113.5",
            "X-Forwarded-For": "198.51.100.1, 203.0.113.5",
        }
    )
    assert resolve_client_ip(spoofed, proxies) == "203.0.113.5"

    # X-Real-IP alone, and with a port.
    assert (
        resolve_client_ip(_request({"X-Real-IP": "203.0.113.5"}), proxies)
        == "203.0.113.5"
    )
    assert (
        resolve_client_ip(_request({"X-Forwarded-For": "203.0.113.5:4434"}), proxies)
        == "203.0.113.5"
    )

    # XFF chain with two trusted proxies: skip the inner proxy.
    proxies = parse_trusted_proxies("10.0.0.0/8, 10.0.0.2")
    chain = _request({"X-Forwarded-For": "203.0.113.5, 10.0.0.2"}, peer="10.0.0.1")
    assert resolve_client_ip(chain, proxies) == "203.0.113.5"

    # A forged XFF value to the left of the real client is ignored.
    forged = _request(
        {"X-Forwarded-For": "192.0.2.7, 203.0.113.5, 10.0.0.2"}, peer="10.0.0.1"
    )
    assert resolve_client_ip(forged, proxies) == "203.0.113.5"

    # A bad token stops the walk at the trusted hop (fail closed).
    bad = _request({"X-Forwarded-For": "not-an-ip"}, peer="10.0.0.1")
    assert resolve_client_ip(bad, proxies) == "10.0.0.1"

    # Untrusted peer: headers are ignored.
    direct = _request(
        {"X-Real-IP": "203.0.113.5", "X-Forwarded-For": "203.0.113.5"},
        peer="203.0.113.9",
    )
    assert resolve_client_ip(direct, proxies) == "203.0.113.9"

    # Empty trust list: headers are ignored even from a private peer.
    assert resolve_client_ip(spoofed, ()) == "10.0.0.1"


def test_health_stays_public() -> None:
    auth = CookieAuth(_config(), clock=lambda: 1_000.0)
    client = _client(auth)
    assert client.get("/health").status_code == 200


# --- Env config ---


def test_missing_env_fails_startup(monkeypatch) -> None:
    from unittest.mock import MagicMock

    monkeypatch.setattr("lakegen.api.app.load_dotenv", lambda *a, **k: False)
    monkeypatch.delenv("LAKEGEN_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("LAKEGEN_AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("LAKEGEN_AUTH_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="LAKEGEN_AUTH_USERNAME"):
        create_app(
            agent_runner=MagicMock(),
            catalogs_service=MagicMock(),
        )


def test_partial_env_fails_startup(monkeypatch) -> None:
    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", "admin")
    monkeypatch.setenv("LAKEGEN_AUTH_PASSWORD", "password")
    monkeypatch.delenv("LAKEGEN_AUTH_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="LAKEGEN_AUTH_SECRET"):
        AuthConfig.from_env()


def test_env_config_reads_secret_and_secure_flag(monkeypatch) -> None:
    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", "admin")
    monkeypatch.setenv("LAKEGEN_AUTH_PASSWORD", "password")
    monkeypatch.setenv("LAKEGEN_AUTH_SECRET", "s3cret")
    monkeypatch.setenv("LAKEGEN_AUTH_COOKIE_SECURE", "true")
    config = AuthConfig.from_env()
    assert config.username == "admin"
    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", " admin ")
    assert AuthConfig.from_env().username == "admin"
    assert config.password == "password"
    assert config.secret == "s3cret"
    assert config.cookie_secure is True

    monkeypatch.setenv("LAKEGEN_AUTH_COOKIE_SECURE", "false")
    assert AuthConfig.from_env().cookie_secure is False


def test_env_config_rejects_unusable_credentials(monkeypatch) -> None:
    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", "admin")
    monkeypatch.setenv("LAKEGEN_AUTH_PASSWORD", "password")
    monkeypatch.setenv("LAKEGEN_AUTH_SECRET", "s3cret")

    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", "   ")
    with pytest.raises(RuntimeError, match="LAKEGEN_AUTH_USERNAME"):
        AuthConfig.from_env()

    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", "a" * 201)
    with pytest.raises(RuntimeError, match="LAKEGEN_AUTH_USERNAME"):
        AuthConfig.from_env()

    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", " admin ")
    monkeypatch.setenv("LAKEGEN_AUTH_PASSWORD", "p" * 1025)
    with pytest.raises(RuntimeError, match="LAKEGEN_AUTH_PASSWORD"):
        AuthConfig.from_env()

    monkeypatch.setenv("LAKEGEN_AUTH_PASSWORD", "p" * 1024)
    config = AuthConfig.from_env()
    assert config.username == "admin"
    assert len(config.password) == 1024


def test_env_config_parses_trusted_proxies(monkeypatch) -> None:
    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", "admin")
    monkeypatch.setenv("LAKEGEN_AUTH_PASSWORD", "password")
    monkeypatch.setenv("LAKEGEN_AUTH_SECRET", "s3cret")
    monkeypatch.delenv("LAKEGEN_TRUSTED_PROXIES", raising=False)
    assert AuthConfig.from_env().trusted_proxies == ()

    monkeypatch.setenv("LAKEGEN_TRUSTED_PROXIES", " 10.0.0.0/8 , 172.28.0.0/16 , ")
    networks = AuthConfig.from_env().trusted_proxies
    assert len(networks) == 2
    assert str(networks[0]) == "10.0.0.0/8"
    assert str(networks[1]) == "172.28.0.0/16"

    monkeypatch.setenv("LAKEGEN_TRUSTED_PROXIES", "10.0.0.1")
    assert str(AuthConfig.from_env().trusted_proxies[0]) == "10.0.0.1/32"

    monkeypatch.setenv("LAKEGEN_TRUSTED_PROXIES", "10.0.0.0/8, nope")
    with pytest.raises(RuntimeError, match="LAKEGEN_TRUSTED_PROXIES"):
        AuthConfig.from_env()


def test_default_app_requires_database(monkeypatch) -> None:
    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", "admin")
    monkeypatch.setenv("LAKEGEN_AUTH_PASSWORD", "password")
    monkeypatch.setenv("LAKEGEN_AUTH_SECRET", "s3cret")
    monkeypatch.setenv("LAKEGEN_DATABASE_HOST", "")
    with pytest.raises(RuntimeError, match="LAKEGEN_DATABASE_HOST"):
        create_app(cors_origins=[])


def test_default_app_uses_env_auth(monkeypatch) -> None:
    from unittest.mock import MagicMock

    monkeypatch.setenv("LAKEGEN_AUTH_USERNAME", "admin")
    monkeypatch.setenv("LAKEGEN_AUTH_PASSWORD", "password")
    monkeypatch.setenv("LAKEGEN_AUTH_SECRET", "s3cret")
    monkeypatch.delenv("LAKEGEN_AUTH_COOKIE_SECURE", raising=False)
    app = create_app(
        agent_runner=MagicMock(),
        catalogs_service=MagicMock(),
        cors_origins=[],
    )
    client = TestClient(app)
    res = client.post(
        "/v1/auth/login", json={"username": "admin", "password": "password"}
    )
    assert res.status_code == 200
