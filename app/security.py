"""Password hashing, tokens, CSRF, rate limiting and the HTTP security middleware."""

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings
from app.errors import AppError

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")

# argon2-cffi's defaults follow RFC 9106 (Argon2id).
_hasher = PasswordHasher()
# Verified when the username is unknown, so both failures take the same time.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return False
    return password_hash is not None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def keyed_digest(secret: bytes, purpose: str, value: str) -> str:
    return hmac.new(secret, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def tokens_match(expected: str, received: str | None) -> bool:
    return hmac.compare_digest(expected.encode(), (received or "").encode())


class RateLimiter:
    """Counts failures per key in memory. Enough for one process and one account."""

    def __init__(self, limit: int = 10, window_seconds: float = 300) -> None:
        self._limit = limit
        self._window = window_seconds
        self._failures: defaultdict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            for known in list(self._failures):
                entries = self._failures[known]
                while entries and now - entries[0] > self._window:
                    entries.popleft()
                if not entries:
                    del self._failures[known]
            if len(self._failures.get(key, ())) >= self._limit:
                raise AppError(
                    429, "too_many_attempts", "Too many attempts. Wait five minutes and try again."
                )

    def record_failure(self, key: str) -> None:
        with self._lock:
            self._failures[key].append(time.monotonic())


class SecurityMiddleware:
    """Host and origin checks, request size limits and response headers.

    Written as plain ASGI rather than BaseHTTPMiddleware so that request bodies are counted
    while they arrive and streaming responses are not buffered.
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self._settings = settings
        origin = urlsplit(settings.app_origin)
        self._origins = {settings.app_origin}
        self._hosts = {origin.netloc}
        if not settings.is_production:
            # "localhost" and "127.0.0.1" are interchangeable while developing.
            ports = {origin.port or 80, settings.app_port}
            for host in LOOPBACK_HOSTS:
                for port in ports:
                    self._hosts.add(f"{host}:{port}")
                    self._origins.add(f"http://{host}:{port}")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                self._add_headers(scope["path"], MutableHeaders(scope=message))
            await send(message)

        headers = Headers(scope=scope)
        limit = self._body_limit(scope["path"])
        rejection = self._reject(scope, headers, limit)
        if rejection is not None:
            await rejection(scope, receive, send_with_headers)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Content-Length can be absent, so count as well.
                    raise HTTPException(413, "The request is too large.")
            return message

        await self.app(scope, limited_receive, send_with_headers)

    def _reject(self, scope: Scope, headers: Headers, limit: int) -> JSONResponse | None:
        # Health probes address the container directly, so any Host is fine there.
        if scope["path"] == "/health":
            return None
        # Blocks DNS rebinding: another site's name pointing at this machine.
        if headers.get("host", "") not in self._hosts:
            return _error(400, "invalid_host", "Unknown host. Check APP_ORIGIN in .env.")
        if scope["method"] not in SAFE_METHODS:
            origin = headers.get("origin")
            if origin is not None and origin not in self._origins:
                return _error(403, "invalid_origin", "Request from another origin was rejected.")
            if headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
                return _error(403, "invalid_origin", "Request from another origin was rejected.")
        length = headers.get("content-length", "")
        if length.isdigit() and int(length) > limit:
            return _error(413, "too_large", "The request is too large.")
        return None

    def _body_limit(self, path: str) -> int:
        if path == "/api/knowledge/upload":
            return self._settings.max_upload_mb * 1024 * 1024 + 64 * 1024  # multipart overhead
        if path.startswith("/api/knowledge"):
            # JSON escaping can take several bytes per character.
            return self._settings.max_extracted_chars * 6 + 64 * 1024
        return 256 * 1024

    def _add_headers(self, path: str, headers: MutableHeaders) -> None:
        headers["X-Content-Type-Options"] = "nosniff"
        headers["X-Frame-Options"] = "DENY"
        headers["Referrer-Policy"] = "same-origin"
        headers["Cross-Origin-Opener-Policy"] = "same-origin"
        headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'"
        )
        if self._settings.is_production:
            headers["Strict-Transport-Security"] = "max-age=31536000"
        if path.startswith("/static/"):
            headers["Cache-Control"] = "no-cache"  # revalidate through ETag
        else:
            headers["Cache-Control"] = "no-store"


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)
