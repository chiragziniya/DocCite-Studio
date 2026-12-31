"""Request and response models for the JSON API."""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.models import Conversation, Message
from app.services.knowledge import KnowledgeRow

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ShortTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
NewPassword = Annotated[SecretStr, Field(min_length=12, max_length=256)]
# Login accepts any length up to the maximum: the rules above may change over time.
Password = Annotated[SecretStr, Field(min_length=1, max_length=256)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetupRequest(Request):
    username: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9._-]{3,64}$")
    ]
    password: NewPassword
    password_confirm: Password
    setup_token: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def _passwords_match(self) -> Self:
        if self.password.get_secret_value() != self.password_confirm.get_secret_value():
            raise ValueError("The passwords do not match.")
        return self


class LoginRequest(Request):
    username: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]
    password: Password


class PasswordRequest(Request):
    current_password: Password
    new_password: NewPassword
    new_password_confirm: Password

    @model_validator(mode="after")
    def _passwords_match(self) -> Self:
        if self.new_password.get_secret_value() != self.new_password_confirm.get_secret_value():
            raise ValueError("The new passwords do not match.")
        return self


class ContextRequest(Request):
    title: Title
    text: Annotated[str, Field(min_length=1)]


class KnowledgePatch(Request):
    title: Title | None = None
    text: Annotated[str, Field(min_length=1)] | None = None


class ConversationCreate(Request):
    title: ShortTitle = "New chat"


class ConversationPatch(Request):
    title: ShortTitle


class ChatRequest(Request):
    conversation_id: Annotated[str, Field(max_length=36)] | None = None
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
    ]


class BrandingPatch(Request):
    app_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class PromptPatch(Request):
    system_prompt: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=20, max_length=8000)
    ]


class SettingsPatch(Request):
    chat_model: str | None = None
    chunk_size: Annotated[int, Field(ge=100, le=4000)] | None = None
    chunk_overlap: Annotated[int, Field(ge=0, le=3999)] | None = None
    retrieval_top_k: Annotated[int, Field(ge=1, le=20)] | None = None

    @field_validator("*")
    @classmethod
    def _no_nulls(cls, value: object) -> object:
        if value is None:
            raise ValueError("Leave a setting out instead of sending null.")
        return value


class SettingsTest(Request):
    target: Literal["gemini", "vector_store"]


class StatusOut(BaseModel):
    status: str
    message: str = ""


class KnowledgeOut(BaseModel):
    id: str
    title: str
    kind: str
    source_type: str
    original_filename: str | None
    byte_size: int
    status: str
    busy: bool
    # True while an active revision answers questions, even during or after a failed reindex.
    searchable: bool
    chunk_count: int
    last_error: str | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_row(cls, row: KnowledgeRow) -> Self:
        return cls(**cls._fields(row))

    @staticmethod
    def _fields(row: KnowledgeRow) -> dict[str, object]:
        item = row.item
        return {
            "id": item.id,
            "title": item.title,
            "kind": item.kind,
            "source_type": item.source_type,
            "original_filename": item.original_filename,
            "byte_size": item.byte_size,
            "status": item.status,
            "busy": row.busy,
            "searchable": row.active is not None,
            "chunk_count": row.chunk_count,
            "last_error": item.last_error,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
        }


class KnowledgeDetail(KnowledgeOut):
    preview: str | None
    manual_text: str | None

    @classmethod
    def from_row(cls, row: KnowledgeRow) -> Self:
        return cls(
            **cls._fields(row), preview=row.item.preview_text, manual_text=row.item.manual_text
        )


class KnowledgePage(BaseModel):
    items: list[KnowledgeOut]
    total: int
    limit: int
    offset: int


class ConversationOut(BaseModel):
    id: str
    title: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, conversation: Conversation) -> Self:
        return cls(
            id=conversation.id,
            title=conversation.title,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
        )


class ConversationPage(BaseModel):
    items: list[ConversationOut]
    total: int
    limit: int
    offset: int


class SourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    label: int
    knowledge_id: str | None
    chunk_id: str | None
    title: str
    locator: str
    excerpt: str
    cited: bool


class MessageOut(BaseModel):
    id: str
    position: int
    role: str
    content: str
    status: str
    error: str | None
    created_at: datetime
    sources: list[SourceOut]

    @classmethod
    def from_model(cls, message: Message) -> Self:
        return cls(
            id=message.id,
            position=message.position,
            role=message.role,
            content=message.content,
            status=message.status,
            error=message.error,
            created_at=message.created_at,
            sources=[SourceOut.model_validate(source) for source in message.sources],
        )


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]
    has_more: bool


class GeminiKeyRequest(Request):
    api_key: SecretStr


class SettingsOut(BaseModel):
    app_name: str
    has_logo: bool
    gemini_configured: bool
    gemini_key_source: Literal["settings", "environment", "none"]
    chat_model: str
    chat_models: list[str]
    embedding_model: str
    embedding_dimension: int
    vector_store: str
    chunk_size: int
    chunk_overlap: int
    retrieval_top_k: int
    system_prompt: str
    system_prompt_is_default: bool
    max_chunk_size: int
    max_upload_mb: int
    rebuild_required: bool
    incompatible_items: int
    outdated_items: int
    leftover_revisions: int


class DashboardOut(BaseModel):
    indexed: int
    chunks: int
    waiting: int
    failed: int
    total: int
    conversations: int
    gemini_configured: bool
    vector_store: str
    rebuild_required: bool
