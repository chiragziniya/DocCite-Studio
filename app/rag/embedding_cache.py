"""Remembers finished embeddings, so that no text is sent to Gemini twice.

Gemini counts every chunk against its quota. Without this cache, a large document that is
interrupted by a restart or a used-up quota would start again from the first chunk. Entries
belong to a knowledge item and are deleted with it.
"""

import hashlib
import logging
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from langchain_core.embeddings import Embeddings
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.database import SessionFactory
from app.models import CachedEmbedding, Chunk

logger = logging.getLogger(__name__)

_current_item: ContextVar[str | None] = ContextVar("embedding_cache_item", default=None)


@contextmanager
def cache_for(item_id: str) -> Iterator[None]:
    """Name the item that documents embedded in this block belong to.

    Vector stores call ``embed_documents`` themselves and only pass texts.
    """
    token = _current_item.set(item_id)
    try:
        yield
    finally:
        _current_item.reset(token)


class CachedEmbeddings(Embeddings):
    def __init__(self, inner: Embeddings, sessions: SessionFactory, fingerprint: str) -> None:
        self._inner = inner
        self._sessions = sessions
        self._fingerprint = fingerprint

    def embed_query(self, text: str) -> list[float]:
        return self._inner.embed_query(text)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        item_id = _current_item.get()
        if item_id is None:
            return self._inner.embed_documents(texts)
        hashes = [hashlib.sha256(text.encode()).hexdigest() for text in texts]
        with self._sessions() as db:
            rows = db.execute(
                select(CachedEmbedding.content_hash, CachedEmbedding.vector).where(
                    CachedEmbedding.knowledge_id == item_id,
                    CachedEmbedding.fingerprint == self._fingerprint,
                    CachedEmbedding.content_hash.in_(hashes),
                )
            )
            vectors = {row[0]: _unpack(row[1]) for row in rows}
        missing = {
            digest: text
            for digest, text in zip(hashes, texts, strict=True)
            if digest not in vectors
        }
        if len(missing) < len(texts):
            logger.info("Reusing %d of %d embeddings", len(texts) - len(missing), len(texts))
        if missing:
            # No session is open while waiting for Gemini.
            new = dict(
                zip(missing, self._inner.embed_documents(list(missing.values())), strict=True)
            )
            with self._sessions() as db:
                db.add_all(
                    CachedEmbedding(
                        knowledge_id=item_id,
                        fingerprint=self._fingerprint,
                        content_hash=digest,
                        vector=_pack(vector),
                    )
                    for digest, vector in new.items()
                )
                db.commit()
            vectors |= new
        return [vectors[digest] for digest in hashes]


def forget_unused(db: Session, item_id: str, revision_id: str, fingerprint: str) -> None:
    """Keep only what the given revision uses, e.g. after an edit or a model change."""
    used = select(Chunk.content_hash).where(Chunk.revision_id == revision_id)
    db.execute(
        delete(CachedEmbedding)
        .where(
            CachedEmbedding.knowledge_id == item_id,
            or_(
                CachedEmbedding.fingerprint != fingerprint,
                CachedEmbedding.content_hash.not_in(used),
            ),
        )
        .execution_options(synchronize_session=False)
    )


def _pack(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def _unpack(data: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(data) // 4}f", data))
