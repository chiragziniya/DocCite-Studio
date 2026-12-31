"""Knowledge library: validation, storage of sources, and scheduling of index work."""

import hashlib
import os
import uuid
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import BinaryIO

from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import AppError, DocumentError, not_found
from app.models import (
    IndexRevision,
    ItemStatus,
    KnowledgeItem,
    RevisionStatus,
    utcnow,
)
from app.rag.ingestion import Indexer
from app.rag.loaders import SUPPORTED_EXTENSIONS, check_content, normalize_text

DELETE_WAIT_SECONDS = 5


@dataclass(frozen=True)
class KnowledgeRow:
    """A library entry together with the revision that currently answers questions."""

    item: KnowledgeItem
    active: IndexRevision | None

    @property
    def chunk_count(self) -> int:
        return self.active.chunk_count if self.active else 0

    @property
    def busy(self) -> bool:
        if self.item.status == ItemStatus.DELETING:
            return self.item.last_error is None
        return self.item.status in (ItemStatus.PENDING, ItemStatus.PROCESSING)


def _rows() -> Select[KnowledgeItem, IndexRevision | None]:
    return select(KnowledgeItem, IndexRevision).outerjoin(
        IndexRevision, IndexRevision.id == KnowledgeItem.active_revision_id
    )


def list_knowledge(
    db: Session, *, query: str = "", status: str = "", limit: int = 20, offset: int = 0
) -> tuple[list[KnowledgeRow], int]:
    conditions = []
    if query.strip():
        term = query.strip()
        conditions.append(
            or_(
                KnowledgeItem.title.icontains(term, autoescape=True),
                KnowledgeItem.original_filename.icontains(term, autoescape=True),
            )
        )
    if status:
        conditions.append(KnowledgeItem.status == status)
    total = db.scalar(select(func.count()).select_from(KnowledgeItem).where(*conditions)) or 0
    rows = db.execute(
        _rows()
        .where(*conditions)
        .order_by(KnowledgeItem.created_at.desc(), KnowledgeItem.id)
        .limit(limit)
        .offset(offset)
    )
    return [KnowledgeRow(item, active) for item, active in rows], total


def get_knowledge(db: Session, item_id: str) -> KnowledgeRow:
    row = db.execute(_rows().where(KnowledgeItem.id == item_id)).one_or_none()
    if row is None:
        raise not_found("This knowledge item")
    return KnowledgeRow(row[0], row[1])


def display_filename(raw: str | None) -> str:
    """The name to show and offer for download. It is never used as a path."""
    name = PurePosixPath(PureWindowsPath(raw or "").name).name
    name = " ".join(normalize_text(name).split())
    if not name or name in {".", ".."}:
        raise DocumentError("invalid_filename", "The file needs a name.")
    stem, suffix = os.path.splitext(name)
    return stem[: 255 - len(suffix)] + suffix


def add_upload(
    db: Session,
    settings: Settings,
    indexer: Indexer,
    *,
    filename: str | None,
    title: str,
    stream: BinaryIO,
) -> KnowledgeItem:
    name = display_filename(filename)
    source_type = SUPPORTED_EXTENSIONS.get(Path(name).suffix.lower())
    if source_type is None:
        raise DocumentError(
            "unsupported_type", "Unsupported file type. Use PDF, DOCX, Markdown, TXT or CSV."
        )
    storage_key = uuid.uuid4().hex
    path = settings.upload_dir / storage_key
    try:
        size, digest = _store(stream, path, settings.max_upload_mb * 1024 * 1024)
        check_content(source_type, path)
        duplicate = db.scalar(
            select(KnowledgeItem).where(
                KnowledgeItem.sha256 == digest,
                KnowledgeItem.kind == "upload",
                KnowledgeItem.status != ItemStatus.DELETING,
            )
        )
        if duplicate:
            raise AppError(
                409,
                "duplicate",
                f"This file is already in the library as “{duplicate.title}”.",
                existing_id=duplicate.id,
            )
        item = KnowledgeItem(
            title=(title.strip() or Path(name).stem)[:200],
            kind="upload",
            source_type=source_type,
            original_filename=name,
            storage_key=storage_key,
            byte_size=size,
            sha256=digest,
        )
        db.add(item)
        db.commit()
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    indexer.submit_index(item.id)
    return item


