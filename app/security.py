"""Shared-key check, HMAC session tokens and a per-minute rate limiter."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
from collections import deque
from dataclasses import dataclass

from fastapi import HTTPException, Request

from .config import Settings


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True)
class Caller:
    kind: str  # "api_key" | "session"
    email: str = ""


def make_session_token(email: str, secret: bytes, hours: int = 24) -> tuple[str, int]:
    """Return (token, expires_at_epoch). Token = base64url(payload).base64url(hmac)."""
    issued_at = int(time.time())
    expires_at = issued_at + max(1, hours) * 3600
    payload = json.dumps(
        {"sub": email, "iat": issued_at, "exp": expires_at}, separators=(",", ":")
    ).encode()
    body = _b64e(payload)
    signature = _b64e(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    return f"{body}.{signature}", expires_at


def read_session_token(token: str, secret: bytes) -> dict:
    """Verify a session token. Raises ValueError when it is malformed, forged or expired."""
    try:
        body, signature = token.split(".", 1)
    except ValueError as exc:
        raise ValueError("malformed token") from exc
    expected = _b64e(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        raise ValueError("bad signature")
    try:
        payload = json.loads(_b64d(body))
    except Exception as exc:  # noqa: BLE001 - any decode failure is a bad token
        raise ValueError("bad payload") from exc
    if not isinstance(payload, dict) or not payload.get("sub"):
        raise ValueError("bad payload")
    if int(payload.get("exp", 0)) <= int(time.time()):
        raise ValueError("expired")
    return payload


def build_auth(settings: Settings):
    """FastAPI dependency: X-API-Key (agents) or Authorization: Bearer (dashboard)."""

    def require_auth(request: Request) -> Caller:
        api_key = request.headers.get("x-api-key", "")
        if (
            settings.shared_key
            and api_key
            and hmac.compare_digest(api_key, settings.shared_key)
        ):
            return Caller(kind="api_key")

        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
            try:
                payload = read_session_token(token, settings.session_secret)
            except ValueError:
                payload = None
            if payload:
                return Caller(kind="session", email=str(payload["sub"]))

        raise HTTPException(
            status_code=401,
            detail="unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return require_auth


def build_api_key_auth(settings: Settings):
    """FastAPI dependency: `X-API-Key` 만 받는다(기계용 엔드포인트).

    대시보드 세션 토큰으로는 통과하지 않는다 — 팀장 피드백 주입(`/inject`)처럼
    피클 AI 만 부르는 자리에 쓴다.
    """

    def require_api_key(request: Request) -> Caller:
        api_key = request.headers.get("x-api-key", "")
        if (
            settings.shared_key
            and api_key
            and hmac.compare_digest(api_key, settings.shared_key)
        ):
            return Caller(kind="api_key")
        raise HTTPException(
            status_code=401,
            detail="X-API-Key required",
            headers={"WWW-Authenticate": "X-API-Key"},
        )

    return require_api_key


class RateLimiter:
    """Sliding one-minute window per caller key."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> tuple[bool, int]:
        if self.per_minute <= 0:
            return True, 0
        now = time.monotonic()
        window = 60.0
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] > window:
                hits.popleft()
            if len(hits) >= self.per_minute:
                retry_after = max(1, int(window - (now - hits[0])) + 1)
                return False, retry_after
            hits.append(now)
            if not hits:  # pragma: no cover - defensive
                self._hits.pop(key, None)
            return True, 0
