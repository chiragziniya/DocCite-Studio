from pathlib import Path

import pytest
from cryptography.fernet import InvalidToken

from app.database import create_db_engine, create_session_factory
from app.errors import AppError
from app.models import AppPreference
from app.services.credentials import (
    GeminiCredentials,
    decrypt_api_key,
    encrypt_api_key,
    normalize_api_key,
)
from tests.conftest import make_settings, migrate


def test_round_trip_and_wrong_secret() -> None:
    token = encrypt_api_key(b"secret-one", "gemini-key-value-123")
    assert decrypt_api_key(b"secret-one", token) == "gemini-key-value-123"
    assert "gemini-key-value-123" not in token
    with pytest.raises(InvalidToken):
        decrypt_api_key(b"secret-two", token)


def test_short_or_blank_keys_are_rejected() -> None:
    with pytest.raises(AppError) as caught:
        normalize_api_key("  short  ")
    assert caught.value.code == "invalid_api_key"


def test_saved_key_is_encrypted_in_the_database(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, google_api_key="")
    migrate(settings)
    engine = create_db_engine(settings.database_url.get_secret_value())
    sessions = create_session_factory(engine)
    credentials = GeminiCredentials(settings, sessions, b"unit-test-secret-key")
    credentials.save("gemini-key-value-123")
    assert credentials.api_key() == "gemini-key-value-123"
    assert credentials.source() == "settings"
    with sessions() as db:
        stored = db.get_one(AppPreference, 1).google_api_key_encrypted
    assert stored
    assert "gemini-key-value-123" not in stored
    credentials.clear()
    assert credentials.source() == "none"
    engine.dispose()
