from collections.abc import Callable
from importlib.util import find_spec

import pytest

from app.rag.prompts import DEFAULT_SYSTEM_PROMPT
from tests.conftest import Studio


def test_secrets_never_leave_the_server(start: Callable[..., Studio]) -> None:
    studio = start(
        pgvector_url="postgresql+psycopg://u:pg-secret-value@127.0.0.1:1/x",
        setup_token="setup-secret-value",
    )
    studio.load_csrf("/setup")
    body = {"username": "owner", "password": "x" * 12, "password_confirm": "x" * 12}
    studio.post("/api/auth/setup", json=body | {"setup_token": "setup-secret-value"})
    for path in ("/", "/settings", "/api/settings", "/api/dashboard", "/api/openapi.json"):
        page = studio.client.get(path)
        assert page.status_code == 200
        for secret in ("test-api-key-value", "pg-secret-value", "setup-secret-value"):
            assert secret not in page.text


def test_preferences_are_validated_and_persist(start: Callable[..., Studio]) -> None:
    studio = start()
    studio.set_up()
    patch = lambda body: studio.request("PATCH", "/api/settings", json=body)  # noqa: E731
    changed = patch({"chunk_size": 500, "chunk_overlap": 0, "retrieval_top_k": 3})
    assert changed.status_code == 200
    for bad in (
        {"chunk_size": 99},
        {"chunk_overlap": 500},
        {"retrieval_top_k": 21},
        {"chat_model": "made-up"},
        {"chunk_size": None},
        {"google_api_key": "x"},
    ):
        assert patch(bad).status_code == 422, bad
    studio = start()
    studio.log_in()
    settings = studio.client.get("/api/settings").json()
    assert (settings["chunk_size"], settings["chunk_overlap"]) == (500, 0)
    assert settings["retrieval_top_k"] == 3
    assert settings["system_prompt_is_default"] is True


def test_answer_prompt_can_be_changed_and_restored(studio: Studio) -> None:
    page = studio.client.get("/settings/answers")
    assert page.status_code == 200
    assert DEFAULT_SYSTEM_PROMPT.splitlines()[0] in page.text

    custom = "Answer only from the supplied excerpts. Keep every reply to one short sentence."
    saved = studio.request("PATCH", "/api/settings/prompt", json={"system_prompt": custom})
    assert saved.status_code == 200
    assert saved.json()["system_prompt"] == custom
    assert saved.json()["system_prompt_is_default"] is False

    studio.add("equipment-policy.pdf")
    studio.ask("When must equipment be returned?")
    assert studio.chat.seen[-1][0].content == custom

    restored = studio.request("DELETE", "/api/settings/prompt")
    assert restored.status_code == 200
    assert restored.json()["system_prompt"] == DEFAULT_SYSTEM_PROMPT
    assert restored.json()["system_prompt_is_default"] is True


def test_changed_chunk_settings_are_flagged_but_searchable(studio: Studio) -> None:
    studio.add("handbook.md")
    settings = studio.request("PATCH", "/api/settings", json={"chunk_size": 400}).json()
    assert (settings["outdated_items"], settings["rebuild_required"]) == (1, False)
    assert "done" in dict(studio.ask("What is the meal allowance?"))


def test_connection_tests(studio: Studio) -> None:
    for target in ("gemini", "vector_store"):
        response = studio.post("/api/settings/test", json={"target": target})
        assert (response.status_code, response.json()["status"]) == (200, "ok")
    assert studio.post("/api/settings/test", json={"target": "http://x"}).status_code == 422


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"vector_store": "pgvector"}, "vector_store_not_configured"),
        (
            {"vector_store": "pgvector", "pgvector_url": "postgresql+psycopg://u:pw@127.0.0.1:1/x"},
            "provider_error" if find_spec("langchain_postgres") else "vector_sdk_missing",
        ),
    ],
)
def test_broken_provider_does_not_stop_the_app(
    start: Callable[..., Studio], overrides: dict[str, str], code: str
) -> None:
    studio = start(**overrides)
    studio.set_up()
    response = studio.post("/api/settings/test", json={"target": "vector_store"})
    assert response.json()["error"]["code"] == code
    assert "pw" not in response.text
    item = studio.add_text("Note", "text")
    assert item["status"] == "failed" and item["last_error"]


def test_application_works_without_a_key(start: Callable[..., Studio]) -> None:
    studio = start(google_api_key="")
    studio.set_up()
    for path in ("/", "/knowledge", "/chat", "/settings"):
        page = studio.client.get(path)
        assert page.status_code == 200 and "/settings/gemini" in page.text
    response = studio.post("/api/chat/stream", json={"question": "Hello?"})
    assert (response.status_code, response.json()["error"]["code"]) == (
        409,
        "gemini_not_configured",
    )
    assert studio.client.get("/api/conversations").json()["total"] == 0


SAVED_KEY = "saved-gemini-key-value"


def test_gemini_key_can_be_saved_in_settings(start: Callable[..., Studio]) -> None:
    studio = start(google_api_key="")
    studio.set_up()
    saved = studio.request("PUT", "/api/settings/gemini-key", json={"api_key": SAVED_KEY})
    assert saved.status_code == 200
    body = saved.json()
    assert body["gemini_configured"] is True
    assert body["gemini_key_source"] == "settings"
    assert SAVED_KEY not in saved.text
    for path in ("/", "/settings/gemini", "/api/settings", "/api/dashboard", "/api/openapi.json"):
        page = studio.client.get(path)
        assert page.status_code == 200
        assert SAVED_KEY not in page.text
    assert "done" in dict(studio.ask("Hello?"))

    studio = start(google_api_key="")
    studio.log_in()
    settings = studio.client.get("/api/settings").json()
    assert settings["gemini_configured"] is True
    assert settings["gemini_key_source"] == "settings"
    assert SAVED_KEY not in studio.client.get("/settings/gemini").text

    cleared = studio.request("DELETE", "/api/settings/gemini-key")
    assert cleared.status_code == 200
    assert cleared.json()["gemini_configured"] is False
    assert cleared.json()["gemini_key_source"] == "none"


def test_saved_gemini_key_overrides_the_environment(studio: Studio) -> None:
    assert studio.client.get("/api/settings").json()["gemini_key_source"] == "environment"
    saved = studio.request("PUT", "/api/settings/gemini-key", json={"api_key": SAVED_KEY})
    assert saved.json()["gemini_key_source"] == "settings"
    assert studio.services.credentials.api_key() == SAVED_KEY
    cleared = studio.request("DELETE", "/api/settings/gemini-key")
    assert cleared.json()["gemini_key_source"] == "environment"
    assert studio.services.credentials.api_key() == "test-api-key-value"


def test_gemini_key_is_validated_and_kept_off_patch(studio: Studio) -> None:
    assert (
        studio.request("PUT", "/api/settings/gemini-key", json={"api_key": "short"}).status_code
        == 422
    )
    patched = studio.request("PATCH", "/api/settings", json={"google_api_key": SAVED_KEY})
    assert patched.status_code == 422
    assert SAVED_KEY not in studio.client.get("/api/settings").text
