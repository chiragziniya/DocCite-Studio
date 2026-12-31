"""Owner-adjustable preferences layered over the environment defaults."""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import AppError
from app.models import AppPreference, IndexRevision, ItemStatus, KnowledgeItem, RevisionStatus
from app.rag.prompts import DEFAULT_SYSTEM_PROMPT
from app.rag.vectorstores.factory import IndexTarget

MAX_SYSTEM_PROMPT_CHARS = 8_000


@dataclass(frozen=True)
class RagSettings:
    chat_model: str
    chunk_size: int
    chunk_overlap: int
    retrieval_top_k: int


@dataclass(frozen=True)
class IndexState:
    """How stored vectors relate to the current configuration."""

    incompatible: int  # other provider or embedding model: cannot be searched at all
    outdated_chunks: int  # searchable, but split with other chunk settings
    leftover_revisions: int  # superseded vectors in an index that is no longer configured

    @property
    def rebuild_required(self) -> bool:
        return self.incompatible > 0


def load_preferences(db: Session) -> AppPreference:
    preference = db.get(AppPreference, 1)
    if preference is None:
        preference = AppPreference(id=1)
        db.add(preference)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            preference = db.get_one(AppPreference, 1)
    return preference


def effective_system_prompt(db: Session) -> str:
    saved = load_preferences(db).system_prompt
    return saved.strip() if saved and saved.strip() else DEFAULT_SYSTEM_PROMPT


def save_system_prompt(db: Session, prompt: str) -> str:
    cleaned = prompt.strip()
    if len(cleaned) < 20 or len(cleaned) > MAX_SYSTEM_PROMPT_CHARS:
        raise AppError(
            422,
            "invalid_prompt",
            f"Enter a prompt of 20 to {MAX_SYSTEM_PROMPT_CHARS:,} characters.",
        )
    preference = load_preferences(db)
    preference.system_prompt = None if cleaned == DEFAULT_SYSTEM_PROMPT.strip() else cleaned
    db.commit()
    return effective_system_prompt(db)


def reset_system_prompt(db: Session) -> str:
    preference = load_preferences(db)
    preference.system_prompt = None
    db.commit()
    return DEFAULT_SYSTEM_PROMPT


def effective_rag_settings(db: Session, settings: Settings) -> RagSettings:
    saved = load_preferences(db)
    model = saved.chat_model
    if model not in settings.approved_chat_models:
        model = settings.gemini_model
    size = min(saved.chunk_size or settings.chunk_size, settings.max_chunk_size)
    overlap = settings.chunk_overlap if saved.chunk_overlap is None else saved.chunk_overlap
    return RagSettings(
        chat_model=model or settings.gemini_model,
        chunk_size=size,
        chunk_overlap=min(overlap, size - 1),
        retrieval_top_k=saved.retrieval_top_k or settings.retrieval_top_k,
    )


def update_preferences(db: Session, settings: Settings, changes: dict[str, object]) -> RagSettings:
    current = effective_rag_settings(db, settings)
    model = changes.get("chat_model", current.chat_model)
    size = changes.get("chunk_size", current.chunk_size)
    overlap = changes.get("chunk_overlap", current.chunk_overlap)
    if model not in settings.approved_chat_models:
        raise AppError(422, "invalid_setting", "Choose one of the listed chat models.")
    if not isinstance(size, int) or size > settings.max_chunk_size:
        raise AppError(
            422,
            "invalid_setting",
            f"Chunk size may not exceed {settings.max_chunk_size} for {settings.embedding_model}.",
        )
    if not isinstance(overlap, int) or overlap >= size:
        raise AppError(422, "invalid_setting", "Chunk overlap must be smaller than chunk size.")
    preference = load_preferences(db)
    for name, value in changes.items():
        setattr(preference, name, value)
    db.commit()
    return effective_rag_settings(db, settings)


def index_state(db: Session, target: IndexTarget, rag: RagSettings) -> IndexState:
    active = (
        select(func.count())
        .select_from(KnowledgeItem)
        .join(IndexRevision, IndexRevision.id == KnowledgeItem.active_revision_id)
        .where(KnowledgeItem.status != ItemStatus.DELETING)
    )
    compatible = IndexRevision.index_identity == target.identity
    return IndexState(
        incompatible=db.scalar(active.where(~compatible)) or 0,
        outdated_chunks=db.scalar(
            active.where(
                compatible,
                (IndexRevision.chunk_size != rag.chunk_size)
                | (IndexRevision.chunk_overlap != rag.chunk_overlap),
            )
        )
        or 0,
        leftover_revisions=db.scalar(
            select(func.count())
            .select_from(IndexRevision)
            .where(IndexRevision.status == RevisionStatus.RETIRED, ~compatible)
        )
        or 0,
    )
