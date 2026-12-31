"""The same contract for every provider. Chroma is real.

pgvector needs a server, so it only runs with a throwaway database:
    TEST_PGVECTOR_URL=postgresql+psycopg://... uv run pytest -m live
"""

import os
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from app.errors import AppError
from app.rag.vectorstores.base import ChunkRecord, VectorStore
from app.rag.vectorstores.factory import current_target
from tests.conftest import Studio, make_settings
from tests.fakes import DIMENSION, FakeEmbeddings


def record(text: str) -> ChunkRecord:
    return ChunkRecord(str(uuid.uuid4()), text, "item", "revision")


def check_contract(store: VectorStore) -> None:
    wick, glass = record("replace the wick"), record("clean the glass with water")
    store.upsert([wick, glass])
    store.upsert([wick])  # idempotent
    hits = store.search("clean glass", k=10)
    assert [hit.chunk_id for hit in hits] == [glass.id, wick.id]
    assert hits[0].score_kind == "cosine_distance"
    assert hits[0].score < hits[1].score
    assert len(store.search("clean glass", k=1)) == 1
    store.upsert([ChunkRecord(wick.id, "clean glass", "item", "revision")])  # replaces
    assert store.search("clean glass", k=1)[0].chunk_id == wick.id
    store.delete([wick.id, str(uuid.uuid4())])
    assert [hit.chunk_id for hit in store.search("clean glass", k=10)] == [glass.id]
    assert store.healthcheck().ok
    store.delete([glass.id])
    assert store.search("clean glass", k=10) == []


def test_chroma(tmp_path: Path) -> None:
    from app.rag.vectorstores.chroma import ChromaVectorStore

    check_contract(ChromaVectorStore(FakeEmbeddings(), tmp_path / "chroma", "contract"))


def test_targets_isolate_installations_and_models(tmp_path: Path) -> None:
    for provider in ("chroma", "pgvector"):
        settings = make_settings(tmp_path, vector_store=provider)
        other_model = make_settings(tmp_path, vector_store=provider, embedding_dimension=768)
        names = {
            current_target(settings, "a" * 12).identity,
            current_target(settings, "b" * 12).identity,
            current_target(other_model, "a" * 12).identity,
        }
        assert len(names) == 3
        assert all(name.startswith(f"{provider}:") for name in names)
    longest = make_settings(tmp_path, vector_store="pgvector", pgvector_collection="c" * 31)
    assert len(current_target(longest, "a" * 12).name) <= 63


@pytest.fixture
def pg_url() -> Iterator[str]:
    url = os.environ.get("TEST_PGVECTOR_URL")
    if not url:
        pytest.skip("TEST_PGVECTOR_URL is not set")
    yield url


@pytest.mark.live
def test_pgvector(pg_url: str) -> None:
    from sqlalchemy import create_engine, text

    from app.rag.vectorstores.pgvector import PgVectorStore

    table = f"openrag_test_{uuid.uuid4().hex[:12]}"
    try:
        check_contract(PgVectorStore(FakeEmbeddings(), pg_url, table, DIMENSION))
        PgVectorStore(FakeEmbeddings(), pg_url, table, DIMENSION)  # reopening is fine
        with pytest.raises(AppError) as caught:
            PgVectorStore(FakeEmbeddings(), pg_url, table, 8)
        assert caught.value.code == "vector_dimension_mismatch"
    finally:
        with create_engine(pg_url).begin() as connection:
            connection.execute(text(f'DROP TABLE IF EXISTS "{table}"'))


@pytest.mark.live
def test_everything_on_postgresql(pg_url: str, start: Callable[..., Studio]) -> None:
    """Application data and vectors in PostgreSQL. The database must be empty beforehand."""
    studio = start(database_url=pg_url, vector_store="pgvector", pgvector_url=pg_url)
    studio.set_up()
    item = studio.add("equipment-policy.pdf")
    assert item["status"] == "ready"
    assert "done" in dict(studio.ask("When must equipment be returned?"))
    studio.post(f"/api/knowledge/{item['id']}/reindex")
    assert studio.settled(item["id"])["status"] == "ready"
    assert studio.request("DELETE", f"/api/knowledge/{item['id']}").status_code == 200
