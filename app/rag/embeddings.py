"""Gemini embeddings behind LangChain's ``Embeddings`` interface.

Vector stores receive one ``EmbeddingService``. It creates the Google client on first use,
so the application starts and can delete vectors without an API key.
"""

import hashlib
import json
import logging
import math
import time
from collections.abc import Callable
from typing import Any

from langchain_core.embeddings import Embeddings
from pydantic import SecretStr

from app.config import Settings
from app.errors import (
    AppError,
    ProviderError,
    describe_provider_error,
    http_status_of,
    quota_of,
)

# Part of the fingerprint: bump it when the text sent for embedding changes shape.
INPUT_FORMAT_VERSION = 1
RETRY_STATUSES = {429, 500, 502, 503, 504}
RETRY_DELAYS = (2.0, 8.0)
# Per-minute limits: after a full minute the whole allowance is available again.
RATE_LIMIT_WAITS = 5
MIN_RATE_LIMIT_WAIT = 60.0
MAX_RATE_LIMIT_WAIT = 120.0

logger = logging.getLogger(__name__)


def embedding_fingerprint(settings: Settings) -> str:
    """Identify a vector space. Vectors with different fingerprints are not comparable."""
    identity = [settings.embedding_model, settings.embedding_dimension, INPUT_FORMAT_VERSION]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:12]


def _uses_prompt_prefixes(model: str) -> bool:
    return model.removeprefix("models/").startswith("gemini-embedding-2")


def format_document(model: str, text: str) -> str:
    return f"title: none | text: {text}" if _uses_prompt_prefixes(model) else text


def format_query(model: str, text: str) -> str:
    return f"task: search result | query: {text}" if _uses_prompt_prefixes(model) else text


def create_gemini_embeddings(settings: Settings) -> Embeddings:
    from google.genai.types import EmbedContentConfig, HttpOptions
    from langchain_google_genai import GoogleGenerativeAIEmbeddings

    timeout_ms = settings.ai_timeout_seconds * 1000

    class GeminiEmbeddings(GoogleGenerativeAIEmbeddings):
        """Two corrections to langchain-google-genai 4.6:

        * It always sends ``task_type``, which gemini-embedding-2 does not accept; that
          model is told about the task through a text prefix instead.
        * It offers no request timeout, so a stalled connection would block indexing.
        """

        def _build_config(self, **kwargs: Any) -> EmbedContentConfig:
            if _uses_prompt_prefixes(self.model):
                kwargs["task_type"] = None
                config = EmbedContentConfig(
                    output_dimensionality=kwargs.get("output_dimensionality")
                )
            else:
                config = super()._build_config(**kwargs)
            config.http_options = HttpOptions(timeout=timeout_ms)
            return config

    return GeminiEmbeddings(
        model=settings.embedding_model,
        api_key=settings.google_api_key,
        output_dimensionality=settings.embedding_dimension,
        vertexai=False,
    )


class EmbeddingService(Embeddings):
    """Adds input formatting, bounded retries and validation around an embedding client."""

    def __init__(
        self,
        settings: Settings,
        client_factory: Callable[[Settings], Embeddings] = create_gemini_embeddings,
        sleep: Callable[[float], object] = time.sleep,
        api_key: Callable[[], str] | None = None,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory
        self._client: Embeddings | None = None
        self._client_key = ""
        self._sleep = sleep  # returns True when the wait was cut short by a shutdown
        self._api_key = api_key or (lambda: self._settings.google_api_key.get_secret_value())

    def _get_client(self) -> Embeddings:
        key = self._api_key()
        if not key:
            raise AppError(
                409,
                "gemini_not_configured",
                "Gemini is not configured. Add your API key in Settings.",
            )
        if self._client is None or self._client_key != key:
            live = self._settings.model_copy(update={"google_api_key": SecretStr(key)})
            self._client = self._client_factory(live)
            self._client_key = key
        return self._client

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        client = self._get_client()
        inputs = [format_document(self._settings.embedding_model, text) for text in texts]
        vectors = self._call(lambda: client.embed_documents(inputs), RETRY_DELAYS, patient=True)
        if len(vectors) != len(texts):
            raise ProviderError(
                "embedding_mismatch",
                f"Gemini returned {len(vectors)} embeddings for {len(texts)} chunks.",
            )
        return [self._validated(vector) for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        client = self._get_client()
        query = format_query(self._settings.embedding_model, text)
        # Someone is waiting for this one, so retry once and quickly.
        return self._validated(self._call(lambda: client.embed_query(query), (1.0,)))

    def _call[T](
        self, request: Callable[[], T], delays: tuple[float, ...], *, patient: bool = False
    ) -> T:
        """Retry temporary failures. A patient call also waits for per-minute limits."""
        remaining = list(delays)
        waits = RATE_LIMIT_WAITS if patient else 0
        while True:
            try:
                return request()
            except Exception as exc:
                error = describe_provider_error(exc, "Gemini")
                status = http_status_of(exc)
                delay: float | None = None
                if status == 429:
                    quota = quota_of(exc)
                    logger.warning(
                        "Gemini embedding limit reached: quota=%s limit=%s retry_after=%s",
                        quota.name,
                        quota.limit,
                        quota.retry_after,
                    )
                    if waits and not quota.daily:
                        waits -= 1
                        # Google's hint can be too short for a whole batch, and being
                        # refused again only prolongs the wait.
                        wait = max(quota.retry_after or 0, MIN_RATE_LIMIT_WAIT)
                        delay = min(wait + 1, MAX_RATE_LIMIT_WAIT)
                elif status in RETRY_STATUSES and remaining:
                    delay = remaining.pop(0)
                if delay is None:
                    raise error from exc
                logger.info("Trying again in %.0f seconds (HTTP %s)", delay, status)
                if self._sleep(delay) is True:
                    raise error from exc

    def _validated(self, vector: list[float]) -> list[float]:
        expected = self._settings.embedding_dimension
        if len(vector) != expected:
            raise ProviderError(
                "embedding_dimension",
                f"The embedding model returned {len(vector)} dimensions, expected {expected}. "
                "Check EMBEDDING_DIMENSION.",
            )
        norm = math.sqrt(sum(value * value for value in vector))
        if not math.isfinite(norm) or norm == 0:
            raise ProviderError("embedding_invalid", "Gemini returned an unusable embedding.")
        # gemini-embedding-001 only normalizes full-size output. Normalizing is harmless
        # for the others and makes cosine and dot-product indexes agree.
        return [value / norm for value in vector]
