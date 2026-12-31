"""Validated environment settings.

Secrets and anything that identifies an external service start here.
The Gemini API key may also be saved encrypted from Settings; see
``app/services/credentials.py``. Other values the owner may tune from the
browser are in ``AppPreference`` (see ``app/services/settings.py``).
"""

import os
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Stable Flash-class models listed by Google on 2026-12-30. The owner can pick one of
# these in Settings; GEMINI_MODEL may name any other model and is added to the list.
APPROVED_CHAT_MODELS = ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite")

# Input limits differ per embedding model. Chunks are measured in characters, and in the
# worst case (e.g. CJK text) one character is about one token, so the character limit is
# kept below the token limit. Longer input would be truncated silently by the provider.
MAX_CHUNK_SIZE = 4000
MAX_CHUNK_SIZE_BY_MODEL = {"gemini-embedding-001": 2000}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True, extra="ignore")

    app_name: str = "DocCite Studio"
    app_env: Literal["development", "production"] = "development"
    app_host: str = "127.0.0.1"
    app_port: int = Field(8000, ge=1, le=65535)
    app_origin: str = "http://localhost:8000"

    secret_key: SecretStr = SecretStr("")
    session_ttl_hours: int = Field(24, ge=1, le=24 * 30)
    session_cookie_secure: bool = False
    setup_token: SecretStr = SecretStr("")

    database_url: SecretStr = SecretStr("sqlite:///./data/openrag.db")
    data_dir: Path = Path("./data")

    google_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.8-flash"
    embedding_model: str = "gemini-embedding-2"
    embedding_dimension: int = Field(768, ge=128, le=3072)
    ai_timeout_seconds: int = Field(60, ge=5, le=600)

    vector_store: Literal["chroma", "pgvector"] = "chroma"
    chroma_persist_dir: Path = Path("./data/chroma")
    chroma_collection: str = Field("openrag", pattern=r"^[a-z][a-z0-9_-]{1,30}$")
    pgvector_url: SecretStr = SecretStr("")
    pgvector_collection: str = Field("openrag", pattern=r"^[a-z][a-z0-9_]{1,30}$")

    chunk_size: int = Field(1000, ge=100, le=MAX_CHUNK_SIZE)
    chunk_overlap: int = Field(200, ge=0)
    retrieval_top_k: int = Field(5, ge=1, le=20)
    # Cosine distance: 0 is identical, 1 is unrelated. Measured with gemini-embedding-2
    # on 2026-12-31: related questions scored about 0.11 to 0.29, unrelated ones 0.37 up.
    retrieval_max_distance: float = Field(0.35, ge=0.05, le=2.0)
    max_context_chars: int = Field(24_000, ge=MAX_CHUNK_SIZE, le=200_000)
    max_history_messages: int = Field(8, ge=0, le=50)

    max_upload_mb: int = Field(20, ge=1, le=200)
    max_pdf_pages: int = Field(200, ge=1, le=5_000)
    max_extracted_chars: int = Field(1_000_000, ge=1_000, le=20_000_000)
    max_chunks_per_document: int = Field(5_000, ge=1, le=100_000)

    @field_validator("app_origin")
    @classmethod
    def _origin_only(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("APP_ORIGIN must look like https://rag.example.com")
        if parts.path.strip("/") or parts.query or parts.fragment or parts.username:
            raise ValueError("APP_ORIGIN must not contain a path, query or credentials")
        return f"{parts.scheme}://{parts.netloc}"

    @model_validator(mode="after")
    def _cross_field_checks(self) -> Self:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("CHUNK_OVERLAP must be smaller than CHUNK_SIZE")
        if self.chunk_size > self.max_chunk_size:
            raise ValueError(
                f"CHUNK_SIZE may not exceed {self.max_chunk_size} for {self.embedding_model}"
            )
        if self.is_production:
            # Fail closed: a deployment must not start with development conveniences.
            if len(self.secret_key.get_secret_value()) < 32:
                raise ValueError("SECRET_KEY must be at least 32 characters in production")
            if not self.app_origin.startswith("https://"):
                raise ValueError("APP_ORIGIN must be an https:// URL in production")
            if not self.session_cookie_secure:
                raise ValueError("SESSION_COOKIE_SECURE must be true in production")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def max_chunk_size(self) -> int:
        return MAX_CHUNK_SIZE_BY_MODEL.get(self.embedding_model, MAX_CHUNK_SIZE)

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def log_file(self) -> Path:
        return self.data_dir / "logs" / "openrag.log"

    @property
    def approved_chat_models(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((self.gemini_model, *APPROVED_CHAT_MODELS)))

    @property
    def gemini_configured(self) -> bool:
        return bool(self.google_api_key.get_secret_value())

    def prepare_data_dir(self) -> None:
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.data_dir, 0o700)

    def resolve_secret_key(self) -> bytes:
        """Return SECRET_KEY, or a generated key kept in the data directory.

        Generating one keeps local setup to a single command. The file is created with
        owner-only permissions, and production never reaches this branch.
        """
        configured = self.secret_key.get_secret_value()
        if configured:
            return configured.encode()
        path = self.data_dir / "secret_key"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return path.read_bytes().strip()
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_urlsafe(48))
        return path.read_bytes().strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()
