"""Request-scoped dependencies: services, database session, authentication and CSRF."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.errors import AppError
from app.security import SAFE_METHODS, keyed_digest, tokens_match
from app.services.auth import AuthContext, find_session
from app.services.container import Services

CSRF_HEADER = "x-csrf-token"


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]


def get_db(services: ServicesDep) -> Iterator[Session]:
    with services.sessions() as db:
        yield db


DbDep = Annotated[Session, Depends(get_db)]


def cookie_name(base: str, services: Services) -> str:
    # The __Host- prefix makes browsers refuse the cookie unless it is Secure and host-only.
    return f"__Host-{base}" if services.settings.session_cookie_secure else base


def session_cookie(request: Request, services: Services) -> str | None:
    return request.cookies.get(cookie_name("openrag_session", services))


def optional_auth(request: Request, services: ServicesDep) -> AuthContext | None:
    # Uses its own short session: a streaming response would otherwise keep one open.
    with services.sessions() as db:
        return find_session(db, services.secret, session_cookie(request, services))


OptionalAuthDep = Annotated[AuthContext | None, Depends(optional_auth)]


def require_owner(request: Request, auth: OptionalAuthDep) -> AuthContext:
    """Authenticate, and for state-changing methods also check the CSRF token."""
    if auth is None:
        raise AppError(401, "not_authenticated", "Sign in to continue.")
    if request.method not in SAFE_METHODS and not tokens_match(
        auth.csrf_token, request.headers.get(CSRF_HEADER)
    ):
        raise AppError(403, "invalid_csrf", "The page has expired. Reload it and try again.")
    return auth


OwnerDep = Annotated[AuthContext, Depends(require_owner)]


def preauth_csrf_token(nonce: str, services: Services) -> str:
    """Signed double-submit token for the forms shown before a session exists."""
    return keyed_digest(services.secret, "preauth-csrf", nonce)


def require_preauth_csrf(request: Request, services: ServicesDep) -> None:
    nonce = request.cookies.get(cookie_name("openrag_csrf", services))
    if not nonce or not tokens_match(
        preauth_csrf_token(nonce, services), request.headers.get(CSRF_HEADER)
    ):
        raise AppError(403, "invalid_csrf", "The page has expired. Reload it and try again.")
