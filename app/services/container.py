"""Wires the application together. Tests replace the two Gemini factories here."""

import fcntl
import threading
from typing import IO

from langchain_core.embeddings import Embeddings
from pydantic import SecretStr

from app.config import Settings
from app.database import create_db_engine, create_session_factory, ensure_schema_is_current
from app.errors import AppError, describe_provider_error
from app.rag.embedding_cache import CachedEmbeddings
from app.rag.embeddings import EmbeddingService
from app.rag.generation import ChatModelFactory, ChatService, create_gemini_chat_model
from app.rag.ingestion import Indexer
from app.rag.vectorstores.base import VectorStore
from app.rag.vectorstores.factory import create_vector_store, current_target
from app.security import RateLimiter
from app.services.auth import owner_exists
from app.services.credentials import GeminiCredentials
from app.services.settings import load_preferences


class Services:
    """Long-lived objects shared by all requests of the single server process."""

    def __init__(
        self,
        settings: Settings,
        *,
        embeddings: Embeddings | None = None,
        chat_model_factory: ChatModelFactory = create_gemini_chat_model,
    ) -> None:
        settings.prepare_data_dir()
        self._lock_file = _lock_data_dir(settings)
        try:
            self.settings = settings
            self.secret = settings.resolve_secret_key()
            self.engine = create_db_engine(settings.database_url.get_secret_value())
            ensure_schema_is_current(self.engine)
            self.sessions = create_session_factory(self.engine)
            with self.sessions() as db:
                installation_id = load_preferences(db).installation_id
                self._require_setup_token(owner_exists(db))
            self.target = current_target(settings, installation_id)
            self.credentials = GeminiCredentials(settings, self.sessions, self.secret)
            # Shared, so that a shutdown also ends a wait for Gemini's rate limit.
            stopping = threading.Event()
            self.embeddings = CachedEmbeddings(
                embeddings
                or EmbeddingService(
                    settings, sleep=stopping.wait, api_key=self.credentials.api_key
                ),
                self.sessions,
                self.target.fingerprint,
            )
            self.chat_model_factory = chat_model_factory
            self.limiter = RateLimiter()
            self._store: VectorStore | None = None
            self._store_lock = threading.Lock()
            self.indexer = Indexer(
                settings, self.sessions, self.target, self.vector_store, stopping
            )
            self.chat = ChatService(
                settings,
                self.sessions,
                self.target,
                self.vector_store,
                chat_model_factory,
                gemini_key=self.credentials.api_key,
            )
        except BaseException:
            self._lock_file.close()
            raise

    def live_settings(self) -> Settings:
        """Environment settings with the Gemini key that is active right now."""
        key = self.credentials.api_key()
        if key == self.settings.google_api_key.get_secret_value():
            return self.settings
        return self.settings.model_copy(update={"google_api_key": SecretStr(key)})

    def _require_setup_token(self, has_owner: bool) -> None:
        if (
            self.settings.is_production
            and not has_owner
            and len(self.settings.setup_token.get_secret_value()) < 16
        ):
            raise RuntimeError(
                "Set SETUP_TOKEN (at least 16 characters) in production until the owner "
                "account exists. Otherwise anyone who finds the site first could claim it."
            )

    def vector_store(self) -> VectorStore:
        """Connect on first use, so a broken provider does not prevent the app starting."""
        with self._store_lock:
            if self._store is None:
                try:
                    self._store = create_vector_store(self.settings, self.target, self.embeddings)
                except AppError:
                    raise
                except Exception as exc:
                    raise describe_provider_error(
                        exc, f"The {self.target.provider} vector store"
                    ) from exc
            return self._store

    def close(self) -> None:
        self.indexer.stop()
        self.engine.dispose()
        self._lock_file.close()


def _lock_data_dir(settings: Settings) -> IO[str]:
    """Allow one process per data directory.

    Embedded Chroma, the job queue and the rate limiter all assume a single process. The
    operating system releases the lock if the process dies.
    """
    handle = (settings.data_dir / ".lock").open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError(
            f"Another DocCite Studio process is using {settings.data_dir}. "
            "Run one server with a single worker."
        ) from exc
    return handle
