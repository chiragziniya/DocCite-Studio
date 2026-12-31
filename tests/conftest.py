import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import alembic_config
from app.main import create_app
from tests.fakes import DIMENSION, FakeChatModel, FakeEmbeddings

ORIGIN = "http://localhost:8000"
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
USERNAME, PASSWORD = "owner", "correct horse battery"


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's real keys must never reach a test."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def make_settings(directory: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "data_dir": directory,
        "database_url": f"sqlite:///{directory / 'test.db'}",
        "chroma_persist_dir": directory / "chroma",
        "google_api_key": "test-api-key-value",
        "embedding_dimension": DIMENSION,
        # Fake embeddings are farther apart than Gemini's, so tests keep every hit.
        "retrieval_max_distance": 2.0,
    }
    return Settings(_env_file=None, **(values | overrides))


def migrate(settings: Settings) -> None:
    config = alembic_config()
    config.attributes["database_url"] = settings.database_url.get_secret_value()
    config.attributes["configure_logging"] = False
    command.upgrade(config, "head")


class Studio:
    """A running application with a browser-like client."""

    def __init__(self, client: TestClient, embeddings: FakeEmbeddings, chat: FakeChatModel):
        self.client = client
        self.embeddings = embeddings
        self.chat = chat
        self.csrf = ""

    @property
    def services(self) -> Any:
        return self.client.app.state.services  # type: ignore[attr-defined]

    def load_csrf(self, path: str) -> None:
        page = self.client.get(path)
        assert page.status_code == 200, page.text
        self.csrf = page.text.split('name="csrf-token" content="')[1].split('"')[0]

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        headers = {"x-csrf-token": self.csrf, "origin": ORIGIN} | kwargs.pop("headers", {})
        return self.client.request(method, url, headers=headers, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Any:
        return self.request("POST", url, **kwargs)

    def set_up(self) -> None:
        self.load_csrf("/setup")
        body = {"username": USERNAME, "password": PASSWORD, "password_confirm": PASSWORD}
        response = self.post("/api/auth/setup", json=body)
        assert response.status_code == 201, response.text
        self.load_csrf("/")

    def log_in(self, password: str = PASSWORD) -> Any:
        self.load_csrf("/login")
        response = self.post("/api/auth/login", json={"username": USERNAME, "password": password})
        if response.status_code == 200:
            self.load_csrf("/")
        return response

    def upload(self, name: str, content: bytes, title: str = "") -> Any:
        return self.post(
            "/api/knowledge/upload", files={"file": (name, content)}, data={"title": title}
        )

    def add(self, name: str) -> dict[str, Any]:
        """Upload a sample document and wait until it is indexed."""
        response = self.upload(name, (EXAMPLES / name).read_bytes())
        assert response.status_code == 202, response.text
        return self.settled(response.json()["id"])

    def add_text(self, title: str, text: str) -> dict[str, Any]:
        response = self.post("/api/knowledge/context", json={"title": title, "text": text})
        assert response.status_code == 202, response.text
        return self.settled(response.json()["id"])

    def settled(self, item_id: str) -> dict[str, Any]:
        self.services.indexer.wait_idle()
        return self.client.get(f"/api/knowledge/{item_id}").json()

    def ask(self, question: str, conversation_id: str | None = None) -> list[tuple[str, Any]]:
        response = self.post(
            "/api/chat/stream", json={"question": question, "conversation_id": conversation_id}
        )
        assert response.status_code == 200, response.text
        return parse_events(response.text)


def parse_events(body: str) -> list[tuple[str, Any]]:
    events = []
    for record in body.split("\n\n"):
        lines = record.split("\n")
        if lines[0].startswith("event: "):
            events.append((lines[0][7:], json.loads(lines[1].removeprefix("data: "))))
    return events


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Callable[..., Studio]]:
    """Start the app; calling it again after `stop()` simulates a restart."""
    running: list[TestClient] = []

    def stop() -> None:
        while running:
            running.pop().__exit__(None, None, None)

    def _start(**overrides: Any) -> Studio:
        stop()
        settings = make_settings(tmp_path, **overrides)
        migrate(settings)
        embeddings, chat = FakeEmbeddings(), FakeChatModel()
        app = create_app(settings, embeddings=embeddings, chat_model_factory=lambda *_: chat)
        client = TestClient(app, base_url=settings.app_origin, follow_redirects=False)
        client.__enter__()
        running.append(client)
        return Studio(client, embeddings, chat)

    yield _start
    stop()


@pytest.fixture
def fresh(start: Callable[..., Studio]) -> Studio:
    """No owner yet."""
    return start()


@pytest.fixture
def studio(fresh: Studio) -> Studio:
    """Signed in as the owner."""
    fresh.set_up()
    return fresh
