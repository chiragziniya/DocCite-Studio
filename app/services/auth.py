"""The owner account and server-side sessions."""

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import LoginSession, Owner, utcnow
from app.security import hash_password, keyed_digest, new_token, verify_password


@dataclass(frozen=True)
class AuthContext:
    username: str
    csrf_token: str
    token_hash: str


def owner_exists(db: Session) -> bool:
    return db.scalar(select(Owner.id)) is not None


def already_set_up() -> AppError:
    return AppError(409, "already_set_up", "The owner account already exists. Sign in instead.")


def create_owner(db: Session, username: str, password: str) -> None:
    if owner_exists(db):
        raise already_set_up()
    db.add(Owner(id=1, username=username, password_hash=hash_password(password)))
    try:
        db.commit()
    except IntegrityError as exc:
        # A concurrent setup request won. The primary key decides, not the check above.
        db.rollback()
        raise already_set_up() from exc


def authenticate(db: Session, username: str, password: str) -> bool:
    owner = db.get(Owner, 1)
    known = owner is not None and owner.username == username
    return verify_password(owner.password_hash if owner and known else None, password)


def start_session(db: Session, secret: bytes, ttl_hours: int) -> str:
    """Create a session and return the cookie value, which is not stored anywhere."""
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= utcnow()))
    token = new_token()
    db.add(
        LoginSession(
            token_hash=keyed_digest(secret, "session", token),
            owner_id=1,
            csrf_token=new_token(),
            expires_at=utcnow() + timedelta(hours=ttl_hours),
        )
    )
    db.commit()
    return token


def find_session(db: Session, secret: bytes, token: str | None) -> AuthContext | None:
    if not token:
        return None
    row = db.execute(
        select(LoginSession, Owner.username)
        .join(Owner, Owner.id == LoginSession.owner_id)
        .where(LoginSession.token_hash == keyed_digest(secret, "session", token))
    ).one_or_none()
    if row is None or row[0].expires_at <= utcnow():
        return None
    return AuthContext(row[1], row[0].csrf_token, row[0].token_hash)


def end_session(db: Session, secret: bytes, token: str | None) -> None:
    if token:
        digest = keyed_digest(secret, "session", token)
        db.execute(delete(LoginSession).where(LoginSession.token_hash == digest))
        db.commit()


def change_password(db: Session, auth: AuthContext, current: str, new: str) -> None:
    owner = db.get(Owner, 1)
    if owner is None or not verify_password(owner.password_hash, current):
        raise AppError(400, "wrong_password", "The current password is not correct.")
    owner.password_hash = hash_password(new)
    # Anyone signed in elsewhere must sign in again with the new password.
    db.execute(delete(LoginSession).where(LoginSession.token_hash != auth.token_hash))
    db.commit()
