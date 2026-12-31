from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from app.errors import AppError
from app.models import LoginSession, Owner, utcnow
from app.services.auth import create_owner
from app.services.container import Services
from tests.conftest import PASSWORD, USERNAME, Studio, make_settings, migrate

SETUP = {"username": USERNAME, "password": PASSWORD, "password_confirm": PASSWORD}


def test_setup_creates_exactly_one_owner(fresh: Studio) -> None:
    assert fresh.client.get("/").headers["location"] == "/setup"
    assert fresh.client.get("/login").headers["location"] == "/setup"
    fresh.set_up()
    assert fresh.client.get("/setup").headers["location"] == "/"
    fresh.client.cookies.delete("openrag_session")
    assert fresh.client.get("/setup").headers["location"] == "/login"
    fresh.load_csrf("/login")
    response = fresh.post("/api/auth/setup", json=SETUP | {"username": "intruder"})
    assert (response.status_code, response.json()["error"]["code"]) == (409, "already_set_up")


def test_concurrent_setup_has_one_winner(fresh: Studio) -> None:
    def attempt(number: int) -> bool:
        with fresh.services.sessions() as db:
            try:
                create_owner(db, f"user{number}", PASSWORD)
            except AppError as exc:
                assert exc.code == "already_set_up"
                return False
            return True

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(attempt, range(8))) == 1
    with fresh.services.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Owner)) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"password": "short", "password_confirm": "short"},
        {"password_confirm": "something else"},
        {"username": "a b"},
        {"password": "x" * 257, "password_confirm": "x" * 257},
    ],
)
def test_setup_validation_does_not_echo_passwords(fresh: Studio, change: dict[str, str]) -> None:
    fresh.load_csrf("/setup")
    response = fresh.post("/api/auth/setup", json=SETUP | change)
    assert response.status_code == 422
    assert PASSWORD not in response.text


def test_password_and_session_are_stored_hashed(studio: Studio) -> None:
    cookie = studio.client.cookies["openrag_session"]
    with studio.services.sessions() as db:
        assert db.get(Owner, 1).password_hash.startswith("$argon2id$")
        assert db.scalars(select(LoginSession.token_hash)).all() != [cookie]


def test_login_failures_are_generic_and_limited(studio: Studio) -> None:
    studio.post("/api/auth/logout")
    studio.load_csrf("/login")
    bodies = [
        studio.post("/api/auth/login", json={"username": name, "password": "wrong"})
        for name in (USERNAME, "nobody")
    ]
    assert {response.status_code for response in bodies} == {401}
    assert bodies[0].json() == bodies[1].json()
    for _ in range(8):
        studio.post("/api/auth/login", json={"username": USERNAME, "password": "wrong"})
    assert studio.log_in().status_code == 429


def test_login_rotates_and_logout_revokes(studio: Studio) -> None:
    first = studio.client.cookies["openrag_session"]
    studio.post("/api/auth/logout")
    assert studio.client.get("/api/settings").status_code == 401
    studio.client.cookies.set("openrag_session", first)
    assert studio.client.get("/api/settings").status_code == 401
    studio.client.cookies.clear()
    response = studio.log_in()
    assert response.status_code == 200
    assert studio.client.cookies["openrag_session"] != first
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


def test_expired_session_is_refused(studio: Studio) -> None:
    with studio.services.sessions() as db:
        db.execute(update(LoginSession).values(expires_at=utcnow() - timedelta(seconds=1)))
        db.commit()
    assert studio.client.get("/api/settings").status_code == 401
    assert studio.client.get("/").headers["location"] == "/login"


def test_password_change_signs_out_other_sessions(studio: Studio) -> None:
    here = studio.client.cookies["openrag_session"]
    studio.client.cookies.clear()
    studio.log_in()
    new = "another long password"
    body = {"current_password": "wrong", "new_password": new, "new_password_confirm": new}
    assert studio.post("/api/auth/password", json=body).status_code == 400
    body["current_password"] = PASSWORD
    assert studio.post("/api/auth/password", json=body).status_code == 200
    assert studio.client.get("/api/settings").status_code == 200
    studio.client.cookies.clear()
    studio.client.cookies.set("openrag_session", here)
    assert studio.client.get("/api/settings").status_code == 401
    studio.client.cookies.clear()
    assert studio.log_in(PASSWORD).status_code == 401
    assert studio.log_in(new).status_code == 200


def test_production_requires_and_checks_the_setup_token(
    start: Callable[..., Studio], tmp_path: Path
) -> None:
    production = {
        "app_env": "production",
        "secret_key": "k" * 40,
        "app_origin": "https://rag.example.com",
        "session_cookie_secure": True,
    }
    settings = make_settings(tmp_path, **production)
    migrate(settings)
    with pytest.raises(RuntimeError, match="SETUP_TOKEN"):
        Services(settings)

    studio = start(**production, setup_token="a-long-setup-token")
    studio.load_csrf("/setup")
    headers = {"origin": "https://rag.example.com"}
    refused = studio.post("/api/auth/setup", json=SETUP, headers=headers)
    assert refused.json()["error"]["code"] == "invalid_setup_token"
    body = SETUP | {"setup_token": "a-long-setup-token"}
    accepted = studio.post("/api/auth/setup", json=body, headers=headers)
    assert accepted.status_code == 201
    cookie = accepted.headers["set-cookie"]
    assert cookie.startswith("__Host-openrag_session=") and "Secure" in cookie
    assert "strict-transport-security" in studio.client.get("/").headers
