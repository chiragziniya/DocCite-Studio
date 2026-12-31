"""Knowledge library endpoints."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from starlette.datastructures import UploadFile

from app.dependencies import DbDep, ServicesDep, require_owner
from app.errors import DocumentError
from app.schemas import (
    ContextRequest,
    KnowledgeDetail,
    KnowledgeOut,
    KnowledgePage,
    KnowledgePatch,
    StatusOut,
)
from app.services import knowledge as service

router = APIRouter(
    prefix="/api/knowledge", tags=["knowledge"], dependencies=[Depends(require_owner)]
)

UPLOAD_SCHEMA: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {"type": "string", "format": "binary"},
                        "title": {"type": "string", "maxLength": 200},
                    },
                }
            }
        },
    }
}


@router.get("")
def list_items(
    db: DbDep,
    q: Annotated[str, Query(max_length=200)] = "",
    status: Annotated[str, Query(pattern="^(|pending|processing|ready|failed|deleting)$")] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> KnowledgePage:
    rows, total = service.list_knowledge(db, query=q, status=status, limit=limit, offset=offset)
    return KnowledgePage(
        items=[KnowledgeOut.from_row(row) for row in rows], total=total, limit=limit, offset=offset
    )


@router.post("/upload", status_code=202, openapi_extra=UPLOAD_SCHEMA)
async def upload(request: Request, services: ServicesDep) -> KnowledgeOut:
    # The form is read here instead of being declared as a parameter. FastAPI would parse
    # a declared body before authentication, letting strangers fill the temp directory.
    async with request.form(max_files=1, max_fields=5) as form:
        file, title = form.get("file"), form.get("title", "")
        if not isinstance(file, UploadFile) or not isinstance(title, str):
            raise DocumentError("missing_file", "Choose a file to upload.")
        filename, stream = file.filename, file.file

        def store() -> KnowledgeOut:
            with services.sessions() as db:
                item = service.add_upload(
                    db,
                    services.settings,
                    services.indexer,
                    filename=filename,
                    title=title,
                    stream=stream,
                )
                return KnowledgeOut.from_row(service.get_knowledge(db, item.id))

        return await run_in_threadpool(store)


@router.post("/context", status_code=202)
def add_context(body: ContextRequest, db: DbDep, services: ServicesDep) -> KnowledgeOut:
    item = service.add_manual(
        db, services.settings, services.indexer, title=body.title, text=body.text
    )
    return KnowledgeOut.from_row(service.get_knowledge(db, item.id))


@router.post("/reindex-all", status_code=202)
def reindex_all(db: DbDep, services: ServicesDep) -> StatusOut:
    count = service.reindex_all(db, services.indexer)
    return StatusOut(status="queued", message=f"{count} items queued for reindexing.")


@router.get("/{item_id}")
def get_item(item_id: str, db: DbDep) -> KnowledgeDetail:
    return KnowledgeDetail.from_row(service.get_knowledge(db, item_id))


@router.patch("/{item_id}")
def update_item(
    item_id: str, body: KnowledgePatch, db: DbDep, services: ServicesDep
) -> KnowledgeDetail:
    row = service.update_knowledge(
        db, services.settings, services.indexer, item_id, title=body.title, text=body.text
    )
    return KnowledgeDetail.from_row(row)


@router.post("/{item_id}/reindex", status_code=202)
def reindex_item(item_id: str, db: DbDep, services: ServicesDep) -> KnowledgeOut:
    return KnowledgeOut.from_row(service.reindex(db, services.indexer, item_id))


@router.delete("/{item_id}")
def delete_item(item_id: str, response: Response, db: DbDep, services: ServicesDep) -> StatusOut:
    result = service.delete_knowledge(db, services.indexer, item_id, services.target.identity)
    # 502: the item is already hidden from chat, but a provider still holds its vectors.
    response.status_code = {"deleted": 200, "deleting": 202, "failed": 502}[result.status]
    return StatusOut(status=result.status, message=result.message)


@router.get("/{item_id}/download")
def download(item_id: str, db: DbDep, services: ServicesDep) -> FileResponse:
    path, filename = service.source_file(db, services.settings, item_id)
    # A generic type and "attachment" keep the browser from rendering uploaded content.
    return FileResponse(path, media_type="application/octet-stream", filename=filename)
