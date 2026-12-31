"""Split source units into chunks while keeping an accurate locator for each chunk."""

import hashlib
import uuid
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.rag.loaders import SourceUnit

# Prefer paragraph, line, sentence and word boundaries, in that order.
SEPARATORS = ["\n\n", "\n", ". ", "? ", "! ", "。", " ", ""]


@dataclass(frozen=True)
class ChunkDraft:
    text: str
    locator: str

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


def chunk_id(revision_id: str, ordinal: int) -> str:
    """Deterministic, so writing the same revision twice updates vectors in place."""
    return str(uuid.uuid5(uuid.UUID(revision_id), str(ordinal)))


def split_units(units: Sequence[SourceUnit], chunk_size: int, overlap: int) -> list[ChunkDraft]:
    if chunk_size <= 0 or not 0 <= overlap < chunk_size:
        raise ValueError("overlap must be at least 0 and smaller than chunk_size")
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=overlap,
        separators=SEPARATORS,
        keep_separator="end",
        add_start_index=True,
    )
    drafts: list[ChunkDraft] = []
    # Only neighbours of the same kind and section may share a chunk.
    for (mergeable, _, _), group in groupby(units, key=lambda u: (u.mergeable, u.unit, u.section)):
        if mergeable:
            drafts.extend(_pack(list(group), splitter, chunk_size, overlap))
        else:
            for unit in group:
                drafts.extend(_split(unit, splitter))
    return [draft for draft in drafts if draft.text.strip()]


def _split(unit: SourceUnit, splitter: RecursiveCharacterTextSplitter) -> Iterator[ChunkDraft]:
    for document in splitter.create_documents([unit.text]):
        text = document.page_content
        first = last = unit.number
        if unit.unit == "Line":
            first += unit.text.count("\n", 0, max(document.metadata["start_index"], 0))
            last = first + text.count("\n")
        yield ChunkDraft(text, _locator(unit, first, last))


def _pack(
    units: Iterable[SourceUnit],
    splitter: RecursiveCharacterTextSplitter,
    chunk_size: int,
    overlap: int,
) -> Iterator[ChunkDraft]:
    """Combine small units (rows, paragraphs) up to chunk_size without cutting any of them.

    Overlap is made of whole trailing units, so a repeated row is still a complete row.
    """
    current: list[SourceUnit] = []
    fresh = False  # does `current` hold anything not yet emitted?

    def emit() -> ChunkDraft:
        text = "\n\n".join(unit.text for unit in current)
        return ChunkDraft(text, _locator(current[0], current[0].number, current[-1].number))

    for unit in units:
        if len(unit.text) > chunk_size:
            if fresh:
                yield emit()
            current, fresh = [], False
            yield from _split(unit, splitter)
            continue
        if current and _joined_length([*current, unit]) > chunk_size:
            if fresh:
                yield emit()
            while current and (
                _joined_length(current) > overlap or _joined_length([*current, unit]) > chunk_size
            ):
                current.pop(0)
        current.append(unit)
        fresh = True
    if fresh:
        yield emit()


def _joined_length(units: Sequence[SourceUnit]) -> int:
    return sum(len(unit.text) for unit in units) + 2 * max(len(units) - 1, 0)


def _locator(unit: SourceUnit, first: int, last: int) -> str:
    position = f"{unit.unit} {first}" if first == last else f"{unit.unit}s {first}–{last}"
    page = f"About page {unit.page}" if unit.page else None
    return " · ".join(part for part in (unit.section, page, position) if part)
