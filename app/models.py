"""ORM entities. Types are limited to what SQLite and PostgreSQL both support."""

import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid.uuid4())


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC timestamps. SQLite drops the offset, so restore it on read."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.astimezone(UTC) if value else None

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime()}  # noqa: RUF012 - SQLAlchemy API


class ItemStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    DELETING = "deleting"


class RevisionStatus(StrEnum):
    BUILDING = "building"
    ACTIVE = "active"
    # Superseded or failed. Kept only while its vectors may still need removing.
    RETIRED = "retired"


class MessageStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"


class Owner(Base):
    """The only account. The primary key can only be 1, so the database itself
    guarantees a single owner even when two setup requests race."""

    __tablename__ = "owner"
    __table_args__ = (CheckConstraint("id = 1", name="ck_owner_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, default=1)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class LoginSession(Base):
    __tablename__ = "session"

    # HMAC of the cookie value: reading the database does not yield usable cookies.
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owner.id", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(index=True)


class KnowledgeItem(Base):
    __tablename__ = "knowledge_item"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))  # "upload" or "manual"
    source_type: Mapped[str] = mapped_column(String(10))  # pdf, docx, md, txt, csv, manual
    original_filename: Mapped[str | None] = mapped_column(String(255))
    storage_key: Mapped[str | None] = mapped_column(String(64))
    byte_size: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    manual_text: Mapped[str | None] = mapped_column(Text)
    preview_text: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), index=True, default=ItemStatus.PENDING)
    # Not a foreign key: it would form a cycle with index_revision.knowledge_id, which
    # SQLite cannot add after the fact. Only app/rag/ingestion.py writes this column.
    active_revision_id: Mapped[str | None] = mapped_column(String(36), index=True)
    last_error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)

    revisions: Mapped[list["IndexRevision"]] = relationship(
        back_populates="item", cascade="all, delete-orphan", passive_deletes=True
    )


class IndexRevision(Base):
    __tablename__ = "index_revision"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    knowledge_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_item.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(20))
    # Where the vectors physically are; see app/rag/vectorstores/factory.py.
    index_identity: Mapped[str] = mapped_column(String(200), index=True)
    embedding_fingerprint: Mapped[str] = mapped_column(String(64))
    embedding_model: Mapped[str] = mapped_column(String(100))
    embedding_dimension: Mapped[int] = mapped_column(Integer)
    chunk_size: Mapped[int] = mapped_column(Integer)
    chunk_overlap: Mapped[int] = mapped_column(Integer)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), index=True, default=RevisionStatus.BUILDING)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    activated_at: Mapped[datetime | None]

    item: Mapped[KnowledgeItem] = relationship(back_populates="revisions")
    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="revision", cascade="all, delete-orphan", passive_deletes=True
    )


class Chunk(Base):
    """Canonical chunk text and provenance. Vector stores only hold derived copies."""

    __tablename__ = "chunk"
    __table_args__ = (UniqueConstraint("revision_id", "ordinal", name="uq_chunk_ordinal"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("index_revision.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    locator: Mapped[str] = mapped_column(String(300))
    char_count: Mapped[int] = mapped_column(Integer)

    revision: Mapped[IndexRevision] = relationship(back_populates="chunks")


class CachedEmbedding(Base):
    """A finished embedding; see app/rag/embedding_cache.py."""

    __tablename__ = "cached_embedding"

    knowledge_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_item.id", ondelete="CASCADE"), primary_key=True
    )
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    vector: Mapped[bytes] = mapped_column(LargeBinary)  # little-endian 32-bit floats


class Conversation(Base):
    __tablename__ = "conversation"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(120), default="New chat")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", passive_deletes=True
    )


class Message(Base):
    __tablename__ = "message"
    __table_args__ = (UniqueConstraint("conversation_id", "position", name="uq_message_position"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversation.id", ondelete="CASCADE"), index=True
    )
    # Explicit order: two messages can share a timestamp.
    position: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(10))  # "user" or "assistant"
    content: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default=MessageStatus.COMPLETE)
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")
    sources: Mapped[list["MessageSource"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="MessageSource.label"
    )


class MessageSource(Base):
    """A snapshot of what was cited, so history stays readable after reindex or deletion.

    knowledge_id and chunk_id are informational and intentionally not foreign keys.
    """

    __tablename__ = "message_source"

    message_id: Mapped[str] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), primary_key=True
    )
    label: Mapped[int] = mapped_column(Integer, primary_key=True)
    knowledge_id: Mapped[str | None] = mapped_column(String(36))
    chunk_id: Mapped[str | None] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(200))
    locator: Mapped[str] = mapped_column(String(300))
    excerpt: Mapped[str] = mapped_column(Text)
    cited: Mapped[bool] = mapped_column(default=False)


class AppPreference(Base):
    """Settings changed in the browser. NULL means "use the .env default".

    ``google_api_key_encrypted`` holds the Gemini key saved in Settings. It is
    encrypted with SECRET_KEY and is never a plaintext preference.
    """

    __tablename__ = "app_preference"
    __table_args__ = (CheckConstraint("id = 1", name="ck_app_preference_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, default=1)
    # Keeps installations that share a PostgreSQL server apart.
    installation_id: Mapped[str] = mapped_column(String(12), default=lambda: uuid.uuid4().hex[:12])
    chat_model: Mapped[str | None] = mapped_column(String(100))
    chunk_size: Mapped[int | None] = mapped_column(Integer)
    chunk_overlap: Mapped[int | None] = mapped_column(Integer)
    retrieval_top_k: Mapped[int | None] = mapped_column(Integer)
    # NULL keeps DEFAULT_SYSTEM_PROMPT from app/rag/prompts.py.
    system_prompt: Mapped[str | None] = mapped_column(Text)
    google_api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    # Browser overrides for the product name and logo. NULL keeps the install default.
    app_name: Mapped[str | None] = mapped_column(String(80))
    logo_type: Mapped[str | None] = mapped_column(String(8))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
