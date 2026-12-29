"""Login, logout, and current-account routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse

from lakegen.api.auth.authenticator import Principal
from lakegen.api.auth.client_ip import resolve_client_ip
from lakegen.api.auth.cookie import CookieAuth
from lakegen.api.deps import get_auth_service, require_principal
from lakegen.api.errors import error_response
from lakegen.api.responses import SERVICE_ERROR_RESPONSES
from lakegen.api.schema import LoginRequest, MeResponse
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode

router = APIRouter(
    prefix="/v1/auth",
    tags=["auth"],
    responses=SERVICE_ERROR_RESPONSES,
)


def _throttle_keys(
    request: Request, auth: CookieAuth, username: str
) -> tuple[tuple[object, ...], ...]:
    # Both keys include the client, so one client cannot block other clients.
    # The client address trusts forwarded headers only from trusted proxies.
    ip = resolve_client_ip(request, auth.config.trusted_proxies)
    return (("ip", ip), ("pair", ip, username))


@router.post("/login", response_model=MeResponse)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    auth: CookieAuth = Depends(get_auth_service),
) -> MeResponse | JSONResponse:
    keys = _throttle_keys(request, auth, body.username)
    wait = auth.throttle.retry_after(*keys)
    if wait > 0:
        return error_response(
            ErrorCode.RATE_LIMITED,
            f"Too many failed sign-in attempts. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )
    if not auth.check_credentials(body.username, body.password):
        auth.throttle.record_failure(*keys)
        raise BaseError(ErrorCode.UNAUTHENTICATED, "Invalid username or password.")
    auth.throttle.clear(*keys)
    token, max_age = auth.issue_token(body.username)
    response.set_cookie(
        key=auth.cookie_name,
        value=token,
        max_age=max_age,
        path="/",
        httponly=True,
        secure=auth.config.cookie_secure,
        samesite="lax",
    )
    return MeResponse(username=body.username)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    response: Response,
    auth: CookieAuth = Depends(get_auth_service),
) -> Response:
    response.delete_cookie(
        key=auth.cookie_name,
        path="/",
        httponly=True,
        secure=auth.config.cookie_secure,
        samesite="lax",
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=MeResponse)
def me(principal: Principal = Depends(require_principal)) -> MeResponse:
    return MeResponse(username=principal.id)
