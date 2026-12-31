"""Find candidate chunks and keep only those the database confirms are current."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Chunk, IndexRevision, ItemStatus, KnowledgeItem
from app.rag.vectorstores.base import SearchHit

# Ask for more than needed: stale or duplicate candidates are dropped afterwards.
OVERFETCH_FACTOR = 3
FOLLOW_UP_WORDS = 12
_FOLLOW_UP_START = re.compile(r"^(and|or|also|then|what about|how about)\b", re.IGNORECASE)
_FULL_QUESTION = re.compile(
    r"^(who|what|when|where|why|how|which|is|are|do|does|did|can|could|should)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RetrievedChunk:
    label: int
    chunk_id: str
    knowledge_id: str
    title: str
    locator: str
    text: str


def hit_distance(hit: SearchHit) -> float:
    """Cosine distance, lower is closer."""
    return hit.score


def relevant_hits(hits: Sequence[SearchHit], max_distance: float) -> list[SearchHit]:
    """Drop passages that are only the nearest neighbours of an unrelated question.

    Vector search always returns something. Without this cut-off, a question such as
    "What is the capital of Australia?" would still be sent to the model with whatever
    happened to be closest in the index.
    """
    return [hit for hit in hits if hit_distance(hit) <= max_distance]


def is_follow_up(question: str) -> bool:
    """True when the question is too incomplete to search on its own."""
    text = question.strip()
    words = text.split()
    if not words or len(words) > FOLLOW_UP_WORDS:
        return False
    if _FOLLOW_UP_START.match(text):
        return True
    return len(words) <= 4 and _FULL_QUESTION.match(text) is None


def retrieval_query(question: str, previous_questions: Sequence[str]) -> str:
    """Give short follow-ups ("and for contractors?") the context of the last question.

    A complete question is searched on its own. Mixing it with the previous topic would
    pull in unrelated passages, and an unrelated question would no longer be refused.
    Only the owner's own words are used. Earlier answers could steer the search towards
    whatever the model said before.
    """
    if previous_questions and is_follow_up(question):
        return f"{previous_questions[-1][:1000]}\n{question}"
    return question


def select_sources(
    db: Session,
    hits: Sequence[SearchHit],
    *,
    index_identity: str,
    top_k: int,
    max_context_chars: int,
) -> list[RetrievedChunk]:
    """Resolve hits to canonical text, in rank order and within the context budget."""
    rows = db.execute(
        select(Chunk, KnowledgeItem.id, KnowledgeItem.title)
        .join(IndexRevision, IndexRevision.id == Chunk.revision_id)
        # The join on active_revision_id is what excludes stale, failed and deleted text.
        .join(KnowledgeItem, KnowledgeItem.active_revision_id == IndexRevision.id)
        .where(
            Chunk.id.in_([hit.chunk_id for hit in hits]),
            KnowledgeItem.status != ItemStatus.DELETING,
            IndexRevision.index_identity == index_identity,
        )
    )
    known = {chunk.id: (chunk, item_id, title) for chunk, item_id, title in rows}

    sources: list[RetrievedChunk] = []
    seen: set[str] = set()
    used = 0
    for hit in hits:
        if len(sources) == top_k:
            break
        match = known.get(hit.chunk_id)
        if match is None:
            continue
        chunk, item_id, title = match
        if chunk.content_hash in seen or used + chunk.char_count > max_context_chars:
            continue
        seen.add(chunk.content_hash)
        used += chunk.char_count
        sources.append(
            RetrievedChunk(len(sources) + 1, chunk.id, item_id, title, chunk.locator, chunk.text)
        )
    return sources
