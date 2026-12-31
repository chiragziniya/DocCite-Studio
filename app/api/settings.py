"""Settings, connection tests and dashboard data."""

from fastapi import APIRouter, Depends, File, UploadFile
from langchain_core.messages import HumanMessage

from app.dependencies import DbDep, ServicesDep, require_owner
from app.errors import AppError, describe_provider_error
from app.rag.prompts import DEFAULT_SYSTEM_PROMPT
from app.schemas import (
    BrandingPatch,
    DashboardOut,
    GeminiKeyRequest,
    PromptPatch,
    SettingsOut,
    SettingsPatch,
    SettingsTest,
    StatusOut,
)
from app.services.branding import MAX_LOGO_BYTES, clear_logo, load_branding, save_logo, save_name
from app.services.container import Services
from app.services.conversations import list_conversations
from app.services.knowledge import library_counts
from app.services.settings import (
    effective_rag_settings,
    effective_system_prompt,
    index_state,
    reset_system_prompt,
    save_system_prompt,
    update_preferences,
)

router = APIRouter(prefix="/api", tags=["settings"], dependencies=[Depends(require_owner)])


def settings_view(services: Services, db: DbDep) -> SettingsOut:
    settings = services.settings
    rag = effective_rag_settings(db, settings)
    state = index_state(db, services.target, rag)
    branding = load_branding(db, settings)
    prompt = effective_system_prompt(db)
    return SettingsOut(
        app_name=branding.name,
        has_logo=branding.logo_type is not None,
        gemini_configured=services.credentials.configured(),
        gemini_key_source=services.credentials.source(),
        chat_model=rag.chat_model,
        chat_models=list(settings.approved_chat_models),
        embedding_model=settings.embedding_model,
        embedding_dimension=settings.embedding_dimension,
        vector_store=settings.vector_store,
        chunk_size=rag.chunk_size,
        chunk_overlap=rag.chunk_overlap,
        retrieval_top_k=rag.retrieval_top_k,
        system_prompt=prompt,
        system_prompt_is_default=prompt == DEFAULT_SYSTEM_PROMPT,
        max_chunk_size=settings.max_chunk_size,
        max_upload_mb=settings.max_upload_mb,
        rebuild_required=state.rebuild_required,
        incompatible_items=state.incompatible,
        outdated_items=state.outdated_chunks,
        leftover_revisions=state.leftover_revisions,
    )


def dashboard_view(services: Services, db: DbDep) -> DashboardOut:
    view = settings_view(services, db)
    return DashboardOut(
        **library_counts(db),
        conversations=list_conversations(db, limit=1)[1],
        gemini_configured=view.gemini_configured,
        vector_store=view.vector_store,
        rebuild_required=view.rebuild_required,
    )


@router.get("/dashboard")
def dashboard(services: ServicesDep, db: DbDep) -> DashboardOut:
    return dashboard_view(services, db)


@router.get("/settings")
def get_settings(services: ServicesDep, db: DbDep) -> SettingsOut:
    return settings_view(services, db)


@router.patch("/settings")
def patch_settings(body: SettingsPatch, services: ServicesDep, db: DbDep) -> SettingsOut:
    update_preferences(db, services.settings, body.model_dump(exclude_unset=True))
    return settings_view(services, db)


@router.patch("/settings/branding")
def patch_branding(body: BrandingPatch, services: ServicesDep, db: DbDep) -> SettingsOut:
    save_name(db, body.app_name)
    return settings_view(services, db)


@router.patch("/settings/prompt")
def patch_prompt(body: PromptPatch, services: ServicesDep, db: DbDep) -> SettingsOut:
    save_system_prompt(db, body.system_prompt)
    return settings_view(services, db)


@router.delete("/settings/prompt")
def delete_prompt(services: ServicesDep, db: DbDep) -> SettingsOut:
    reset_system_prompt(db)
    return settings_view(services, db)


@router.post("/settings/logo")
async def upload_logo(services: ServicesDep, db: DbDep, file: UploadFile = File()) -> SettingsOut:
    data = await file.read(MAX_LOGO_BYTES + 1)
    save_logo(db, services.settings, data)
    return settings_view(services, db)


@router.delete("/settings/logo")
def delete_logo(services: ServicesDep, db: DbDep) -> SettingsOut:
    clear_logo(db, services.settings)
    return settings_view(services, db)


@router.post("/settings/test")
def test_connection(body: SettingsTest, services: ServicesDep, db: DbDep) -> StatusOut:
    """Contact the configured provider. Nothing about the target comes from the browser."""
    if body.target == "vector_store":
        store = services.vector_store()
        try:
            health = store.healthcheck()
        except AppError:
            raise
        except Exception as exc:
            raise describe_provider_error(
                exc, f"The {services.target.provider} vector store"
            ) from exc
        return StatusOut(status="ok" if health.ok else "failed", message=health.message)

    # Embedding first: it also verifies the dimension and reports a missing key.
    services.embeddings.embed_query("connection test")
    rag = effective_rag_settings(db, services.settings)
    try:
        model = services.chat_model_factory(services.live_settings(), rag.chat_model)
        model.invoke([HumanMessage("Reply with the word OK.")])
    except Exception as exc:
        raise describe_provider_error(exc, "Gemini") from exc
    return StatusOut(
        status="ok",
        message=f"Gemini answered. {services.settings.embedding_model} and {rag.chat_model} work.",
    )


@router.put("/settings/gemini-key")
def save_gemini_key(body: GeminiKeyRequest, services: ServicesDep, db: DbDep) -> SettingsOut:
    """Store the key encrypted. The response never includes the key itself."""
    services.credentials.save(body.api_key.get_secret_value())
    return settings_view(services, db)


@router.delete("/settings/gemini-key")
def clear_gemini_key(services: ServicesDep, db: DbDep) -> SettingsOut:
    """Remove the key saved in Settings. An environment key, if present, is used again."""
    services.credentials.clear()
    return settings_view(services, db)
