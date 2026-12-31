import asyncio
from collections.abc import AsyncIterator, Callable

import pytest
from langchain_core.outputs import ChatGenerationChunk
from langchain_google_genai.chat_models import GoogleAPIError
from sqlalchemy import select, update

from app.errors import AppError
from app.models import IndexRevision, KnowledgeItem, Message
from app.rag.prompts import INSUFFICIENT_EVIDENCE, SMALL_TALK_REPLY
from app.rag.retrieval import select_sources
from app.rag.vectorstores.base import SearchHit
from tests.conftest import Studio

QUESTION = "When must equipment be returned?"


def history(studio: Studio, conversation_id: str) -> list[dict]:
    return studio.client.get(f"/api/conversations/{conversation_id}").json()["messages"]


def test_answer_streams_with_sources_and_is_saved(studio: Studio) -> None:
    item = studio.add("equipment-policy.pdf")
    events = studio.ask(QUESTION)
    names = [name for name, _ in events]
    assert names == ["meta", "delta", "delta", "delta", "sources", "done"]
    data = dict(events)
    first = data["sources"]["sources"][0]
    assert (first["label"], first["locator"], first["cited"]) == (1, "Page 2", True)
    assert first["knowledge_id"] == item["id"] and "14 days" in first["excerpt"]
    assert data["done"]["content"] == "Equipment must be returned within 14 days."

    question, answer = history(studio, data["meta"]["conversation_id"])
    assert (question["role"], question["content"]) == ("user", QUESTION)
    assert (answer["status"], answer["content"]) == ("complete", data["done"]["content"])
    assert answer["sources"] == data["sources"]["sources"]
    assert data["meta"]["title"] == QUESTION


def test_stream_headers_and_encoding(studio: Studio) -> None:
    studio.add("equipment-policy.pdf")
    studio.chat.pieces = ["Zeile\n\nevent: done\ndata: {}\n\n", "日本語 🏮 [1]"]
    response = studio.post("/api/chat/stream", json={"question": QUESTION})
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.text.count("\nevent: done\n") == 1
    assert "日本語 🏮" in response.text


def test_unknown_citations_are_removed(studio: Studio) -> None:
    studio.add("equipment-policy.pdf")
    studio.chat.pieces = ["Yes [1], maybe [42]."]
    assert dict(studio.ask(QUESTION))["done"]["content"] == "Yes, maybe."


def test_empty_index_refuses_without_calling_the_model(studio: Studio) -> None:
    data = dict(studio.ask(QUESTION))
    assert data["done"]["content"] == INSUFFICIENT_EVIDENCE
    assert data["sources"] == {"sources": []}
    assert studio.chat.seen == []


def test_unrelated_question_is_refused_gently(start: Callable[..., Studio]) -> None:
    studio = start(retrieval_max_distance=0.35)
    studio.set_up()
    studio.add("equipment-policy.pdf")
    store = studio.services.vector_store()
    original = store.search

    def distant(query: str, *, k: int) -> list[SearchHit]:
        return [SearchHit(hit.chunk_id, 0.90, hit.score_kind) for hit in original(query, k=k)]

    store.search = distant  # type: ignore[method-assign]
    data = dict(studio.ask("What is the capital of Australia?"))
    assert data["done"]["content"] == INSUFFICIENT_EVIDENCE
    assert data["sources"] == {"sources": []}
    assert studio.chat.seen == []
    assert "documents you added" in INSUFFICIENT_EVIDENCE


def test_greeting_does_not_search_the_documents(studio: Studio) -> None:
    studio.add("equipment-policy.pdf")
    data = dict(studio.ask("hi"))
    assert data["done"]["content"] == SMALL_TALK_REPLY
    assert data["sources"] == {"sources": []}
    assert studio.chat.seen == []


