import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from app.models import CachedEmbedding, Chunk, IndexRevision, ItemStatus, KnowledgeItem
from tests.conftest import EXAMPLES, Studio

SAMPLES = {
    "equipment-policy.pdf": ("within 14 days", "Page 2"),
    "onboarding.docx": ("Safety training", "First week · Paragraphs 2–4"),
    "handbook.md": ("42 euros", "Travel · Lines 14–16"),
    "maintenance-notes.txt": ("LW-204", "Lines 1–8"),
    "products.csv": ("Attic lantern", "Rows 2–5"),
}


def vector_count(studio: Studio) -> int:
    return studio.services.vector_store()._store._collection.count()


def chunk_count(studio: Studio) -> int:
    with studio.services.sessions() as db:
        return db.scalar(select(func.count()).select_from(Chunk))


def hits(studio: Studio, query: str) -> list[str]:
    return [hit.chunk_id for hit in studio.services.vector_store().search(query, k=10)]


@pytest.mark.parametrize("name", SAMPLES)
def test_every_format_is_indexed_with_a_locator(studio: Studio, name: str) -> None:
    item = studio.add(name)
    assert (item["status"], item["last_error"]) == ("ready", None)
    phrase, locator = SAMPLES[name]
    assert phrase in item["preview"]
    with studio.services.sessions() as db:
        located = db.scalars(select(Chunk.locator).where(Chunk.text.contains(phrase))).all()
    assert locator in located


def test_index_survives_a_restart(start: Callable[..., Studio]) -> None:
    studio = start()
    studio.set_up()
    studio.add("equipment-policy.pdf")
    before = hits(studio, "returned within 14 days")
    studio = start()
    studio.log_in()
    assert hits(studio, "returned within 14 days") == before
    assert studio.client.get("/api/dashboard").json()["indexed"] == 1


def test_files_are_stored_privately(studio: Studio, tmp_path: Path) -> None:
    item = studio.upload("../../etc/pass wd.txt", b"harmless text").json()
    assert item["original_filename"] == "pass wd.txt"
    [stored] = (tmp_path / "uploads").iterdir()
    assert stored.name.isalnum() and stored.stat().st_mode & 0o777 == 0o600
    response = studio.client.get(f"/api/knowledge/{item['id']}/download")
    assert response.content == b"harmless text"
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["content-type"] == "application/octet-stream"


@pytest.mark.parametrize(
    ("name", "content", "status", "code"),
    [
        ("run.exe", b"MZ", 422, "unsupported_type"),
        ("macro.docm", b"PK", 422, "unsupported_type"),
        ("fake.pdf", b"not a pdf", 422, "content_mismatch"),
        ("empty.txt", b"", 422, "empty_file"),
        ("latin.txt", b"\xff\xfe\x00", 422, "invalid_encoding"),
        ("big.txt", b"a" * (1024 * 1024 + 1), 413, "too_large"),
    ],
)
def test_rejected_uploads_leave_nothing_behind(
    start: Callable[..., Studio], tmp_path: Path, name: str, content: bytes, status: int, code: str
) -> None:
    studio = start(max_upload_mb=1)
    studio.set_up()
    response = studio.upload(name, content)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert list((tmp_path / "uploads").iterdir()) == []
    assert studio.client.get("/api/knowledge").json()["total"] == 0


def test_duplicate_upload_names_the_existing_item(studio: Studio) -> None:
    item = studio.add("handbook.md")
    response = studio.upload("copy.md", (EXAMPLES / "handbook.md").read_bytes())
    assert response.status_code == 409
    assert response.json()["error"]["existing_id"] == item["id"]


def test_unreadable_document_fails_visibly_and_can_be_retried(studio: Studio) -> None:
    item = studio.settled(studio.upload("bad.csv", b"a,b\n1,2,3\n").json()["id"])
    assert item["status"] == "failed" and "row 2" in item["last_error"]
    assert studio.post(f"/api/knowledge/{item['id']}/reindex").status_code == 202


def test_failed_batch_leaves_no_vectors_and_retry_succeeds(studio: Studio) -> None:
    text = "\n\n".join(f"Paragraph {n}. " + "lantern " * 100 for n in range(80))
    studio.embeddings.fail_on_call = 2
    item = studio.add_text("Long", text)
    assert studio.embeddings.calls == 2  # the first batch had been written
    assert item["status"] == "failed" and not item["searchable"]
    assert "secret" not in item["last_error"]
    assert (vector_count(studio), chunk_count(studio)) == (0, 0)

    studio.post(f"/api/knowledge/{item['id']}/reindex")
    item = studio.settled(item["id"])
    assert item["status"] == "ready"
    assert vector_count(studio) == chunk_count(studio) == item["chunk_count"] > 50


