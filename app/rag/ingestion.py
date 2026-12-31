"""Builds, activates, retires and deletes index revisions.

All vector writes run on one background thread, one job at a time. That single rule is what
prevents races between indexing, reindexing and deletion. The database holds the state, so
queued work survives a restart.

Order matters in two places:
  * A new revision becomes active only after every vector is written; until then the
    previous revision keeps answering questions.
  * Deletion first hides the item from retrieval, then removes vectors, file and rows.
"""

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import SessionFactory
from app.errors import AppError, DocumentError, describe_provider_error
from app.models import Chunk, IndexRevision, ItemStatus, KnowledgeItem, RevisionStatus, utcnow
from app.rag.chunking import ChunkDraft, chunk_id, split_units
from app.rag.embedding_cache import cache_for, forget_unused
from app.rag.loaders import LoadLimits, collect_units, load_document, text_units
from app.rag.vectorstores.base import ChunkRecord, VectorStore
from app.rag.vectorstores.factory import IndexTarget
from app.services.settings import effective_rag_settings

logger = logging.getLogger(__name__)

EMBED_BATCH = 50
PREVIEW_CHARS = 20_000


class _Cancelled(Exception):
    """The item was deleted, or the application is stopping."""


class Indexer:
    def __init__(
        self,
        settings: Settings,
        sessions: SessionFactory,
        target: IndexTarget,
        vector_store: Callable[[], VectorStore],
        stopping: Event,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._target = target
        self._vector_store = vector_store
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="indexer")
        self._stopping = stopping
        # Chunks written and total of the item being indexed, for display only.
        self.progress: dict[str, tuple[int, int]] = {}

    # --- scheduling -----------------------------------------------------------------

    def submit_index(self, item_id: str) -> Future[None]:
        return self._executor.submit(self._guard, self._index, item_id)

    def submit_delete(self, item_id: str) -> Future[None]:
        return self._executor.submit(self._guard, self._delete, item_id)

    def recover(self) -> None:
        """Pick up after a restart: finish what was queued, fail what was cut off."""
        with self._sessions() as db:
            interrupted = list(
                db.scalars(
                    select(IndexRevision.id).where(IndexRevision.status == RevisionStatus.BUILDING)
                )
            )
            self._retire(db, interrupted)
            db.execute(
                update(KnowledgeItem)
                .where(KnowledgeItem.status == ItemStatus.PROCESSING)
                .values(
                    status=ItemStatus.FAILED,
                    last_error="Indexing was interrupted by a restart. Reindex to try again.",
                )
            )
            db.commit()
            waiting = db.execute(
                select(KnowledgeItem.id, KnowledgeItem.status)
                .where(KnowledgeItem.status.in_([ItemStatus.PENDING, ItemStatus.DELETING]))
                .order_by(KnowledgeItem.updated_at)
            ).all()
        for item_id, status in waiting:
            if status == ItemStatus.DELETING:
                self.submit_delete(item_id)
            else:
                self.submit_index(item_id)
        self._executor.submit(self._guard, self._clean_retired, None)

    def wait_idle(self, timeout: float = 60) -> None:
        """Block until everything submitted so far has finished."""
        self._executor.submit(lambda: None).result(timeout)

    def stop(self) -> None:
        self._stopping.set()
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _guard[T](self, job: Callable[[T], None], argument: T) -> None:
        try:
            job(argument)
        except Exception as exc:
            # Type only: messages may contain document text or connection strings.
            logger.error("Background job %s failed: %s", job.__name__, type(exc).__name__)

    # --- indexing -------------------------------------------------------------------

    def _index(self, item_id: str) -> None:
        with self._sessions() as db:
            claimed = db.execute(
                update(KnowledgeItem)
                .where(KnowledgeItem.id == item_id, KnowledgeItem.status == ItemStatus.PENDING)
                .values(status=ItemStatus.PROCESSING, last_error=None, updated_at=utcnow())
            )
            db.commit()
            if claimed.rowcount != 1:  # type: ignore[attr-defined]
                return  # deleted or already handled

        revision_id: str | None = None
        try:
            drafts = self._extract(item_id)
            revision_id, records = self._create_revision(item_id, drafts)
            store = self._vector_store()
            logger.info("Indexing %s: %d chunks", item_id, len(records))
            for start in range(0, len(records), EMBED_BATCH):
                self._check_still_wanted(item_id)
                self.progress = {item_id: (start, len(records))}
                batch = records[start : start + EMBED_BATCH]
                with cache_for(item_id):
                    store.upsert(batch)
                logger.info("Indexing %s: %d of %d", item_id, start + len(batch), len(records))
            self._activate(item_id, revision_id)
            logger.info("Indexing %s: ready", item_id)
        except _Cancelled:
            self._discard(revision_id)
            if self._stopping.is_set():
                self._requeue(item_id)  # recover() continues at the next start
            # Otherwise a delete job is waiting behind this one.
        except Exception as exc:
            if self._stopping.is_set():
                self._discard(revision_id)
                self._requeue(item_id)
                return
            error = (
                exc
                if isinstance(exc, AppError)
                else describe_provider_error(exc, f"The {self._target.provider} vector store")
            )
            logger.warning("Indexing %s failed: %s (%s)", item_id, error.code, type(exc).__name__)
            self._discard(revision_id)
            self._mark_failed(item_id, error.message)
        finally:
            self.progress = {}
        self._clean_retired(None)

    def _extract(self, item_id: str) -> list[ChunkDraft]:
        with self._sessions() as db:
            item = db.get_one(KnowledgeItem, item_id)
            rag = effective_rag_settings(db, self._settings)
        limits = LoadLimits(self._settings.max_pdf_pages, self._settings.max_extracted_chars)
        if item.kind == "manual":
            units = collect_units("manual", text_units(item.manual_text or ""), limits.max_chars)
        else:
            path = self._settings.upload_dir / (item.storage_key or "missing")
            if not path.is_file():
                raise DocumentError(
                    "source_missing", "The stored file is missing. Upload it again."
                )
            units = load_document(item.source_type, path, limits)

        drafts = split_units(units, rag.chunk_size, rag.chunk_overlap)
        if len(drafts) > self._settings.max_chunks_per_document:
            raise DocumentError(
                "too_many_chunks",
                f"The document needs {len(drafts)} chunks; the limit is "
                f"{self._settings.max_chunks_per_document}.",
            )
        preview = "\n\n".join(unit.text for unit in units)[:PREVIEW_CHARS]
        with self._sessions() as db:
            db.execute(
                update(KnowledgeItem)
                .where(KnowledgeItem.id == item_id)
                .values(preview_text=preview)
            )
            db.commit()
        return drafts

    def _create_revision(
        self, item_id: str, drafts: list[ChunkDraft]
    ) -> tuple[str, list[ChunkRecord]]:
        with self._sessions() as db:
            rag = effective_rag_settings(db, self._settings)
            revision = IndexRevision(
                knowledge_id=item_id,
                provider=self._target.provider,
                index_identity=self._target.identity,
                embedding_fingerprint=self._target.fingerprint,
                embedding_model=self._settings.embedding_model,
                embedding_dimension=self._settings.embedding_dimension,
                chunk_size=rag.chunk_size,
                chunk_overlap=rag.chunk_overlap,
                chunk_count=len(drafts),
            )
            db.add(revision)
            db.flush()
            db.add_all(
                Chunk(
                    id=chunk_id(revision.id, ordinal),
                    revision_id=revision.id,
                    ordinal=ordinal,
                    text=draft.text,
                    content_hash=draft.content_hash,
                    locator=draft.locator,
                    char_count=len(draft.text),
                )
                for ordinal, draft in enumerate(drafts)
            )
            db.commit()
            records = [
                ChunkRecord(chunk_id(revision.id, ordinal), draft.text, item_id, revision.id)
                for ordinal, draft in enumerate(drafts)
            ]
            return revision.id, records

    def _check_still_wanted(self, item_id: str) -> None:
        if self._stopping.is_set():
            raise _Cancelled
        with self._sessions() as db:
            status = db.scalar(select(KnowledgeItem.status).where(KnowledgeItem.id == item_id))
        if status != ItemStatus.PROCESSING:
            raise _Cancelled

    def _activate(self, item_id: str, revision_id: str) -> None:
        """Switch retrieval to the new revision in one transaction."""
        with self._sessions() as db:
            switched = db.execute(
                update(KnowledgeItem)
                # The status condition loses against a concurrent delete request.
                .where(KnowledgeItem.id == item_id, KnowledgeItem.status == ItemStatus.PROCESSING)
                .values(
                    status=ItemStatus.READY,
                    active_revision_id=revision_id,
                    last_error=None,
                    updated_at=utcnow(),
                )
            )
            if switched.rowcount != 1:  # type: ignore[attr-defined]
                db.rollback()
                raise _Cancelled
            previous = list(
                db.scalars(
                    select(IndexRevision.id).where(
                        IndexRevision.knowledge_id == item_id,
                        IndexRevision.id != revision_id,
                        IndexRevision.status != RevisionStatus.RETIRED,
                    )
                )
            )
            self._retire(db, previous)
            db.execute(
                update(IndexRevision)
                .where(IndexRevision.id == revision_id)
                .values(status=RevisionStatus.ACTIVE, activated_at=utcnow())
            )
            forget_unused(db, item_id, revision_id, self._target.fingerprint)
            db.commit()

    def _requeue(self, item_id: str) -> None:
        with self._sessions() as db:
            db.execute(
                update(KnowledgeItem)
                .where(KnowledgeItem.id == item_id, KnowledgeItem.status == ItemStatus.PROCESSING)
                .values(status=ItemStatus.PENDING)
            )
            db.commit()

    def _mark_failed(self, item_id: str, message: str) -> None:
        with self._sessions() as db:
            db.execute(
                update(KnowledgeItem)
                .where(KnowledgeItem.id == item_id, KnowledgeItem.status == ItemStatus.PROCESSING)
                .values(status=ItemStatus.FAILED, last_error=message[:500], updated_at=utcnow())
            )
            db.commit()

    # --- retiring and deleting --------------------------------------------------------

    def _discard(self, revision_id: str | None) -> None:
        if revision_id:
            with self._sessions() as db:
                self._retire(db, [revision_id])
                db.commit()

    @staticmethod
    def _retire(db: Session, revision_ids: list[str]) -> None:
        """Drop the text now; keep the row until the vectors are confirmed gone.

        Vector IDs need no storage: they follow from the revision ID and chunk count.
        """
        if revision_ids:
            db.execute(delete(Chunk).where(Chunk.revision_id.in_(revision_ids)))
            db.execute(
                update(IndexRevision)
                .where(IndexRevision.id.in_(revision_ids))
                .values(status=RevisionStatus.RETIRED)
            )

    def _clean_retired(self, _: None) -> None:
        """Remove superseded vectors. A failure is retried after the next job or restart."""
        with self._sessions() as db:
            revisions = db.scalars(
                select(IndexRevision).where(
                    IndexRevision.status == RevisionStatus.RETIRED,
                    # Vectors in an index that is no longer configured are out of reach.
                    IndexRevision.index_identity == self._target.identity,
                )
            ).all()
            for revision in revisions:
                self._vector_store().delete(_vector_ids(revision))
                db.delete(revision)
                db.commit()

    def _delete(self, item_id: str) -> None:
        try:
            with self._sessions() as db:
                item = db.get(KnowledgeItem, item_id)
                if item is None or item.status != ItemStatus.DELETING:
                    return
                for revision in item.revisions:
                    if revision.index_identity == self._target.identity:
                        self._vector_store().delete(_vector_ids(revision))
                if item.storage_key:
                    (self._settings.upload_dir / item.storage_key).unlink(missing_ok=True)
                db.delete(item)
                db.commit()
        except Exception as exc:
            error = describe_provider_error(exc, f"The {self._target.provider} vector store")
            with self._sessions() as db:
                db.execute(
                    update(KnowledgeItem)
                    .where(KnowledgeItem.id == item_id)
                    .values(last_error=f"Deletion is incomplete. {error.message}"[:500])
                )
                db.commit()


def _vector_ids(revision: IndexRevision) -> list[str]:
    return [chunk_id(revision.id, ordinal) for ordinal in range(revision.chunk_count)]
