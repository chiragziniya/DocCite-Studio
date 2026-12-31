"""Conversation history and the streaming chat endpoint."""

import json
from collections.abc import AsyncGenerator
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.dependencies import DbDep, ServicesDep, require_owner
from app.rag.generation import ChatEvent
from app.schemas import (
    ChatRequest,
    ConversationCreate,
    ConversationDetail,
    ConversationOut,
    ConversationPage,
    ConversationPatch,
    MessageOut,
)
from app.services import conversations as service

router = APIRouter(prefix="/api", tags=["chat"], dependencies=[Depends(require_owner)])


@router.get("/conversations")
def list_conversations(
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ConversationPage:
    rows, total = service.list_conversations(db, limit=limit, offset=offset)
    items = [ConversationOut.from_model(row) for row in rows]
    return ConversationPage(items=items, total=total, limit=limit, offset=offset)


@router.post("/conversations", status_code=201)
def create_conversation(body: ConversationCreate, db: DbDep) -> ConversationOut:
    return ConversationOut.from_model(service.create_conversation(db, body.title))


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: str,
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    before: Annotated[int | None, Query(ge=0)] = None,
) -> ConversationDetail:
    conversation = service.get_conversation(db, conversation_id)
    messages, has_more = service.list_messages(db, conversation_id, limit=limit, before=before)
    return ConversationDetail(
        **ConversationOut.from_model(conversation).model_dump(),
        messages=[MessageOut.from_model(message) for message in messages],
        has_more=has_more,
    )


@router.patch("/conversations/{conversation_id}")
def rename_conversation(
    conversation_id: str, body: ConversationPatch, db: DbDep
) -> ConversationOut:
    return ConversationOut.from_model(service.rename_conversation(db, conversation_id, body.title))


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, db: DbDep) -> Response:
    service.delete_conversation(db, conversation_id)
    return Response(status_code=204)


def encode_event(event: ChatEvent) -> str:
    if event.name == "ping":
        return ": ping\n\n"  # an SSE comment; keeps proxies from closing an idle stream
    # JSON escapes newlines, so model output can never start a new SSE field.
    return f"event: {event.name}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"


class EventStreamResponse(StreamingResponse):
    """Closes the event generator as soon as the response ends for any reason.

    On a disconnect Starlette cancels the response but leaves the generator to the garbage
    collector. Stopping must reach Gemini and the database immediately instead.
    """

    def __init__(self, first: ChatEvent, events: AsyncGenerator[ChatEvent]) -> None:
        self._events = events

        async def body() -> AsyncGenerator[str]:
            yield encode_event(first)
            async for event in events:
                yield encode_event(event)

        super().__init__(
            body(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},  # tells nginx not to buffer
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._events.aclose()


@router.post("/chat/stream", response_class=StreamingResponse)
async def stream_chat(body: ChatRequest, services: ServicesDep) -> EventStreamResponse:
    first, events = await services.chat.begin(body.conversation_id, body.question)
    return EventStreamResponse(first, events)