def test_reindex_replaces_instead_of_multiplying(studio: Studio) -> None:
    item = studio.add("handbook.md")
    before, ids = vector_count(studio), set(hits(studio, "travel"))
    studio.post(f"/api/knowledge/{item['id']}/reindex")
    studio.settled(item["id"])
    assert vector_count(studio) == chunk_count(studio) == before
    assert ids.isdisjoint(hits(studio, "travel"))
    with studio.services.sessions() as db:
        assert db.scalar(select(func.count()).select_from(IndexRevision)) == 1


def test_previous_version_answers_until_the_new_one_is_ready(studio: Studio) -> None:
    item = studio.add_text("Opening hours", "The workshop opens at eight.")
    url = f"/api/knowledge/{item['id']}"
    studio.embeddings.fail_on_call = studio.embeddings.calls + 1
    studio.request("PATCH", url, json={"text": "The workshop opens at nine."})
    failed = studio.settled(item["id"])
    assert failed["status"] == "failed" and failed["searchable"]
    sources = dict(studio.ask("When does the workshop open?"))["sources"]["sources"]
    assert "eight" in sources[0]["excerpt"]

    studio.post(f"{url}/reindex")
    studio.settled(item["id"])
    [source] = dict(studio.ask("When does the workshop open?"))["sources"]["sources"]
    assert "nine" in source["excerpt"]


def test_edit_rules(studio: Studio) -> None:
    upload = studio.add("handbook.md")
    url = f"/api/knowledge/{upload['id']}"
    assert studio.request("PATCH", url, json={"title": "Renamed"}).json()["title"] == "Renamed"
    response = studio.request("PATCH", url, json={"text": "new"})
    assert response.json()["error"]["code"] == "not_editable"
    assert (
        studio.post("/api/knowledge/context", json={"title": "t", "text": " "}).status_code == 422
    )
    assert (
        studio.post("/api/knowledge/context", json={"title": " ", "text": "x"}).status_code == 422
    )


def test_delete_removes_everything(studio: Studio, tmp_path: Path) -> None:
    item = studio.add("equipment-policy.pdf")
    response = studio.request("DELETE", f"/api/knowledge/{item['id']}")
    assert (response.status_code, response.json()["status"]) == (200, "deleted")
    assert (vector_count(studio), chunk_count(studio)) == (0, 0)
    assert list((tmp_path / "uploads").iterdir()) == []
    assert studio.client.get(f"/api/knowledge/{item['id']}").status_code == 404


