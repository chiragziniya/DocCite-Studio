from pathlib import Path

import pytest
from pydantic import ValidationError

from app.rag.embeddings import embedding_fingerprint
from tests.conftest import make_settings

PRODUCTION = {
    "app_env": "production",
    "secret_key": "x" * 32,
    "app_origin": "https://rag.example.com",
    "session_cookie_secure": True,
}


@pytest.mark.parametrize(
    "values",
    [
        {"chunk_size": 0},
        {"chunk_size": 200, "chunk_overlap": 200},
        {"chunk_overlap": -1},
        {"retrieval_top_k": 0},
        {"retrieval_top_k": 21},
        {"retrieval_max_distance": 0},
        {"retrieval_max_distance": 2.1},
        {"max_upload_mb": 0},
        {"vector_store": "unknown"},
        {"app_origin": "localhost:8000"},
        {"app_origin": "https://example.com/path"},
        {"embedding_model": "gemini-embedding-001", "chunk_size": 3000},
    ],
)
def test_invalid_values_are_rejected(tmp_path: Path, values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_settings(tmp_path, **values)


def test_production_accepts_a_complete_configuration(tmp_path: Path) -> None:
    assert make_settings(tmp_path, **PRODUCTION).is_production


@pytest.mark.parametrize(
    "weakened",
    [
        {"secret_key": ""},
        {"secret_key": "short"},
        {"app_origin": "http://rag.example.com"},
        {"session_cookie_secure": False},
    ],
)
def test_production_fails_closed(tmp_path: Path, weakened: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_settings(tmp_path, **(PRODUCTION | weakened))


def test_generated_secret_is_private_and_stable(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.prepare_data_dir()
    first = settings.resolve_secret_key()
    assert len(first) >= 32
    assert settings.resolve_secret_key() == first
    assert (tmp_path / "secret_key").stat().st_mode & 0o777 == 0o600


def test_secrets_do_not_appear_in_repr(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, pgvector_url="postgresql://u:hunter2@db/x")
    assert "test-api-key-value" not in repr(settings)
    assert "hunter2" not in repr(settings)


def test_fingerprint_depends_on_the_vector_space_only(tmp_path: Path) -> None:
    base = embedding_fingerprint(make_settings(tmp_path))
    assert embedding_fingerprint(make_settings(tmp_path, chunk_size=500)) == base
    assert embedding_fingerprint(make_settings(tmp_path, embedding_dimension=768)) != base
    other = make_settings(tmp_path, embedding_model="gemini-embedding-001")
    assert embedding_fingerprint(other) != base
