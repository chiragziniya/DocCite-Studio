"""Errors that are safe to show to the owner, plus translation of provider failures."""

from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from typing import Any


class AppError(Exception):
    """An expected failure with a stable code and a message that contains no secrets."""

    def __init__(self, status: int, code: str, message: str, **details: object) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def not_found(what: str) -> AppError:
    return AppError(404, "not_found", f"{what} was not found.")


class DocumentError(AppError):
    """The document itself cannot be used; retrying without changing it will not help."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(422, code, message)


class ProviderError(AppError):
    """Gemini or the vector database failed."""

    def __init__(self, code: str, message: str, *, status: int = 502) -> None:
        super().__init__(status, code, message)


def _causes(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def http_status_of(exc: BaseException) -> int | None:
    """Find the HTTP status a provider SDK attached somewhere in the exception chain."""
    for item in _causes(exc):
        for name in ("code", "status_code", "status"):
            value = getattr(item, name, None)
            if isinstance(value, int) and 400 <= value <= 599:
                return value
    return None


@dataclass(frozen=True)
class Quota:
    """What Google says about the limit behind an HTTP 429. Contains no request content."""

    name: str = "not named"
    limit: str = "unknown"
    retry_after: float | None = None

    @property
    def daily(self) -> bool:
        return "perday" in self.name.lower()


def quota_of(exc: BaseException) -> Quota:
    for item in _causes(exc):
        body: Any = getattr(item, "details", None)
        body = body.get("error", body) if isinstance(body, dict) else None
        entries = body.get("details") if isinstance(body, dict) else None
        if not isinstance(entries, list):
            continue
        violations: list[dict[str, Any]] = []
        retry_after = None
        for entry in (entry for entry in entries if isinstance(entry, dict)):
            violations += entry.get("violations") or []
            with suppress(KeyError, ValueError):
                retry_after = float(str(entry["retryDelay"]).removesuffix("s"))
        # Several limits can be exceeded at once; the daily one decides whether waiting helps.
        violations.sort(key=lambda violation: "perday" not in str(violation.get("quotaId")).lower())
        first = violations[0] if violations else {}
        return Quota(
            str(first.get("quotaId", Quota.name)),
            str(first.get("quotaValue", Quota.limit)),
            retry_after,
        )
    return Quota()


def describe_provider_error(exc: BaseException, service: str) -> AppError:
    """Turn any SDK exception into a short, actionable and secret-free error.

    Provider messages are deliberately not passed through: they can echo request content,
    connection strings or keys.
    """
    if isinstance(exc, AppError):
        return exc
    status = http_status_of(exc)
    if status in (401, 403) or (status == 400 and "api key" in str(exc).lower()):
        return ProviderError(
            "provider_auth", f"{service} rejected the credentials. Check the key in .env."
        )
    if status == 404:
        return ProviderError(
            "provider_not_found",
            f"{service} does not know the configured model or index. Check its name in .env.",
        )
    if status == 429 and quota_of(exc).daily:
        return ProviderError(
            "provider_quota_exhausted",
            f"The daily {service} quota is used up. It resets at midnight Pacific time; "
            "try again after that, or enable billing for a higher limit.",
        )
    if status == 429:
        return ProviderError(
            "provider_rate_limited",
            f"{service} rate limit or quota reached. Wait a moment and try again.",
        )
    if any("timeout" in type(item).__name__.lower() for item in _causes(exc)):
        return ProviderError("provider_timeout", f"{service} did not respond in time. Try again.")
    if status is not None and status >= 500:
        return ProviderError(
            "provider_unavailable",
            f"{service} is temporarily unavailable (HTTP {status}). Try again.",
        )
    if status is not None:
        return ProviderError(
            "provider_rejected", f"{service} rejected the request (HTTP {status})."
        )
    return ProviderError(
        "provider_error", f"{service} could not be reached or failed ({type(exc).__name__})."
    )
