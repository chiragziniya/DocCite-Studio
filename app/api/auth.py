"""Setup, login, logout and password change."""

from fastapi import APIRouter, Depends, Request, Response

from app.dependencies import (
    DbDep,
    OwnerDep,
    ServicesDep,
    cookie_name,
    require_preauth_csrf,
    session_cookie,
)
from app.errors import AppError
from app.schemas import LoginRequest, PasswordRequest, SetupRequest, StatusOut
from app.security import tokens_match
from app.services import auth as auth_service
from app.services.container import Services

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _client(request: Request, action: str) -> str:
    return f"{action}:{request.client.host if request.client else 'unknown'}"


def _set_session_cookie(response: Response, services: Services, token: str) -> None:
    response.set_cookie(
        cookie_name("openrag_session", services),
        token,
        max_age=services.settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=services.settings.session_cookie_secure,
        path="/",
    )


@router.post("/setup", status_code=201, dependencies=[Depends(require_preauth_csrf)])
def setup(
    body: SetupRequest, request: Request, response: Response, services: ServicesDep, db: DbDep
) -> StatusOut:
    if auth_service.owner_exists(db):
        raise auth_service.already_set_up()
    key = _client(request, "setup")
    services.limiter.check(key)
    expected = services.settings.setup_token.get_secret_value()
    if expected and not tokens_match(expected, body.setup_token.get_secret_value()):
        services.limiter.record_failure(key)
        raise AppError(403, "invalid_setup_token", "The setup token is not correct.")
    auth_service.create_owner(db, body.username, body.password.get_secret_value())
    token = auth_service.start_session(db, services.secret, services.settings.session_ttl_hours)
    _set_session_cookie(response, services, token)
    return StatusOut(status="created")


@router.post("/login", dependencies=[Depends(require_preauth_csrf)])
def login(
    body: LoginRequest, request: Request, response: Response, services: ServicesDep, db: DbDep
) -> StatusOut:
    key = _client(request, "login")
    services.limiter.check(key)
    if not auth_service.authenticate(db, body.username, body.password.get_secret_value()):
        services.limiter.record_failure(key)
        raise AppError(401, "invalid_credentials", "The username or password is not correct.")
    # A new token on every login; a session planted beforehand is dropped.
    auth_service.end_session(db, services.secret, session_cookie(request, services))
    token = auth_service.start_session(db, services.secret, services.settings.session_ttl_hours)
    _set_session_cookie(response, services, token)
    return StatusOut(status="ok")


@router.post("/logout")
def logout(
    request: Request, response: Response, auth: OwnerDep, services: ServicesDep, db: DbDep
) -> StatusOut:
    auth_service.end_session(db, services.secret, session_cookie(request, services))
    response.delete_cookie(
        cookie_name("openrag_session", services),
        path="/",
        secure=services.settings.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return StatusOut(status="ok")


@router.post("/password")
def password(
    body: PasswordRequest, request: Request, auth: OwnerDep, services: ServicesDep, db: DbDep
) -> StatusOut:
    key = _client(request, "password")
    services.limiter.check(key)
    try:
        auth_service.change_password(
            db, auth, body.current_password.get_secret_value(), body.new_password.get_secret_value()
        )
    except AppError:
        services.limiter.record_failure(key)
        raise
    return StatusOut(status="ok", message="Password changed. Other sessions were signed out.")