def _store(stream: BinaryIO, path: Path, limit: int) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as target:
        while block := stream.read(1024 * 1024):
            size += len(block)
            if size > limit:
                raise AppError(
                    413, "too_large", f"The file is larger than {limit // (1024 * 1024)} MB."
                )
            digest.update(block)
            target.write(block)
    return size, digest.hexdigest()


def _checked_text(settings: Settings, text: str) -> str:
    text = normalize_text(text).strip()
    if not text:
        raise DocumentError("empty_text", "Enter some text.")
    if len(text) > settings.max_extracted_chars:
        raise DocumentError(
            "too_much_text", f"The text is longer than {settings.max_extracted_chars:,} characters."
        )
    return text


def add_manual(
    db: Session, settings: Settings, indexer: Indexer, *, title: str, text: str
) -> KnowledgeItem:
    text = _checked_text(settings, text)
    encoded = text.encode()
    item = KnowledgeItem(
        title=title.strip(),
        kind="manual",
        source_type="manual",
        manual_text=text,
        byte_size=len(encoded),
        sha256=hashlib.sha256(encoded).hexdigest(),
    )
    db.add(item)
    db.commit()
    indexer.submit_index(item.id)
    return item


def update_knowledge(
    db: Session,
    settings: Settings,
    indexer: Indexer,
    item_id: str,
    *,
    title: str | None,
    text: str | None,
) -> KnowledgeRow:
    """Rename at once; changed text goes through a new revision like any other source."""
    item = get_knowledge(db, item_id).item
    if item.status == ItemStatus.DELETING:
        raise AppError(409, "deleting", "This item is being deleted.")
    values: dict[str, object] = {}
    if title is not None:
        values["title"] = title.strip()
    changed = False
    if text is not None:
        if item.kind != "manual":
            raise AppError(
                409, "not_editable", "Only manual context can be edited. Upload a new file instead."
            )
        text = _checked_text(settings, text)
        changed = text != item.manual_text
        if changed:
            encoded = text.encode()
            values |= {
                "manual_text": text,
                "byte_size": len(encoded),
                "sha256": hashlib.sha256(encoded).hexdigest(),
            }
    if changed:
        _queue(db, item_id, values)
        indexer.submit_index(item_id)
    elif values:
        db.execute(
            update(KnowledgeItem)
            .where(KnowledgeItem.id == item_id)
            .values(**values, updated_at=utcnow())
        )
        db.commit()
    db.expire_all()
    return get_knowledge(db, item_id)


def _queue(db: Session, item_id: str, values: dict[str, object] | None = None) -> None:
    """Move an idle item to "pending". The WHERE clause makes double requests harmless."""
    queued = db.execute(
        update(KnowledgeItem)
        .where(
            KnowledgeItem.id == item_id,
            KnowledgeItem.status.in_([ItemStatus.READY, ItemStatus.FAILED]),
        )
        .values(**(values or {}), status=ItemStatus.PENDING, last_error=None, updated_at=utcnow())
    )
    db.commit()
    if queued.rowcount != 1:  # type: ignore[attr-defined]
        raise AppError(409, "busy", "This item is already being processed. Wait for it to finish.")


def reindex(db: Session, indexer: Indexer, item_id: str) -> KnowledgeRow:
    get_knowledge(db, item_id)
    _queue(db, item_id)
    indexer.submit_index(item_id)
    db.expire_all()
    return get_knowledge(db, item_id)


