"""Conversation history."""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.errors import AppError, not_found
from app.models import Conversation, Message, MessageSource, MessageStatus, utcnow
from app.rag.prompts import plain_answer

TITLE_LENGTH = 60


def list_conversations(
    db: Session, *, query: str = "", limit: int = 50, offset: int = 0
) -> tuple[list[Conversation], int]:
    matches = Conversation.title.icontains(query.strip(), autoescape=True)
    total = db.scalar(select(func.count()).select_from(Conversation).where(matches)) or 0
    rows = db.scalars(
        select(Conversation)
        .where(matches)
        .order_by(Conversation.updated_at.desc(), Conversation.id)
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


def last_messages(db: Session, conversation_ids: Sequence[str]) -> dict[str, str]:
    """The start of the newest non-empty message per conversation, for list previews."""
    newest = (
        select(Message.conversation_id, func.max(Message.position).label("position"))
        .where(Message.conversation_id.in_(conversation_ids), Message.content != "")
        .group_by(Message.conversation_id)
        .subquery()
    )
    rows = db.execute(
        select(Message.conversation_id, func.substr(Message.content, 1, 120)).join(
            newest,
            (Message.conversation_id == newest.c.conversation_id)
            & (Message.position == newest.c.position),
        )
    )
    return {str(row[0]): plain_answer(str(row[1])) for row in rows}


def get_conversation(db: Session, conversation_id: str) -> Conversation:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise not_found("This conversation")
    return conversation


def create_conversation(db: Session, title: str = "New chat") -> Conversation:
    conversation = Conversation(title=title)
    db.add(conversation)
    db.commit()
    return conversation


def rename_conversation(db: Session, conversation_id: str, title: str) -> Conversation:
    conversation = get_conversation(db, conversation_id)
    conversation.title = title.strip()
    db.commit()
    return conversation


def delete_conversation(db: Session, conversation_id: str) -> None:
    db.delete(get_conversation(db, conversation_id))
    db.commit()


def list_messages(
    db: Session, conversation_id: str, *, limit: int = 100, before: int | None = None
) -> tuple[list[Message], bool]:
    """The latest messages in reading order, and whether older ones exist."""
    query = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .options(selectinload(Message.sources))
        .order_by(Message.position.desc())
        .limit(limit + 1)
    )
    if before is not None:
        query = query.where(Message.position < before)
    rows = list(db.scalars(query))
    return rows[:limit][::-1], len(rows) > limit


@dataclass(frozen=True)
class StartedTurn:
    conversation_id: str
    title: str
    assistant_message_id: str
    # Completed (question, answer) pairs before this turn, oldest first.
    history: list[tuple[str, str]]


def start_turn(
    db: Session, conversation_id: str | None, question: str, max_history_messages: int
) -> StartedTurn:
    """Save the question and an empty answer.

    The answer starts out as "partial", so a crash during generation leaves an honest
    record without any recovery step.
    """
    if conversation_id is None:
        conversation = Conversation(title="New chat")
        db.add(conversation)
        db.flush()
    else:
        conversation = get_conversation(db, conversation_id)
    history = _recent_pairs(db, conversation.id, max_history_messages // 2)
    last = db.scalar(
        select(func.max(Message.position)).where(Message.conversation_id == conversation.id)
    )
    if last is None and conversation.title == "New chat":
        conversation.title = _title_from(question)
    position = 0 if last is None else last + 1
    answer = Message(
        conversation_id=conversation.id,
        position=position + 1,
        role="assistant",
        status=MessageStatus.PARTIAL,
    )
    db.add_all(
        [
            Message(
                conversation_id=conversation.id, position=position, role="user", content=question
            ),
            answer,
        ]
    )
    conversation.updated_at = utcnow()
    db.commit()
    return StartedTurn(conversation.id, conversation.title, answer.id, history)


def _recent_pairs(db: Session, conversation_id: str, count: int) -> list[tuple[str, str]]:
    if count == 0:
        return []
    # Look back further than needed because unfinished answers are skipped.
    messages, _ = list_messages(db, conversation_id, limit=count * 4)
    pairs = [
        (question.content, answer.content)
        for question, answer in pairwise(messages)
        if question.role == "user"
        and answer.role == "assistant"
        and answer.status == MessageStatus.COMPLETE
    ]
    return pairs[-count:]


def _title_from(question: str) -> str:
    title = " ".join(question.split())
    if len(title) <= TITLE_LENGTH:
        return title
    return title[:TITLE_LENGTH].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def finish_turn(
    db: Session,
    message_id: str,
    *,
    content: str,
    status: MessageStatus,
    error: str | None = None,
    sources: list[MessageSource] | None = None,
) -> None:
    message = db.get(Message, message_id)
    if message is None:
        raise AppError(410, "conversation_deleted", "The conversation was deleted meanwhile.")
    message.content = content
    message.status = status
    message.error = error
    message.sources = sources or []
    db.commit()