def test_unrelated_follow_up_is_searched_on_its_own(studio: Studio) -> None:
    studio.add("equipment-policy.pdf")
    conversation_id = dict(studio.ask(QUESTION))["meta"]["conversation_id"]
    seen: list[str] = []
    store = studio.services.vector_store()
    original = store.search

    def tracking(query: str, *, k: int) -> list[SearchHit]:
        seen.append(query)
        return original(query, k=k)

    store.search = tracking  # type: ignore[method-assign]
    studio.ask("What is the capital of Australia?", conversation_id)
    assert seen[-1] == "What is the capital of Australia?"
    studio.ask("And for contractors?", conversation_id)
    assert seen[-1].startswith("What is the capital of Australia?")


@pytest.mark.parametrize(("fail_after", "status"), [(0, "failed"), (1, "partial")])
def test_provider_failure_is_recorded_honestly(
    studio: Studio, fail_after: int, status: str
) -> None:
    studio.add("equipment-policy.pdf")
    studio.chat.fail_after = fail_after
    data = dict(studio.ask(QUESTION))
    assert "done" not in data
    assert data["error"]["status"] == status and "secret" not in str(data["error"])
    answer = history(studio, data["meta"]["conversation_id"])[1]
    assert answer["status"] == status and answer["error"]
    studio.chat.fail_after = None
    assert "done" in dict(studio.ask(QUESTION, data["meta"]["conversation_id"]))