def reindex_all(db: Session, indexer: Indexer) -> int:
    """Queue every idle item. Used after changing provider, model or chunk settings."""
    ids = list(
        db.scalars(
            select(KnowledgeItem.id)
            .where(KnowledgeItem.status.in_([ItemStatus.READY, ItemStatus.FAILED]))
            .order_by(KnowledgeItem.created_at)
        )
    )
    queued = 0
    for item_id in ids:
        try:
            _queue(db, item_id)
        except AppError:
            continue  # changed since the query above
        indexer.submit_index(item_id)
        queued += 1
    return queued


@dataclass(frozen=True)
class DeleteResult:
    status: str  # "deleted", "deleting" or "failed"
    message: str


def delete_knowledge(
    db: Session, indexer: Indexer, item_id: str, current_identity: str
) -> DeleteResult:
    get_knowledge(db, item_id)
    unreachable = db.scalar(
        select(func.count())
        .select_from(IndexRevision)
        .where(
            IndexRevision.knowledge_id == item_id,
            IndexRevision.index_identity != current_identity,
        )
    )
    # From this commit on the item can no longer be retrieved, whatever happens next.
    db.execute(
        update(KnowledgeItem)
        .where(KnowledgeItem.id == item_id)
        .values(
            status=ItemStatus.DELETING,
            active_revision_id=None,
            last_error=None,
            updated_at=utcnow(),
        )
    )
    db.commit()
    job: Future[None] = indexer.submit_delete(item_id)
    try:
        job.result(timeout=DELETE_WAIT_SECONDS)
    except FutureTimeout:
        return DeleteResult("deleting", "Deletion is queued behind other index work.")
    db.expire_all()
    remaining = db.get(KnowledgeItem, item_id)
    if remaining is not None:
        return DeleteResult("failed", remaining.last_error or "Deletion is incomplete.")
    message = "Deleted from the library, the vector index and local storage."
    if unreachable:
        message += (
            " Vectors in a previously configured index were left there; "
            "see docs/VECTOR_DATABASES.md to remove them."
        )
    return DeleteResult("deleted", message)


def source_file(db: Session, settings: Settings, item_id: str) -> tuple[Path, str]:
    item = get_knowledge(db, item_id).item
    if not item.storage_key or item.status == ItemStatus.DELETING:
        raise not_found("The original file")
    root = settings.upload_dir.resolve()
    path = (root / item.storage_key).resolve()
    if path.parent != root or not path.is_file():
        raise not_found("The original file")
    return path, item.original_filename or item.id


def status_counts(db: Session) -> dict[str, int]:
    return {
        str(row[0]): int(row[1])
        for row in db.execute(
            select(KnowledgeItem.status, func.count()).group_by(KnowledgeItem.status)
        )
    }


def type_counts(db: Session) -> list[tuple[str, int]]:
    """Number of items per source type, most frequent first."""
    count = func.count()
    rows = db.execute(
        select(KnowledgeItem.source_type, count)
        .group_by(KnowledgeItem.source_type)
        .order_by(count.desc(), KnowledgeItem.source_type)
    )
    return [(str(row[0]), int(row[1])) for row in rows]


def library_counts(db: Session) -> dict[str, int]:
    by_status = status_counts(db)
    indexed, chunks = db.execute(
        select(func.count(), func.coalesce(func.sum(IndexRevision.chunk_count), 0))
        .select_from(KnowledgeItem)
        .join(IndexRevision, IndexRevision.id == KnowledgeItem.active_revision_id)
        .where(IndexRevision.status == RevisionStatus.ACTIVE)
    ).one()
    return {
        "indexed": indexed,
        "chunks": int(chunks),
        "waiting": by_status.get(ItemStatus.PENDING, 0) + by_status.get(ItemStatus.PROCESSING, 0),
        "failed": by_status.get(ItemStatus.FAILED, 0),
        "total": sum(by_status.values()),
    }
