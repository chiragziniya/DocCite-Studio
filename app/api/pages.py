"""Server-rendered pages and the HTMX partials that refresh parts of them."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.api.settings import dashboard_view, settings_view
from app.dependencies import (
    DbDep,
    OptionalAuthDep,
    ServicesDep,
    cookie_name,
    preauth_csrf_token,
)
from app.errors import AppError, not_found
from app.schemas import MessageOut
from app.security import new_token
from app.services.auth import AuthContext, owner_exists
from app.services.branding import load_branding, logo_file
from app.services.container import Services
from app.services.conversations import (
    get_conversation,
    last_messages,
    list_conversations,
    list_messages,
)
from app.services.knowledge import get_knowledge, list_knowledge, status_counts, type_counts

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).resolve().parent.parent / "templates")

PAGE_SIZE = 20
SOURCE_LABELS = {
    "pdf": "PDF",
    "docx": "Word",
    "md": "Markdown",
    "txt": "Text",
    "csv": "CSV",
    "manual": "Note",
}
SOURCE_ICONS = {
    "pdf": "file-text",
    "docx": "file-type",
    "md": "file-code",
    "txt": "file",
    "csv": "file-spreadsheet",
    "manual": "notebook-pen",
}
# Settings sections: key, label, icon and description, in menu order.
SETTINGS_SECTIONS = [
    ("answers", "Answers", "sparkles", "Chat model, answer prompt, passages, chunk size"),
    ("gemini", "Google Gemini", "key-round", "API key, embedding model, connection test"),
    ("index", "Vector index", "database", "Storage provider, health check, rebuild"),
    ("branding", "Branding", "image", "Name and logo shown in the interface"),
    ("appearance", "Appearance", "palette", "Dark or light mode and accent colour"),
    ("security", "Security", "shield-check", "Password and signed-in sessions"),
]


def _format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _format_date(value: datetime) -> str:
    # UTC without JavaScript; app.js rewrites <time> elements to local time.
    return value.strftime("%d %b %Y, %H:%M UTC")


templates.env.filters["filesize"] = _format_size
templates.env.filters["datetime"] = _format_date
templates.env.globals["source_labels"] = SOURCE_LABELS
templates.env.globals["source_icons"] = SOURCE_ICONS
templates.env.globals["settings_sections"] = SETTINGS_SECTIONS


class _Redirect(Exception):
    def __init__(self, location: str) -> None:
        self.location = location


async def redirect_handler(request: Request, exc: Exception) -> RedirectResponse:
    assert isinstance(exc, _Redirect)  # noqa: S101 - narrows the type for mypy
    response = RedirectResponse(exc.location, status_code=303)
    if request.headers.get("hx-request"):
        # HTMX would swap the login page into the partial; make the browser navigate.
        response = RedirectResponse(exc.location, status_code=200)
        response.headers["HX-Redirect"] = exc.location
    return response


def _signed_in(auth: AuthContext | None, db: DbDep) -> AuthContext:
    if auth is None:
        raise _Redirect("/login" if owner_exists(db) else "/setup")
    return auth


def _branding(services: Services) -> dict[str, str]:
    with services.sessions() as db:
        branding = load_branding(db, services.settings)
    return {"app_name": branding.name, "app_logo": branding.logo_url}


def _render(
    request: Request, services: Services, auth: AuthContext | None, name: str, **context: Any
) -> HTMLResponse:
    csrf = auth.csrf_token if auth else ""
    context.setdefault("gemini_configured", services.credentials.configured())
    context.setdefault("progress", services.indexer.progress)
    return templates.TemplateResponse(
        request,
        name,
        {**_branding(services), "auth": auth, "csrf_token": csrf, **context},
    )


def _render_preauth(
    request: Request, services: Services, name: str, **context: Any
) -> HTMLResponse:
    cookie = cookie_name("openrag_csrf", services)
    nonce = request.cookies.get(cookie) or new_token()
    response = templates.TemplateResponse(
        request,
        name,
        {
            **_branding(services),
            "auth": None,
            "csrf_token": preauth_csrf_token(nonce, services),
            **context,
        },
    )
    response.set_cookie(
        cookie,
        nonce,
        httponly=True,
        samesite="lax",
        secure=services.settings.session_cookie_secure,
        path="/",
    )
    return response


@router.get("/branding/logo")
def branding_logo(services: ServicesDep, db: DbDep) -> Response:
    branding = load_branding(db, services.settings)
    if branding.logo_type is None:
        return FileResponse(
            Path(__file__).resolve().parent.parent / "static" / "favicon.svg",
            media_type="image/svg+xml",
        )
    return FileResponse(
        logo_file(services.settings, branding.logo_type),
        media_type=branding.logo_media_type,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/setup")
def setup_page(
    request: Request, auth: OptionalAuthDep, services: ServicesDep, db: DbDep
) -> HTMLResponse:
    if owner_exists(db):
        raise _Redirect("/" if auth else "/login")
    needs_token = bool(services.settings.setup_token.get_secret_value())
    return _render_preauth(request, services, "auth/setup.html", needs_token=needs_token)


@router.get("/login")
def login_page(
    request: Request, auth: OptionalAuthDep, services: ServicesDep, db: DbDep
) -> HTMLResponse:
    if auth:
        raise _Redirect("/")
    if not owner_exists(db):
        raise _Redirect("/setup")
    return _render_preauth(request, services, "auth/login.html")


@router.get("/")
def dashboard_page(
    request: Request, auth: OptionalAuthDep, services: ServicesDep, db: DbDep
) -> HTMLResponse:
    owner = _signed_in(auth, db)
    recent, _ = list_knowledge(db, limit=5)
    return _render(
        request,
        services,
        owner,
        "dashboard.html",
        section="dashboard",
        stats=dashboard_view(services, db),
        settings=settings_view(services, db),
        rows=recent,
        types=type_counts(db),
        **_conversation_context(db, limit=5),
    )


def _conversation_context(db: DbDep, query: str = "", limit: int = 100) -> dict[str, Any]:
    conversations, total = list_conversations(db, query=query, limit=limit)
    return {
        "conversations": conversations,
        "conversation_total": total,
        "previews": last_messages(db, [conversation.id for conversation in conversations]),
        "conversation_query": query,
    }


def _library_context(db: DbDep, q: str, status: str, page: int) -> dict[str, Any]:
    rows, total = list_knowledge(
        db, query=q, status=status, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE
    )
    return {
        "rows": rows,
        "total": total,
        "q": q,
        "status": status,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "busy": any(row.busy for row in rows),
        "counts": status_counts(db),
    }


SearchParam = Annotated[str, Query(max_length=200)]
StatusParam = Annotated[str, Query(pattern="^(|pending|processing|ready|failed|deleting)$")]
PageParam = Annotated[int, Query(ge=1, le=100_000)]


@router.get("/knowledge")
def knowledge_page(
    request: Request,
    auth: OptionalAuthDep,
    services: ServicesDep,
    db: DbDep,
    q: SearchParam = "",
    status: StatusParam = "",
    page: PageParam = 1,
) -> HTMLResponse:
    owner = _signed_in(auth, db)
    return _render(
        request,
        services,
        owner,
        "knowledge/list.html",
        section="knowledge",
        settings=settings_view(services, db),
        **_library_context(db, q, status, page),
    )


@router.get("/partials/knowledge")
def knowledge_partial(
    request: Request,
    auth: OptionalAuthDep,
    services: ServicesDep,
    db: DbDep,
    q: SearchParam = "",
    status: StatusParam = "",
    page: PageParam = 1,
) -> HTMLResponse:
    owner = _signed_in(auth, db)
    context = _library_context(db, q, status, page)
    return _render(request, services, owner, "knowledge/_table.html", **context)


@router.get("/knowledge/{item_id}")
def knowledge_detail_page(
    request: Request, item_id: str, auth: OptionalAuthDep, services: ServicesDep, db: DbDep
) -> HTMLResponse:
    owner = _signed_in(auth, db)
    return _render(
        request,
        services,
        owner,
        "knowledge/detail.html",
        section="knowledge",
        row=get_knowledge(db, item_id),
        target=services.target,
    )


@router.get("/partials/knowledge/{item_id}/status")
def knowledge_status_partial(
    request: Request, item_id: str, auth: OptionalAuthDep, services: ServicesDep, db: DbDep
) -> HTMLResponse:
    owner = _signed_in(auth, db)
    row = get_knowledge(db, item_id)
    response = _render(request, services, owner, "knowledge/_status.html", row=row)
    if not row.busy:
        # Chunk count and preview changed as well, so reload once when work finishes.
        response.headers["HX-Refresh"] = "true"
    return response


@router.get("/chat")
@router.get("/chat/{conversation_id}")
def chat_page(
    request: Request,
    auth: OptionalAuthDep,
    services: ServicesDep,
    db: DbDep,
    conversation_id: str | None = None,
) -> HTMLResponse:
    owner = _signed_in(auth, db)
    conversation, messages, has_more = None, [], False
    if conversation_id:
        conversation = get_conversation(db, conversation_id)
        rows, has_more = list_messages(db, conversation_id)
        messages = [MessageOut.from_model(row) for row in rows]
    return _render(
        request,
        services,
        owner,
        "chat/index.html",
        section="chat",
        conversation=conversation,
        messages=messages,
        has_more=has_more,
        stats=dashboard_view(services, db),
        **_conversation_context(db),
    )


@router.get("/partials/conversations")
def conversations_partial(
    request: Request,
    auth: OptionalAuthDep,
    services: ServicesDep,
    db: DbDep,
    current: Annotated[str, Query(max_length=36)] = "",
    q: SearchParam = "",
) -> HTMLResponse:
    owner = _signed_in(auth, db)
    return _render(
        request,
        services,
        owner,
        "chat/_conversations.html",
        current=current,
        **_conversation_context(db, q),
    )


@router.get("/settings")
@router.get("/settings/{panel}")
def settings_page(
    request: Request,
    auth: OptionalAuthDep,
    services: ServicesDep,
    db: DbDep,
    panel: str = "overview",
) -> HTMLResponse:
    owner = _signed_in(auth, db)
    if panel not in {"overview", *(section[0] for section in SETTINGS_SECTIONS)}:
        raise not_found("This settings page")
    return _render(
        request,
        services,
        owner,
        "settings/index.html",
        section="settings",
        panel=panel,
        settings=settings_view(services, db),
        target=services.target,
    )


def render_error_page(request: Request, error: AppError) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "error.html",
        {
            **_branding(request.app.state.services),
            "auth": None,
            "csrf_token": "",
            "error": error,
        },
        status_code=error.status,
    )