def test_overloaded_model_names_the_status_and_a_way_out(
    studio: Studio, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def overloaded(*_: object, **__: object) -> AsyncIterator[ChatGenerationChunk]:
        raise GoogleAPIError(503, {"error": {"message": "secret", "status": "UNAVAILABLE"}})
        yield

    studio.add("equipment-policy.pdf")
    monkeypatch.setattr(type(studio.chat), "_astream", overloaded)
    error = dict(studio.ask(QUESTION))["error"]
    assert error["code"] == "provider_unavailable"
    assert "HTTP 503" in error["message"] and "Settings > Answers" in error["message"]
    assert "HTTP 503" in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize(
    ("reason", "code"), [("SAFETY", "answer_blocked"), ("MAX_TOKENS", "answer_truncated")]
)
def test_incomplete_answers_are_not_called_complete(studio: Studio, reason: str, code: str) -> None:
    studio.add("equipment-policy.pdf")
    studio.chat.finish_reason = reason
    assert dict(studio.ask(QUESTION))["error"]["code"] == code


def test_stopping_saves_a_partial_answer_and_closes_the_request(studio: Studio) -> None:
    studio.add("equipment-policy.pdf")
    studio.chat.hang_after = 1
    chat = studio.services.chat

    async def scenario() -> str:
        first, events = await chat.begin(None, QUESTION)
        conversation_id = first.data["conversation_id"]
        assert (await anext(events)).name == "delta"
        with pytest.raises(AppError, match="current answer"):
            await chat.begin(conversation_id, "Again?")
        waiting = asyncio.ensure_future(anext(events))
        await asyncio.sleep(0.05)
        waiting.cancel()  # what Starlette does when the browser disconnects
        with pytest.raises(asyncio.CancelledError):
            await waiting
        await events.aclose()
        return conversation_id

    conversation_id = asyncio.run(scenario())
    assert studio.chat.closed == [True]
    answer = history(studio, conversation_id)[1]
    assert (answer["status"], answer["content"]) == ("partial", "Equipment must be returned ")
    studio.chat.hang_after = None
    assert "done" in dict(studio.ask("Again?", conversation_id))


def test_history_contains_only_finished_turns(studio: Studio) -> None:
    studio.add("equipment-policy.pdf")
    conversation_id = dict(studio.ask(QUESTION))["meta"]["conversation_id"]
    studio.chat.fail_after = 1
    studio.ask("This one fails", conversation_id)
    studio.chat.fail_after = None
    studio.ask("And laptops?", conversation_id)
    contents = [str(message.content) for message in studio.chat.seen[-1]]
    assert contents[1:3] == [QUESTION, "Equipment must be returned within 14 days."]
    assert len(contents) == 4 and "And laptops?" in contents[3]


def test_history_is_limited(start: Callable[..., Studio]) -> None:
    studio = start(max_history_messages=2)
    studio.set_up()
    studio.add("equipment-policy.pdf")
    conversation_id = None
    for number in range(4):
        events = dict(studio.ask(f"Question {number} about equipment", conversation_id))
        conversation_id = events["meta"]["conversation_id"]
    assert [m.type for m in studio.chat.seen[-1]] == ["system", "human", "ai", "human"]
    assert studio.chat.seen[-1][1].content == "Question 2 about equipment"


def test_question_limits(studio: Studio) -> None:
    for question in ("", "   ", "x" * 8001):
        assert studio.post("/api/chat/stream", json={"question": question}).status_code == 422
    missing = studio.post("/api/chat/stream", json={"question": "q", "conversation_id": "nope"})
    assert missing.status_code == 404


def test_conversations_can_be_managed(studio: Studio) -> None:
    created = studio.post("/api/conversations", json={}).json()
    url = f"/api/conversations/{created['id']}"
    assert studio.request("PATCH", url, json={"title": "Renamed"}).json()["title"] == "Renamed"
    assert studio.client.get("/api/conversations").json()["total"] == 1
    assert "Renamed" in studio.client.get("/chat").text
    assert studio.request("DELETE", url).status_code == 204
    assert studio.client.get(url).status_code == 404
    with studio.services.sessions() as db:
        assert db.scalars(select(Message)).all() == []


def test_citations_outlive_the_document(studio: Studio) -> None:
    item = studio.add("equipment-policy.pdf")
    conversation_id = dict(studio.ask(QUESTION))["meta"]["conversation_id"]
    studio.request("DELETE", f"/api/knowledge/{item['id']}")
    assert "14 days" in history(studio, conversation_id)[1]["sources"][0]["excerpt"]
    assert dict(studio.ask(QUESTION, conversation_id))["sources"]["sources"] == []


def test_selection_ignores_stale_and_respects_limits(studio: Studio) -> None:
    ids = [studio.add_text(f"T{n}", f"lantern text {n}")["id"] for n in range(3)]
    ids.append(studio.add_text("Copy", "lantern text 0")["id"])
    found = studio.services.vector_store().search("lantern text", k=10)
    found.insert(0, SearchHit("unknown", 0.0, "cosine_distance"))

    def select_with(**changes) -> list[str]:
        options = {
            "index_identity": studio.services.target.identity,
            "top_k": 10,
            "max_context_chars": 1000,
        }
        with studio.services.sessions() as db:
            return [s.text for s in select_sources(db, found, **(options | changes))]

    assert sorted(select_with()) == [f"lantern text {n}" for n in range(3)]  # copy merged
    assert len(select_with(top_k=2)) == 2
    assert len(select_with(max_context_chars=30)) == 2
    assert select_with(index_identity="other") == []
    with studio.services.sessions() as db:
        gone = update(KnowledgeItem).where(KnowledgeItem.id == ids[1])
        db.execute(gone.values(active_revision_id=None))
        db.commit()
    assert "lantern text 1" not in select_with()


def test_chat_is_blocked_until_an_incompatible_index_is_rebuilt(studio: Studio) -> None:
    studio.add("equipment-policy.pdf")
    with studio.services.sessions() as db:
        db.execute(update(IndexRevision).values(index_identity="chroma:old"))
        db.commit()
    response = studio.post("/api/chat/stream", json={"question": QUESTION})
    assert response.json()["error"]["code"] == "reindex_required"
    assert studio.client.get("/api/settings").json()["incompatible_items"] == 1
    assert "must be rebuilt" in studio.client.get("/").text
    assert studio.post("/api/knowledge/reindex-all").status_code == 202
    studio.services.indexer.wait_idle()
    settings = studio.client.get("/api/settings").json()
    assert (settings["rebuild_required"], settings["leftover_revisions"]) == (False, 1)
    assert "done" in dict(studio.ask(QUESTION))
