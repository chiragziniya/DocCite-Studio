"""ChromaDB: the default, embedded in this process and stored on local disk."""

from collections.abc import Sequence
from pathlib import Path

from langchain_core.embeddings import Embeddings

from app.rag.vectorstores.base import ChunkRecord, ProviderHealth, SearchHit


class ChromaVectorStore:
    def __init__(self, embeddings: Embeddings, path: Path, collection: str) -> None:
        import chromadb
        from langchain_chroma import Chroma

        path.mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(
            path=str(path), settings=chromadb.Settings(anonymized_telemetry=False)
        )
        self._collection = collection
        self._store = Chroma(
            client=self._client,
            collection_name=collection,
            embedding_function=embeddings,
            collection_configuration={"hnsw": {"space": "cosine"}},
        )

    def upsert(self, chunks: Sequence[ChunkRecord]) -> None:
        self._store.add_texts(
            texts=[chunk.text for chunk in chunks],
            metadatas=[dict(chunk.metadata) for chunk in chunks],
            ids=[chunk.id for chunk in chunks],
        )

    def search(self, query: str, *, k: int) -> list[SearchHit]:
        hits = self._store.similarity_search_with_score(query, k=k)
        return [SearchHit(doc.id, score, "cosine_distance") for doc, score in hits if doc.id]

    def delete(self, ids: Sequence[str]) -> None:
        for start in range(0, len(ids), 500):
            self._store.delete(ids=list(ids[start : start + 500]))

    def healthcheck(self) -> ProviderHealth:
        count = self._client.get_collection(self._collection).count()
        return ProviderHealth(True, f"Chroma is ready; {count} vectors stored.")
