"""One chat turn, from question to persisted answer, as a stream of events.

This module knows nothing about HTTP; app/api/chat.py encodes the events as SSE.
"""

import asyncio
import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

import anyio
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessageChunk
from pydantic import SecretStr

from app.config import Settings
from app.database import SessionFactory
from app.errors import AppError, ProviderError, describe_provider_error, http_status_of, quota_of
from app.models import MessageSource, MessageStatus
from app.rag.prompts import INSUFFICIENT_EVIDENCE, build_messages, plain_answer, small_talk_reply
from app.rag.retrieval import (
    OVERFETCH_FACTOR,
    RetrievedChunk,
    relevant_hits,
    retrieval_query,
    select_sources,
)
from app.rag.vectorstores.base import VectorStore
from app.rag.vectorstores.factory import IndexTarget
from app.services.conversations import StartedTurn, finish_turn, start_turn
from app.services.settings import (
    RagSettings,
    effective_rag_settings,
    effective_system_prompt,
    index_state,
)

logger = logging.getLogger(__name__)

EXCERPT_CHARS = 1_200
_LABELS = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")

ChatModelFactory = Callable[[Settings, str], BaseChatModel]


@dataclass(frozen=True)
class ChatEvent:
    name: str  # meta, delta, sources, done, error or ping
    data: dict[str, Any]


def create_gemini_chat_model(settings: Settings, model: str) -> BaseChatModel:
    from langchain_google_genai import ChatGoogleGenerativeAI

    # Sampling parameters are left alone: Gemini 3 models ignore or reject them.
    return ChatGoogleGenerativeAI(
        model=model,
        google_api_key=settings.google_api_key,
        timeout=settings.ai_timeout_seconds,
        max_retries=2,
        vertexai=False,
    )


def check_citations(text: str, valid: set[int]) -> tuple[str, set[int]]:
    """Remove labels that were never supplied; return the text and the labels it cites."""
    cited: set[int] = set()

    def replace(match: re.Match[str]) -> str:
        labels = [int(number) for number in match[1].split(",")]
        kept = [label for label in labels if label in valid]
        cited.update(kept)
        if len(kept) == len(labels):
            return match[0]
        return "".join(f"[{label}]" for label in kept)

    return _LABELS.sub(replace, text), cited


