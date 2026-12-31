import pytest
from fastapi.routing import APIRoute

from tests.conftest import Studio

PUBLIC = {"/health", "/login", "/setup", "/api/auth/login", "/api/auth/setup", "/branding/logo"}


def _routes(router) -> list[APIRoute]:
    found = []
    for route in router.routes:
        if isinstance(route, APIRoute):
            found.append(route)
        elif hasattr(route, "original_router"):  # FastAPI keeps included routers nested
            found.extend(_routes(route.original_router))
    return found


def test_every_other_route_requires_the_owner(studio: Studio) -> None:
    csrf = studio.csrf
    studio.client.cookies.clear()
    routes = _routes(studio.client.app)
    assert len(routes) > 30
    for route in routes:
        if route.path in PUBLIC:
            continue
        path = route.path.replace("{item_id}", "x").replace("{conversation_id}", "x")
        for method in route.methods:
            response = studio.request(method, path, headers={"x-csrf-token": csrf}, json={})
            redirected = response.headers.get("location") == "/login"
            assert response.status_code == 401 or redirected, (method, path, response.status_code)


@pytest.mark.parametrize("token", ["", "wrong"])
def test_changes_need_a_csrf_token(studio: Studio, token: str) -> None:
    for method, path in [
        ("POST", "/api/knowledge/context"),
        ("POST", "/api/knowledge/upload"),
        ("PATCH", "/api/settings"),
        ("PATCH", "/api/settings/branding"),
        ("PATCH", "/api/settings/prompt"),
        ("DELETE", "/api/settings/prompt"),
        ("POST", "/api/settings/logo"),
        ("DELETE", "/api/settings/logo"),
        ("PUT", "/api/settings/gemini-key"),
        ("DELETE", "/api/settings/gemini-key"),
        ("POST", "/api/chat/stream"),
        ("POST", "/api/auth/logout"),
        ("DELETE", "/api/knowledge/x"),
    ]:
        body = {"title": "t", "text": "t"} if "context" in path else {"question": "q"}
        body = {} if "settings" in path else body
        response = studio.request(method, path, headers={"x-csrf-token": token}, json=body)
        assert response.json()["error"]["code"] == "invalid_csrf", path


def test_preauth_csrf_is_bound_to_the_browser(fresh: Studio) -> None:
    fresh.load_csrf("/setup")
    fresh.client.cookies.clear()
    fresh.client.cookies.set("openrag_csrf", "planted")
    body = {"username": "abc", "password": "x" * 12, "password_confirm": "x" * 12}
    assert fresh.post("/api/auth/setup", json=body).status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "https://evil.example"},
        {"origin": "null"},
        {"sec-fetch-site": "cross-site"},
    ],
)
def test_foreign_origins_are_refused(studio: Studio, headers: dict[str, str]) -> None:
    response = studio.post("/api/conversations", json={}, headers=headers)
    assert response.json()["error"]["code"] == "invalid_origin"


def test_unknown_hosts_are_refused(studio: Studio) -> None:
    response = studio.client.get("/login", headers={"host": "rebind.example"})
    assert response.json()["error"]["code"] == "invalid_host"
    assert studio.client.get("/health", headers={"host": "10.0.0.5"}).status_code == 200


def test_security_headers(studio: Studio) -> None:
    headers = studio.client.get("/").headers
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert "unsafe" not in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "no-store"
    assert "access-control-allow-origin" not in headers


def test_oversized_bodies_are_cut_off(studio: Studio) -> None:
    big = b'{"title": "' + b"x" * 300_000 + b'"}'
    kwargs = {"headers": {"content-type": "application/json"}}
    declared = studio.post("/api/conversations", content=big, **kwargs)
    chunked = studio.post("/api/conversations", content=iter([big]), **kwargs)
    for response in (declared, chunked):
        assert (response.status_code, response.json()["error"]["code"]) == (413, "too_large")


def test_html_is_escaped_everywhere(studio: Studio) -> None:
    attack = "<script>alert(1)</script>"
    item = studio.add_text(attack, f"{attack} lantern")
    studio.chat.pieces = [attack, " [1]"]
    conversation = studio.ask(f"{attack} lantern")[0][1]["conversation_id"]
    for path in ("/", "/knowledge", f"/knowledge/{item['id']}", f"/chat/{conversation}"):
        page = studio.client.get(path).text
        assert attack not in page, path
        assert "&lt;script&gt;" in page, path


def test_error_pages(studio: Studio) -> None:
    page = studio.client.get("/knowledge/missing")
    assert page.status_code == 404 and ">Not found</h1>" in page.text
    api = studio.client.get("/api/knowledge/missing")
    assert api.json() == {
        "error": {"code": "not_found", "message": "This knowledge item was not found."}
    }
