"""The contract every vector provider implements."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ChunkRecord:
    id: str
    text: str
    knowledge_id: str
    revision_id: str

    @property
    def metadata(self) -> dict[str, str]:
        # Titles and locators stay in the relational database, which is authoritative.
        return {"knowledge_id": self.knowledge_id, "revision_id": self.revision_id}


@dataclass(frozen=True)
class SearchHit:
    """A candidate. Only the order of hits is meaningful across providers.

    ``score_kind`` is ``cosine_distance``: lower is closer. It is not a confidence percentage.
    """

    chunk_id: str
    score: float
    score_kind: str


@dataclass(frozen=True)
class ProviderHealth:
    ok: bool
    message: str


class VectorStore(Protocol):
    def upsert(self, chunks: Sequence[ChunkRecord]) -> None:
        """Embed and write chunks. Writing an existing ID replaces it."""

    def search(self, query: str, *, k: int) -> list[SearchHit]:
        """Return up to k candidates, closest first."""

    def delete(self, ids: Sequence[str]) -> None:
        """Remove vectors by ID. Unknown IDs are ignored."""

    def healthcheck(self) -> ProviderHealth:
        """Check connectivity without embedding anything."""
