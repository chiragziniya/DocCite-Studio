"""PostgreSQL with the pgvector extension, through langchain-postgres' PGVectorStore."""

from collections.abc import Sequence

from langchain_core.embeddings import Embeddings
from sqlalchemy import create_engine, text

from app.errors import AppError
from app.rag.vectorstores.base import ChunkRecord, ProviderHealth, SearchHit


class PgVectorStore:
    """One table per installation and embedding fingerprint.

    Search is exact (a sequential scan), which is accurate and fast enough for a personal
    knowledge base. docs/VECTOR_DATABASES.md shows how to add an HNSW index.
    """

    def __init__(self, embeddings: Embeddings, url: str, table: str, dimension: int) -> None:
        from langchain_postgres import PGEngine, PGVectorStore

        self._table = table
        self._sync_engine = create_engine(url, pool_pre_ping=True)
        self._require_extension()
        engine = PGEngine.from_connection_string(url, pool_pre_ping=True)
        existing = self._existing_dimension()
        if existing is None:
            # The default ID column is a UUID, which is what chunk_id() produces.
            engine.init_vectorstore_table(table, dimension)
        elif existing != dimension:
            raise AppError(
                409,
                "vector_dimension_mismatch",
                f"Table {table} stores {existing} dimensions but EMBEDDING_DIMENSION is "
                f"{dimension}.",
            )
        self._store = PGVectorStore.create_sync(engine, embeddings, table)

    def _require_extension(self) -> None:
        with self._sync_engine.connect() as connection:
            found = connection.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
            if found.scalar() is None:
                raise AppError(
                    409,
                    "pgvector_missing",
                    "The database has no pgvector extension. As a superuser run: "
                    "CREATE EXTENSION vector;",
                )

    def _existing_dimension(self) -> int | None:
        with self._sync_engine.connect() as connection:
            # For the vector type, atttypmod is the declared number of dimensions.
            return connection.execute(
                text(
                    "SELECT a.atttypmod FROM pg_attribute a WHERE a.attname = 'embedding' "
                    "AND a.attrelid = to_regclass(:table)"
                ),
                {"table": f'public."{self._table}"'},
            ).scalar()

    def upsert(self, chunks: Sequence[ChunkRecord]) -> None:
        self._store.add_texts(
            texts=[chunk.text for chunk in chunks],
            metadatas=[dict(chunk.metadata) for chunk in chunks],
            ids=[chunk.id for chunk in chunks],
        )

    def search(self, query: str, *, k: int) -> list[SearchHit]:
        hits = self._store.similarity_search_with_score(query, k=k)
        return [SearchHit(str(doc.id), score, "cosine_distance") for doc, score in hits if doc.id]

    def delete(self, ids: Sequence[str]) -> None:
        for start in range(0, len(ids), 500):
            self._store.delete(ids=list(ids[start : start + 500]))

    def healthcheck(self) -> ProviderHealth:
        with self._sync_engine.connect() as connection:
            # The table name is built by the factory from validated settings only.
            count = connection.execute(text(f'SELECT count(*) FROM "{self._table}"')).scalar()  # noqa: S608
        return ProviderHealth(True, f"pgvector is ready; {count} vectors stored.")
