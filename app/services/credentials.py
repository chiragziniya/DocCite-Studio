"""The Gemini API key used for indexing and chat.

A key saved in Settings is stored encrypted and takes precedence over
``GOOGLE_API_KEY``. The plaintext value never leaves the server.
"""

import base64
import hashlib
import logging
import threading
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import SessionFactory
from app.errors import AppError
from app.services.settings import load_preferences

logger = logging.getLogger(__name__)

KeySource = Literal["settings", "environment", "none"]
MIN_KEY_LENGTH = 20
MAX_KEY_LENGTH = 256


def _fernet(secret: bytes) -> Fernet:
    digest = hashlib.sha256(b"openrag-gemini-key:" + secret).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_api_key(secret: bytes, api_key: str) -> str:
    return _fernet(secret).encrypt(api_key.encode()).decode()


def decrypt_api_key(secret: bytes, token: str) -> str:
    return _fernet(secret).decrypt(token.encode()).decode()


def normalize_api_key(value: str) -> str:
    key = value.strip()
    if not MIN_KEY_LENGTH <= len(key) <= MAX_KEY_LENGTH:
        raise AppError(
            422,
            "invalid_api_key",
            f"The API key must be between {MIN_KEY_LENGTH} and {MAX_KEY_LENGTH} characters.",
        )
    return key


class GeminiCredentials:
    """Resolves the live Gemini key for this process."""

    def __init__(self, settings: Settings, sessions: SessionFactory, secret: bytes) -> None:
        self._settings = settings
        self._sessions = sessions
        self._secret = secret
        self._lock = threading.Lock()

    def api_key(self) -> str:
        saved = self._saved_key()
        if saved:
            return saved
        return self._settings.google_api_key.get_secret_value()

    def configured(self) -> bool:
        return bool(self.api_key())

    def source(self) -> KeySource:
        if self._saved_key():
            return "settings"
        if self._settings.google_api_key.get_secret_value():
            return "environment"
        return "none"

    def save(self, api_key: str) -> None:
        key = normalize_api_key(api_key)
        token = encrypt_api_key(self._secret, key)
        with self._lock, self._sessions() as db:
            preference = load_preferences(db)
            preference.google_api_key_encrypted = token
            db.commit()

    def clear(self) -> None:
        with self._lock, self._sessions() as db:
            preference = load_preferences(db)
            preference.google_api_key_encrypted = None
            db.commit()

    def _saved_key(self) -> str:
        with self._lock, self._sessions() as db:
            return self._decrypt_saved(db)

    def _decrypt_saved(self, db: Session) -> str:
        token = load_preferences(db).google_api_key_encrypted
        if not token:
            return ""
        try:
            return decrypt_api_key(self._secret, token)
        except InvalidToken:
            # A changed SECRET_KEY cannot open the stored value. Do not log the token.
            logger.warning("The saved Gemini API key could not be decrypted")
            return ""
