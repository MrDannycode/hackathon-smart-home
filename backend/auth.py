"""Session authentication and IP rate limiting for remote Smart Home access."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, Response, status
from starlette.requests import HTTPConnection

from backend.config import Settings

SESSION_COOKIE_NAME = "smarthome_session"
LOCAL_IPS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def get_client_ip(conn: HTTPConnection) -> str:
    """Resolve client IP, honoring X-Forwarded-For when routed through a tunnel/proxy."""
    forwarded = conn.headers.get("x-forwarded-for")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    if conn.client and conn.client.host:
        return conn.client.host
    return "unknown"


def is_local_ip(ip: str) -> bool:
    """Return True if the resolved IP is a local loopback address."""
    return ip in LOCAL_IPS


class LoginRateLimiter:
    """Thread-safe sliding-window rate limiter per client IP."""

    def __init__(self, max_attempts: int = 5, window_seconds: int = 60) -> None:
        self._max_attempts = max_attempts
        self._window = window_seconds
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check_and_record(self, ip: str) -> bool:
        """Record an attempt and return True if allowed, False if rate-limited."""
        now = time.monotonic()
        cutoff = now - self._window
        with self._lock:
            dq = self._attempts[ip]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self._max_attempts:
                return False
            dq.append(now)
            return True


def create_session_token(settings: Settings) -> str:
    """Generate an HMAC-SHA256 signed session token with expiry."""
    expires = int(time.time()) + settings.session_ttl_seconds
    nonce = secrets.token_hex(16)
    payload = f"{expires}.{nonce}"
    sig = hmac.new(
        settings.session_secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: str | None, settings: Settings) -> bool:
    """Validate HMAC signature and expiration of a session token."""
    if not token:
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    exp_str, nonce, provided_sig = parts
    try:
        expires = int(exp_str)
    except ValueError:
        return False
    if expires < int(time.time()):
        return False

    payload = f"{exp_str}.{nonce}"
    expected_sig = hmac.new(
        settings.session_secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(provided_sig, expected_sig)


def verify_pin(pin: str, settings: Settings) -> bool:
    """Constant-time 4-digit PIN comparison."""
    return hmac.compare_digest(pin.encode("utf-8"), settings.remote_pin.encode("utf-8"))


def is_connection_authenticated(conn: HTTPConnection, settings: Settings) -> bool:
    """Check whether an HTTP or WebSocket connection is authorized."""
    if not settings.enable_remote_pin:
        return True
    if is_local_ip(get_client_ip(conn)):
        return True
    token = conn.cookies.get(SESSION_COOKIE_NAME)
    return verify_session_token(token, settings)


def set_session_cookie(request: Request, response: Response, settings: Settings) -> None:
    """Attach an HttpOnly, SameSite=Strict session cookie to the response."""
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=create_session_token(settings),
        max_age=settings.session_ttl_seconds,
        httponly=True,
        samesite="strict",
        secure=is_https,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    """Remove the session cookie."""
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/", samesite="strict")


def require_auth(request: Request) -> None:
    """FastAPI dependency enforcing session auth on protected routes."""
    settings: Settings = request.app.state.settings
    if not is_connection_authenticated(request, settings):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Remote PIN authentication required",
        )
