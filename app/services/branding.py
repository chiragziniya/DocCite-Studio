"""Product name and logo shown in the interface."""

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import AppError
from app.services.settings import load_preferences

DEFAULT_APP_NAME = "DocCite Studio"
LEGACY_APP_NAME = "OpenRAG Studio"
MAX_LOGO_BYTES = 512 * 1024
LOGO_TYPES = {
    "png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    "jpg": ("image/jpeg", b"\xff\xd8\xff"),
    "webp": ("image/webp", b"RIFF"),
}


@dataclass(frozen=True)
class Branding:
    name: str
    logo_type: str | None

    @property
    def logo_url(self) -> str:
        return "/branding/logo" if self.logo_type else "/static/favicon.svg"

    @property
    def logo_media_type(self) -> str:
        if self.logo_type is None:
            return "image/svg+xml"
        return LOGO_TYPES[self.logo_type][0]


def display_name(saved: str | None, configured: str) -> str:
    if saved:
        return saved
    if configured.strip() in {"", LEGACY_APP_NAME}:
        return DEFAULT_APP_NAME
    return configured.strip()


def load_branding(db: Session, settings: Settings) -> Branding:
    preference = load_preferences(db)
    logo_type = preference.logo_type if preference.logo_type in LOGO_TYPES else None
    if logo_type and not logo_file(settings, logo_type).is_file():
        logo_type = None
    return Branding(display_name(preference.app_name, settings.app_name), logo_type)


def branding_dir(settings: Settings) -> Path:
    path = (settings.data_dir / "branding").resolve()
    if not path.is_relative_to(settings.data_dir.resolve()):
        raise AppError(500, "invalid_path", "The branding directory is not usable.")
    return path


def logo_file(settings: Settings, logo_type: str) -> Path:
    path = (branding_dir(settings) / f"logo.{logo_type}").resolve()
    if not path.is_relative_to(branding_dir(settings)):
        raise AppError(500, "invalid_path", "The logo path is not usable.")
    return path


def detect_logo_type(data: bytes) -> str:
    if data.startswith(LOGO_TYPES["png"][1]):
        return "png"
    if data.startswith(LOGO_TYPES["jpg"][1]):
        return "jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    raise AppError(422, "invalid_logo", "Use a PNG, JPEG or WebP image.")


def save_name(db: Session, name: str) -> None:
    cleaned = " ".join(name.split())
    if not cleaned or len(cleaned) > 80:
        raise AppError(422, "invalid_name", "Enter a name of 1 to 80 characters.")
    preference = load_preferences(db)
    preference.app_name = cleaned
    db.commit()


def save_logo(db: Session, settings: Settings, data: bytes) -> None:
    if not data:
        raise AppError(422, "invalid_logo", "Choose an image to upload.")
    if len(data) > MAX_LOGO_BYTES:
        raise AppError(422, "invalid_logo", "The logo must be 512 KB or smaller.")
    logo_type = detect_logo_type(data)
    directory = branding_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    for existing in LOGO_TYPES:
        logo_file(settings, existing).unlink(missing_ok=True)
    logo_file(settings, logo_type).write_bytes(data)
    preference = load_preferences(db)
    preference.logo_type = logo_type
    db.commit()


def clear_logo(db: Session, settings: Settings) -> None:
    for existing in LOGO_TYPES:
        logo_file(settings, existing).unlink(missing_ok=True)
    preference = load_preferences(db)
    preference.logo_type = None
    db.commit()