class ChatService:
    def __init__(
        self,
        settings: Settings,
        sessions: SessionFactory,
        target: IndexTarget,
        vector_store: Callable[[], VectorStore],
        chat_model_factory: ChatModelFactory,
        gemini_key: Callable[[], str] | None = None,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._target = target
        self._vector_store = vector_store
        self._chat_model_factory = chat_model_factory
        self._gemini_key = gemini_key or (lambda: self._settings.google_api_key.get_secret_value())
        # Conversations with an answer in progress. Only touched on the event loop.
        self._active: set[str] = set()

    def _live_settings(self) -> Settings:
        return self._settings.model_copy(update={"google_api_key": SecretStr(self._gemini_key())})

    async def begin(
        self, conversation_id: str | None, question: str
    ) -> tuple[ChatEvent, AsyncGenerator[ChatEvent]]:
        """Validate and save the question, then return the first event and the rest.

        Problems found here become ordinary HTTP errors, because nothing was sent yet.
        """
        if conversation_id in self._active:
            raise AppError(
                409, "generation_in_progress", "Wait for the current answer or stop it first."
            )
        if conversation_id:
            self._active.add(conversation_id)
        try:
            turn, rag = await asyncio.to_thread(self._start, conversation_id, question)
        except BaseException:
            self._active.discard(conversation_id or "")
            raise
        self._active.add(turn.conversation_id)
        stream = self._stream(turn, rag, question)
        # Closing a generator that never started would skip its `finally` block, so take
        # the first event here. The caller only has to guarantee aclose().
        return await anext(stream), stream

    def _start(self, conversation_id: str | None, question: str) -> tuple[StartedTurn, RagSettings]:
        if not self._gemini_key():
            raise AppError(
                409,
                "gemini_not_configured",
                "Gemini is not configured. Add your API key in Settings.",
            )
        with self._sessions() as db:
            rag = effective_rag_settings(db, self._settings)
            if index_state(db, self._target, rag).rebuild_required:
                raise AppError(
                    409,
                    "reindex_required",
                    "The vector store or embedding model changed. "
                    "Rebuild the index in Settings before chatting.",
                )
            turn = start_turn(db, conversation_id, question, self._settings.max_history_messages)
            return turn, rag

    async def _stream(
        self, turn: StartedTurn, rag: RagSettings, question: str
    ) -> AsyncGenerator[ChatEvent]:
        text = ""
        sources: list[RetrievedChunk] = []
        saved = False
        try:
            yield ChatEvent(
                "meta",
                {
                    "conversation_id": turn.conversation_id,
                    "message_id": turn.assistant_message_id,
                    "title": turn.title,
                },
            )
            greeting = small_talk_reply(question)
            if greeting:
                text = greeting
                yield ChatEvent("delta", {"text": text})
            else:
                sources = await asyncio.to_thread(self._retrieve, turn, rag, question)
                if sources:
                    with self._sessions() as db:
                        prompt = effective_system_prompt(db)
                    messages = build_messages(question, sources, turn.history, system_prompt=prompt)
                    model = self._chat_model_factory(self._live_settings(), rag.chat_model)
                    finish_reason = ""
                    async for chunk in self._with_pings(model.astream(messages)):
                        if chunk is None:
                            yield ChatEvent("ping", {})
                            continue
                        finish_reason = (
                            chunk.response_metadata.get("finish_reason") or finish_reason
                        )
                        if chunk.text:
                            text += chunk.text
                            yield ChatEvent("delta", {"text": str(chunk.text)})
                    _check_finish(text, finish_reason)
                else:
                    text = INSUFFICIENT_EVIDENCE
                    yield ChatEvent("delta", {"text": text})

            text, cited = check_citations(text, {source.label for source in sources})
            text = plain_answer(text)
            await self._finish(turn, text, MessageStatus.COMPLETE, sources=sources, cited=cited)
            saved = True
            yield ChatEvent(
                "sources", {"sources": [source_payload(s, s.label in cited) for s in sources]}
            )
            # `content` replaces what was streamed: citation labels are removed for the chat reply.
            yield ChatEvent(
                "done",
                {"message_id": turn.assistant_message_id, "status": "complete", "content": text},
            )
        except Exception as exc:
            error = describe_provider_error(exc, "Gemini")
            if error.code == "provider_unavailable":
                error = ProviderError(
                    error.code,
                    f"{error.message} If this keeps happening, choose another chat model "
                    "under Settings > Answers.",
                )
            logger.warning(
                "Chat turn failed: %s (%s, HTTP %s)",
                error.code,
                type(exc).__name__,
                http_status_of(exc),
            )
            if http_status_of(exc) == 429:
                quota = quota_of(exc)
                logger.warning("Gemini chat quota=%s limit=%s", quota.name, quota.limit)
            status = MessageStatus.PARTIAL if text else MessageStatus.FAILED
            with suppress(AppError):
                await self._finish(turn, text, status, sources=sources, error=error.message)
            saved = True
            yield ChatEvent(
                "error", {"code": error.code, "message": error.message, "status": status.value}
            )
        finally:
            # Reached without `saved` when the browser disconnected or pressed Stop.
            # The shield lets the write complete although this task is being cancelled.
            if not saved:
                with anyio.CancelScope(shield=True), suppress(AppError):
                    await self._finish(
                        turn, text, MessageStatus.PARTIAL, sources=sources, error="Stopped."
                    )
            self._active.discard(turn.conversation_id)

    def _retrieve(self, turn: StartedTurn, rag: RagSettings, question: str) -> list[RetrievedChunk]:
        query = retrieval_query(question, [past for past, _ in turn.history])
        try:
            hits = self._vector_store().search(query, k=rag.retrieval_top_k * OVERFETCH_FACTOR)
        except AppError:
            raise
        except Exception as exc:
            raise describe_provider_error(exc, f"The {self._target.provider} vector store") from exc
        hits = relevant_hits(hits, self._settings.retrieval_max_distance)
        with self._sessions() as db:
            return select_sources(
                db,
                hits,
                index_identity=self._target.identity,
                top_k=rag.retrieval_top_k,
                max_context_chars=self._settings.max_context_chars,
            )

    async def _with_pings(
        self, stream: AsyncIterator[AIMessageChunk], interval: float = 10
    ) -> AsyncIterator[AIMessageChunk | None]:
        """Yield chunks, or None while waiting, and give up after the configured timeout."""
        waited = 0.0
        pending: asyncio.Future[AIMessageChunk] | None = None
        try:
            while True:
                pending = pending or asyncio.ensure_future(anext(stream))
                done, _ = await asyncio.wait({pending}, timeout=interval)
                if not done:
                    waited += interval
                    if waited >= self._settings.ai_timeout_seconds:
                        raise ProviderError(
                            "provider_timeout", "Gemini did not respond in time. Try again."
                        )
                    yield None
                    continue
                task, pending, waited = pending, None, 0.0
                try:
                    chunk = task.result()
                except StopAsyncIteration:
                    return
                yield chunk
        finally:
            # Close the upstream request, so stopping also stops token usage.
            with anyio.CancelScope(shield=True):
                if pending is not None:
                    pending.cancel()
                    await asyncio.wait({pending})
                close = getattr(stream, "aclose", None)
                if close is not None:
                    await close()

    async def _finish(
        self,
        turn: StartedTurn,
        text: str,
        status: MessageStatus,
        *,
        sources: list[RetrievedChunk],
        cited: set[int] | None = None,
        error: str | None = None,
    ) -> None:
        if cited is None:
            text, cited = check_citations(text, {source.label for source in sources})
            text = plain_answer(text)
        snapshots = [
            MessageSource(
                label=source.label,
                knowledge_id=source.knowledge_id,
                chunk_id=source.chunk_id,
                title=source.title,
                locator=source.locator,
                excerpt=source.text[:EXCERPT_CHARS],
                cited=source.label in cited,
            )
            for source in sources
        ]

        def write() -> None:
            with self._sessions() as db:
                finish_turn(
                    db,
                    turn.assistant_message_id,
                    content=text,
                    status=status,
                    error=error,
                    sources=snapshots,
                )

        await asyncio.to_thread(write)


def source_payload(source: RetrievedChunk, cited: bool) -> dict[str, Any]:
    return {
        "label": source.label,
        "knowledge_id": source.knowledge_id,
        "chunk_id": source.chunk_id,
        "title": source.title,
        "locator": source.locator,
        "excerpt": source.text[:EXCERPT_CHARS],
        "cited": cited,
    }


def _check_finish(text: str, reason: str) -> None:
    """A stream can end without an exception and still not be a complete answer."""
    if reason == "MAX_TOKENS":
        raise ProviderError("answer_truncated", "The answer reached the model's length limit.")
    if reason and reason not in {"STOP", "FINISH_REASON_UNSPECIFIED"}:
        raise ProviderError("answer_blocked", "Gemini stopped the answer (content policy).")
    if not text.strip():
        raise ProviderError("empty_answer", "Gemini returned an empty answer. Try again.")
