"""Deterministic stand-ins for Gemini. Used by tests only."""

import asyncio
import hashlib
import math
import re
import threading
from collections.abc import AsyncIterator, Iterator
from typing import Any

from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

DIMENSION = 256


class FakeEmbeddings(Embeddings):
    """Hashes words into buckets, so texts that share words are close to each other."""

    def __init__(self) -> None:
        self.fail_on_call: int | None = None
        self.calls = 0
        self.gate: threading.Event | None = None

    def embed_query(self, text: str) -> list[float]:
        vector = [0.0] * DIMENSION
        for word in re.findall(r"\w+", text.lower()):
            bucket = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4]) % DIMENSION
            vector[bucket] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector] if any(vector) else [1.0] + [0.0] * (DIMENSION - 1)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        if self.gate is not None:
            assert self.gate.wait(10)
        if self.fail_on_call == self.calls:
            raise ConnectionError("secret-connection-string")
        return [self.embed_query(text) for text in texts]


class FakeChatModel(BaseChatModel):
    pieces: list[str] = [  # noqa: RUF012
        "Equipment must be returned ",
        "within 14 days ",
        "[1].",
    ]
    finish_reason: str = "STOP"
    fail_after: int | None = None
    hang_after: int | None = None
    seen: list[list[BaseMessage]] = []  # noqa: RUF012 - copied per instance by Pydantic
    closed: list[bool] = []  # noqa: RUF012

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage("".join(self.pieces)))])

    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        raise NotImplementedError

    async def _astream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        self.seen.append(messages)
        try:
            for index, piece in enumerate(self.pieces):
                if self.fail_after == index:
                    raise ConnectionError("secret-key-in-message")
                if self.hang_after == index:
                    await asyncio.sleep(3600)
                yield ChatGenerationChunk(message=AIMessageChunk(content=piece))
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="", response_metadata={"finish_reason": self.finish_reason}
                )
            )
        finally:
            self.closed.append(True)