def test_delete_during_indexing_wins(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.knowledge.DELETE_WAIT_SECONDS", 0.05)
    studio.embeddings.gate = threading.Event()
    item = studio.post("/api/knowledge/context", json={"title": "T", "text": "lantern"}).json()
    busy = studio.post(f"/api/knowledge/{item['id']}/reindex")
    assert busy.json()["error"]["code"] == "busy"
    deadline = time.monotonic() + 10
    while studio.embeddings.calls == 0 and time.monotonic() < deadline:
        time.sleep(0.01)  # deleted any earlier, there would be nothing to wait for
    response = studio.request("DELETE", f"/api/knowledge/{item['id']}")
    assert (response.status_code, response.json()["status"]) == (202, "deleting")
    studio.embeddings.gate.set()
    studio.services.indexer.wait_idle()
    assert studio.client.get(f"/api/knowledge/{item['id']}").status_code == 404
    assert (vector_count(studio), chunk_count(studio)) == (0, 0)


def test_failed_deletion_is_hidden_visible_and_repairable(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = studio.add("handbook.md")
    store = studio.services.vector_store()
    with monkeypatch.context() as patch:
        patch.setattr(store, "delete", lambda ids: (_ for _ in ()).throw(OSError("disk")))
        response = studio.request("DELETE", f"/api/knowledge/{item['id']}")
        assert (response.status_code, response.json()["status"]) == (502, "failed")
        assert dict(studio.ask("What is the meal allowance?"))["sources"]["sources"] == []
        assert "Deletion failed" in studio.client.get("/knowledge").text
    assert studio.request("DELETE", f"/api/knowledge/{item['id']}").status_code == 200
    assert vector_count(studio) == 0


def test_interrupted_work_is_recovered_on_start(start: Callable[..., Studio]) -> None:
    studio = start()
    studio.set_up()
    queued, cut_off, removed = (studio.add_text(f"T{n}", f"lantern {n}")["id"] for n in range(3))
    with studio.services.sessions() as db:
        for item_id, status in [
            (queued, ItemStatus.PENDING),
            (cut_off, ItemStatus.PROCESSING),
            (removed, ItemStatus.DELETING),
        ]:
            db.execute(
                update(KnowledgeItem).where(KnowledgeItem.id == item_id).values(status=status)
            )
        db.commit()
    studio = start()
    studio.log_in()
    assert studio.settled(queued)["status"] == "ready"
    assert "interrupted" in studio.settled(cut_off)["last_error"]
    assert studio.client.get(f"/api/knowledge/{removed}").status_code == 404


def test_clean_shutdown_continues_later(start: Callable[..., Studio]) -> None:
    studio = start()
    studio.set_up()
    studio.embeddings.gate = threading.Event()
    text = "\n\n".join(f"Paragraph {n}. " + "lantern " * 100 for n in range(80))
    body = {"title": "Long", "text": text}
    item_id = studio.post("/api/knowledge/context", json=body).json()["id"]
    studio.services.indexer._stopping.set()  # shutdown begins during the first batch
    studio.embeddings.gate.set()
    studio = start()
    studio.log_in()
    assert studio.settled(item_id)["status"] == "ready"
    assert vector_count(studio) == chunk_count(studio)


def test_listing_filters_and_paginates(studio: Studio) -> None:
    for title in ("Alpha 100%", "Beta", "Gamma"):
        studio.add_text(title, title)
    get = lambda query: studio.client.get(f"/api/knowledge?{query}").json()  # noqa: E731
    assert [item["title"] for item in get("q=alpha")["items"]] == ["Alpha 100%"]
    assert get("q=%25")["total"] == 1  # wildcards are matched literally
    page = get("limit=2&offset=2")
    assert (page["total"], len(page["items"])) == (3, 1)
    assert get("status=failed")["total"] == 0
    assert studio.client.get("/api/knowledge?limit=1000").status_code == 422
    assert "Beta" in studio.client.get("/partials/knowledge?q=beta").text


def test_second_process_is_refused(studio: Studio, tmp_path: Path) -> None:
    from app.services.container import Services

    with pytest.raises(RuntimeError, match="single worker"):
        Services(studio.services.settings)


def test_finished_embeddings_are_never_requested_again(start: Callable[..., Studio]) -> None:
    def record(studio: Studio) -> list[str]:
        sent: list[str] = []
        original = studio.embeddings.embed_documents

        def embed(texts: list[str]) -> list[list[float]]:
            vectors = original(texts)
            sent.extend(texts)
            return vectors

        studio.embeddings.embed_documents = embed  # type: ignore[method-assign]
        return sent

    studio = start()
    studio.set_up()
    text = "\n\n".join(f"Paragraph {n}. " + "lantern " * 100 for n in range(80))
    before = record(studio)
    studio.embeddings.fail_on_call = 2
    item = studio.add_text("Long", text)
    assert item["status"] == "failed" and len(before) == 50

    studio = start()  # the saved part also survives a restart
    studio.log_in()
    after = record(studio)
    studio.post(f"/api/knowledge/{item['id']}/reindex")
    item = studio.settled(item["id"])
    assert item["status"] == "ready"
    assert after and not set(before) & set(after)
    assert len(before) + len(after) == item["chunk_count"] == vector_count(studio)
    assert hits(studio, "lantern")

    after.clear()
    studio.post(f"/api/knowledge/{item['id']}/reindex")
    assert studio.settled(item["id"])["status"] == "ready" and after == []

    url = f"/api/knowledge/{item['id']}"
    studio.request("PATCH", url, json={"title": "Long", "text": "A short note."})
    studio.settled(item["id"])
    assert after == ["A short note."]
    with studio.services.sessions() as db:
        assert db.scalar(select(func.count()).select_from(CachedEmbedding)) == 1
    studio.request("DELETE", url)
    studio.services.indexer.wait_idle()
    with studio.services.sessions() as db:
        assert db.scalar(select(func.count()).select_from(CachedEmbedding)) == 0


def test_progress_is_shown_while_indexing(studio: Studio) -> None:
    text = "\n\n".join(f"Paragraph {n}. " + "lantern " * 100 for n in range(80))
    studio.embeddings.gate = threading.Event()
    body = {"title": "Long", "text": text}
    item_id = studio.post("/api/knowledge/context", json=body).json()["id"]
    for _ in range(500):
        if studio.services.indexer.progress:
            break
        time.sleep(0.01)
    assert ">0/" in studio.client.get("/partials/knowledge").text
    assert "per-minute limit" in studio.client.get(f"/partials/knowledge/{item_id}/status").text
    studio.embeddings.gate.set()
    assert studio.settled(item_id)["status"] == "ready"
    assert studio.services.indexer.progress == {}
