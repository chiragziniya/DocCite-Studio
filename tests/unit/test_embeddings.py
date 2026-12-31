import json
import math
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.genai.errors import ClientError
from langchain_core.embeddings import Embeddings
from langchain_google_genai._common import GoogleGenerativeAIError

from app.errors import AppError
from app.rag.embeddings import EmbeddingService, create_gemini_embeddings
from tests.conftest import make_settings
from tests.fakes import DIMENSION


class Scripted(Embeddings):
    """Returns or raises the given results in order."""

    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.inputs: list[Any] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.inputs.append(texts)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


class HttpFailure(Exception):
    def __init__(self, code: int) -> None:
        super().__init__("message with secret-key")
        self.code = code


VECTOR = [2.0] + [0.0] * (DIMENSION - 1)


def service(tmp_path: Path, client: Embeddings, **overrides: Any) -> EmbeddingService:
    return EmbeddingService(make_settings(tmp_path, **overrides), lambda _: client, lambda _: None)


def test_prefixes_depend_on_the_model(tmp_path: Path) -> None:
    client = Scripted([VECTOR], [VECTOR])
    current = service(tmp_path, client)
    current.embed_documents(["fact"])
    current.embed_query("why")
    assert client.inputs == [["title: none | text: fact"], ["task: search result | query: why"]]

    client = Scripted([VECTOR])
    service(tmp_path, client, embedding_model="gemini-embedding-001").embed_documents(["fact"])
    assert client.inputs == [["fact"]]


def test_vectors_are_normalized(tmp_path: Path) -> None:
    [vector] = service(tmp_path, Scripted([VECTOR])).embed_documents(["a"])
    assert vector[0] == 1.0


@pytest.mark.parametrize(
    ("result", "code"),
    [
        ([[1.0] * 3], "embedding_dimension"),
        ([[math.nan] * DIMENSION], "embedding_invalid"),
        ([[0.0] * DIMENSION], "embedding_invalid"),
        ([VECTOR, VECTOR], "embedding_mismatch"),
    ],
)
def test_bad_vectors_are_refused(tmp_path: Path, result: Any, code: str) -> None:
    with pytest.raises(AppError) as caught:
        service(tmp_path, Scripted(result)).embed_documents(["a"])
    assert caught.value.code == code


def limited(quota_id: str, delay: str = "35s") -> Exception:
    """The error the installed SDKs produce for Google's documented 429 body."""
    details = [
        {
            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
            "violations": [{"quotaId": quota_id, "quotaValue": "100"}],
        },
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
    ]
    body = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": details}}
    try:
        raise GoogleGenerativeAIError("wrapped secret-key") from ClientError(429, body)
    except GoogleGenerativeAIError as exc:
        return exc


def test_indexing_waits_until_the_minute_is_over(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    waits: list[float] = []
    client = Scripted(limited("RequestsPerMinute-FreeTier"), [VECTOR])
    EmbeddingService(make_settings(tmp_path), lambda _: client, waits.append).embed_documents(["a"])
    assert waits == [61.0]
    assert "quota=RequestsPerMinute-FreeTier limit=100" in caplog.text
    assert "secret-key" not in caplog.text


def test_daily_quota_fails_at_once(tmp_path: Path) -> None:
    client = Scripted(limited("RequestsPerDay-FreeTier"), [VECTOR])
    with pytest.raises(AppError) as caught:
        service(tmp_path, client).embed_documents(["a"])
    assert caught.value.code == "provider_quota_exhausted"
    assert len(client.inputs) == 1


def test_waiting_ends(tmp_path: Path) -> None:
    client = Scripted(*[HttpFailure(429)] * 10)
    with pytest.raises(AppError) as caught:
        service(tmp_path, client).embed_documents(["a"])
    assert caught.value.code == "provider_rate_limited"
    assert len(client.inputs) == 6
    with pytest.raises(AppError):
        service(tmp_path, client).embed_query("a")  # someone is waiting: no long pause
    assert len(client.inputs) == 7


def test_temporary_failures_are_retried(tmp_path: Path) -> None:
    client = Scripted(HttpFailure(429), HttpFailure(503), [VECTOR])
    assert len(service(tmp_path, client).embed_documents(["a"])) == 1


@pytest.mark.parametrize(("status", "code"), [(403, "provider_auth"), (400, "provider_rejected")])
def test_permanent_failures_are_not_retried(tmp_path: Path, status: int, code: str) -> None:
    client = Scripted(HttpFailure(status), [VECTOR])
    with pytest.raises(AppError) as caught:
        service(tmp_path, client).embed_documents(["a"])
    assert caught.value.code == code
    assert "secret-key" not in caught.value.message
    assert len(client.inputs) == 1


def test_missing_key_is_reported_without_contacting_anyone(tmp_path: Path) -> None:
    with pytest.raises(AppError) as caught:
        service(tmp_path, Scripted(), google_api_key="").embed_query("a")
    assert caught.value.code == "gemini_not_configured"


@pytest.mark.parametrize("model", ["gemini-embedding-2", "gemini-embedding-001"])
def test_real_client_sends_one_request_per_text(tmp_path: Path, model: str) -> None:
    """Runs the real LangChain and Google SDK code against an in-memory HTTP transport."""
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        count = len(json.loads(request.content)["requests"])
        return httpx.Response(200, json={"embeddings": [{"values": VECTOR}] * count})

    client = create_gemini_embeddings(make_settings(tmp_path, embedding_model=model))
    api_client = client.client._api_client  # type: ignore[attr-defined]
    api_client._httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
    assert len(client.embed_documents(["one", "two"])) == 2

    [request] = requests
    assert request.url.path.endswith(f"models/{model}:batchEmbedContents")
    parts = json.loads(request.content)["requests"]
    assert len(parts) == 2
    assert all(part["outputDimensionality"] == DIMENSION for part in parts)
    sent_task = {part.get("taskType") for part in parts}
    assert sent_task == ({None} if model == "gemini-embedding-2" else {"RETRIEVAL_DOCUMENT"})
    assert request.extensions["timeout"]["read"] == 60
