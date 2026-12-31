"""Selects the configured provider and names the place its vectors live in."""

from dataclasses import dataclass

from langchain_core.embeddings import Embeddings

from app.config import Settings
from app.errors import AppError
from app.rag.embeddings import embedding_fingerprint
from app.rag.vectorstores.base import VectorStore


@dataclass(frozen=True)
class IndexTarget:
    """The physical index for this installation, provider and embedding configuration.

    ``identity`` is stored with every revision. Comparing it with the current target shows
    whether existing vectors can be searched or a rebuild is needed.
    """

    provider: str
    name: str
    fingerprint: str
    identity: str


def current_target(settings: Settings, installation_id: str) -> IndexTarget:
    fingerprint = embedding_fingerprint(settings)
    provider = settings.vector_store
    if provider == "pgvector":
        # PostgreSQL identifiers: at most 63 bytes; 31 + 12 + 12 + 2 fits.
        name = scope = f"{settings.pgvector_collection}_{installation_id}_{fingerprint}"
    else:
        name = scope = f"{settings.chroma_collection}-{installation_id}-{fingerprint}"
    return IndexTarget(provider, name, fingerprint, f"{provider}:{scope}")


def create_vector_store(
    settings: Settings, target: IndexTarget, embeddings: Embeddings
) -> VectorStore:
    """Build the adapter. Optional SDKs are imported only when their provider is selected."""
    if target.provider == "chroma":
        from app.rag.vectorstores.chroma import ChromaVectorStore

        return ChromaVectorStore(embeddings, settings.chroma_persist_dir, target.name)

    url = settings.pgvector_url.get_secret_value()
    if not url:
        raise AppError(
            409,
            "vector_store_not_configured",
            "pgvector is selected but PGVECTOR_URL is not set.",
        )
    try:
        from app.rag.vectorstores.pgvector import PgVectorStore

        return PgVectorStore(embeddings, url, target.name, settings.embedding_dimension)
    except ImportError as exc:
        raise AppError(
            409,
            "vector_sdk_missing",
            "The pgvector packages are not installed. Run: uv sync --extra postgres",
        ) from exc
