import threading
from collections.abc import Callable
from pathlib import Path

from langchain_core.embeddings import Embeddings

from app.rag.embeddings import EmbeddingService
from tests.conftest import Studio
from tests.fakes import FakeEmbeddings


def test_log_file_describes_work_without_content(studio: Studio, tmp_path: Path) -> None:
    good = studio.add_text("Private title", "The lantern is on the shelf.")
    studio.embeddings.fail_on_call = studio.embeddings.calls + 1
    bad = studio.add_text("Other title", "The kettle is in the kitchen.")
    [path] = tmp_path.rglob("openrag.log")
    log = path.read_text()
    assert f"Indexing {good['id']}: ready" in log
    assert f"Indexing {bad['id']} failed: " in log
    assert not any(text in log for text in ("title", "lantern", "kettle", "secret"))
    assert path.stat().st_mode & 0o077 == 0


def test_shutdown_ends_a_rate_limit_wait_and_requeues(start: Callable[..., Studio]) -> None:
    class Limited(Embeddings):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            error = RuntimeError("limit")
            error.code = 429  # type: ignore[attr-defined]
            raise error

        def embed_query(self, text: str) -> list[float]:
            return FakeEmbeddings().embed_query(text)

    studio = start()
    studio.set_up()
    services = studio.services
    stopping = services.indexer._stopping
    waiting = threading.Event()

    def wait(seconds: float) -> bool:
        waiting.set()
        return stopping.wait(seconds)

    limited = EmbeddingService(services.settings, lambda _: Limited(), wait)
    studio.embeddings.embed_documents = limited.embed_documents  # type: ignore[method-assign]
    item = studio.post("/api/knowledge/context", json={"title": "A", "text": "lantern"}).json()
    assert waiting.wait(10)
    studio = start()  # stops the running application first
    studio.log_in()
    assert studio.settled(item["id"])["status"] == "ready"
