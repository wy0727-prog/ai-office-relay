"""AI Office relay — FastAPI application.

Roles
-----
* dashboard (브라우저): signs in with a Google ID token, then reads the room
  feed and sends instructions.
* 메타 뮤즈 / 피클 AI: call the `muse-chat` endpoints with `X-API-Key` and pick
  up only the items whose `source` belongs to them.

Every endpoint below is defined once; `create_app()` builds an isolated
application (its own store, rate limiter and settings) so tests never share
state with the module-level `app` used by uvicorn.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

from . import gemini_client, google_auth, meeting
from .config import Settings
from .security import RateLimiter, build_auth, make_session_token
from .store import Store
from .util import now_iso


def _clip(text: str, limit: int = 400) -> str:
    """맥락으로 넘길 발언을 짧게 줄인다(프롬프트가 길어져 느려지는 것 방지)."""
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def meeting_speaker(source: str | None) -> str:
    return meeting.SPEAKER.get(source or "", "상대")


class GoogleLoginRequest(BaseModel):
    id_token: str = Field(min_length=10, max_length=8192)


class SendRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    target: Literal["muse", "pickle", "gemini"] = "muse"
    meeting_turns: int = Field(default=1, ge=1, le=10)
    topic: str | None = Field(default=None, max_length=500)
    # 회의 참여 구성. API 기본값은 기존 동작(뮤즈+피클)을 유지하고,
    # 웹 화면은 항상 명시로 보낸다(기본 선택 pickle_gemini).
    meeting_mode: Literal["muse_pickle", "pickle_gemini", "all"] = "muse_pickle"

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message must not be blank")
        return value

    @field_validator("topic")
    @classmethod
    def _strip_topic(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class ReplyRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    reply: str = Field(min_length=1, max_length=8000)


class AckRequest(BaseModel):
    id: str | None = Field(default=None, max_length=64)
    ids: list[str] | None = None

    @model_validator(mode="after")
    def _one_of(self) -> "AckRequest":
        if not self.id and not self.ids:
            raise ValueError("id or ids is required")
        return self

    @property
    def targets(self) -> list[str]:
        return [self.id] if self.id else list(self.ids or [])


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = Store(
        settings.state_path,
        max_items=settings.max_items,
        gist_id=settings.gist_id,
        github_token=settings.github_token,
    )
    limiter = RateLimiter(settings.rate_limit_per_minute)
    require_auth = build_auth(settings)

    app = FastAPI(
        title="AI Office Relay",
        version="1.1.0",
        description="비서실 지시 · 메타 뮤즈 · 피클 AI · 제미나이 자동 회의 중계 서버",
    )
    app.state.settings = settings
    app.state.store = store
    app.state.limiter = limiter

    origins = ["*"] if "*" in settings.allowed_origins else settings.allowed_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["Retry-After"],
        max_age=600,
    )

    @app.middleware("http")
    async def rate_limit(request: Request, call_next):
        if request.url.path.startswith("/api/") and request.method != "OPTIONS":
            key = request.headers.get("x-api-key") or (
                request.client.host if request.client else "unknown"
            )
            allowed, retry_after = limiter.check(key)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={
                        "ok": False,
                        "detail": "rate limit exceeded",
                        "retry_after": retry_after,
                    },
                    headers={"Retry-After": str(retry_after)},
                )
        return await call_next(request)

    # ------------------------------------------------------------------ health
    @app.get("/health")
    def health():
        return {
            "ok": True,
            "service": "ai-office-relay",
            "configured": settings.configured,
            "gemini_configured": settings.gemini_configured,
            "gemini_model": settings.gemini_model,
            "time": now_iso(),
        }

    # -------------------------------------------------------------------- auth
    @app.post("/api/auth/google")
    def google_login(payload: GoogleLoginRequest):
        if not settings.google_client_ids:
            return JSONResponse(
                status_code=503,
                content={"ok": False, "detail": "GOOGLE_CLIENT_ID is not configured"},
            )
        if not settings.allowed_emails:
            return JSONResponse(
                status_code=503,
                content={"ok": False, "detail": "ALLOWED_EMAILS is not configured"},
            )
        try:
            claims = google_auth.verify_id_token(
                payload.id_token, settings.google_client_ids
            )
        except google_auth.GoogleTokenError:
            return JSONResponse(
                status_code=401,
                content={"ok": False, "detail": "invalid Google ID token"},
            )

        if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
            return JSONResponse(
                status_code=401, content={"ok": False, "detail": "wrong issuer"}
            )
        audience = claims.get("aud")
        if isinstance(audience, list):
            audience_ok = any(a in settings.google_client_ids for a in audience)
        else:
            audience_ok = audience in settings.google_client_ids
        if not audience_ok:
            return JSONResponse(
                status_code=401, content={"ok": False, "detail": "wrong audience"}
            )
        if str(claims.get("email_verified", "")).lower() not in ("true", "1"):
            return JSONResponse(
                status_code=403,
                content={"ok": False, "detail": "Google e-mail is not verified"},
            )

        email = str(claims.get("email", "")).strip().lower()
        if email not in settings.allowed_emails:
            return JSONResponse(
                status_code=403,
                content={"ok": False, "detail": "e-mail is not allowed"},
            )

        token, expires_at = make_session_token(
            email, settings.session_secret, settings.session_hours
        )
        return {
            "ok": True,
            "token": token,
            "email": email,
            "expires_at": expires_at,
            "expires_in": settings.session_hours * 3600,
        }

    # -------------------------------------------------------- 제미나이 자동 응답
    def _context_for(item: dict) -> str:
        """제미나이에게 넘길 맥락 — 회의면 지난 턴 전부, 단건이면 최근 대화 몇 건."""
        lines: list[str] = []
        if item.get("meeting_id"):
            for turn in store.meeting_history(item["meeting_id"], limit=12):
                if turn["id"] == item["id"]:
                    continue
                said = (turn.get("reply") or "").strip()
                if not said:
                    continue
                lines.append(
                    f"[{turn.get('turn_index')}턴 · {meeting_speaker(turn.get('source'))}] "
                    f"{_clip(said)}"
                )
            if item.get("topic"):
                lines.insert(0, f"안건: {item['topic']}")
        else:
            recent = [
                other
                for other in store.feed(limit=8)
                if other["id"] != item["id"] and (other.get("reply") or "").strip()
            ][-4:]
            for other in recent:
                lines.append(
                    f"[{meeting_speaker(other.get('source'))}] "
                    f"{_clip(other.get('reply') or '')}"
                )
        return "\n".join(lines)

    def _auto_answer_gemini(item_id: str) -> None:
        """`source=gemini` 항목을 서버가 직접 답하고, 다음 턴도 제미나이면 이어서 답한다."""
        try:
            item = store.get(item_id)
            if not item or item.get("status") == "done":
                return
            response = gemini_client.answer(
                settings, item.get("message", ""), _context_for(item)
            )
            try:
                _, follow_up, duplicate = store.reply(item_id, response.text)
            except KeyError:
                return
            if duplicate:
                return
            if follow_up and follow_up.get("source") == "gemini":
                _auto_answer_gemini(follow_up["id"])
        except Exception:  # noqa: BLE001 - 자동 응답 실패가 요청을 깨지 않게
            return

    def _maybe_auto_answer(background: BackgroundTasks, item: dict) -> None:
        if item.get("source") == "gemini":
            background.add_task(_auto_answer_gemini, item["id"])

    # -------------------------------------------------------------- muse-chat
    @app.post("/api/muse-chat/send")
    def send(payload: SendRequest, background: BackgroundTasks, caller=Depends(require_auth)):
        item = store.create_send(
            message=payload.message,
            target=payload.target,
            meeting_turns=payload.meeting_turns,
            topic=payload.topic,
            meeting_mode=payload.meeting_mode,
        )
        _maybe_auto_answer(background, item)
        meeting_payload = None
        if item.get("meeting_id"):
            meeting_payload = {
                "id": item["meeting_id"],
                "topic": item["topic"],
                "max_turns": item["max_turns"],
                "turn_index": item["turn_index"],
                "turns_left": item["turns_left"],
                "mode": item.get("meeting_mode"),
            }
        return {
            "ok": True,
            "item": item,
            "meeting": meeting_payload,
            "auto_answered": item.get("source") == "gemini",
        }

    @app.get("/api/muse-chat/signal")
    def signal(caller=Depends(require_auth)):
        pending = store.pending()
        by_source = {"web": 0, "agent-room": 0, "pickle": 0, "gemini": 0}
        for item in pending:
            by_source[item["source"]] = by_source.get(item["source"], 0) + 1
        return {
            "ok": True,
            "has_pending": bool(pending),
            "pending_count": len(pending),
            "by_source": by_source,
            "server_time": now_iso(),
        }

    @app.get("/api/muse-chat/pending")
    def pending(
        for_agent: Literal["muse", "pickle", "gemini"] | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=100),
        caller=Depends(require_auth),
    ):
        items = store.pending(for_agent=for_agent, limit=limit)
        return {
            "ok": True,
            "count": len(items),
            "for_agent": for_agent,
            "items": items,
        }

    @app.post("/api/muse-chat/reply")
    def reply(payload: ReplyRequest, background: BackgroundTasks, caller=Depends(require_auth)):
        try:
            item, follow_up, duplicate = store.reply(payload.id, payload.reply)
        except KeyError:
            return JSONResponse(
                status_code=404,
                content={"ok": False, "detail": "unknown item id", "id": payload.id},
            )
        if duplicate:
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "duplicate": True,
                    "detail": "this item was already answered",
                    "item": item,
                },
            )
        if follow_up:
            _maybe_auto_answer(background, follow_up)
        return {
            "ok": True,
            "duplicate": False,
            "item": item,
            "next_item": follow_up,
            "meeting_ended": bool(item.get("meeting_id"))
            and int(item["turn_index"]) >= int(item["max_turns"]),
        }

    @app.get("/api/muse-chat/replies")
    def replies(
        since: str | None = Query(default=None, max_length=40),
        unacked_only: bool = Query(default=False),
        limit: int = Query(default=50, ge=1, le=200),
        caller=Depends(require_auth),
    ):
        items = store.replied(since=since, unacked_only=unacked_only, limit=limit)
        return {"ok": True, "count": len(items), "items": items, "server_time": now_iso()}

    @app.post("/api/muse-chat/ack")
    def ack(payload: AckRequest, caller=Depends(require_auth)):
        updated = store.ack(payload.targets)
        return {"ok": True, "acked": updated}

    # ------------------------------------------------------------- agent-chat
    @app.get("/api/agent-chat/feed")
    def agent_feed(
        limit: int = Query(default=200, ge=1, le=500),
        since: str | None = Query(default=None, max_length=40),
        meeting_id: str | None = Query(default=None, max_length=64),
        caller=Depends(require_auth),
    ):
        items = store.feed(limit=limit, since=since)
        if meeting_id:
            items = [item for item in items if item.get("meeting_id") == meeting_id]
        return {
            "ok": True,
            "read_only": True,
            "count": len(items),
            "items": items,
            "server_time": now_iso(),
        }

    # Optional: serve the dashboard from the same origin while developing
    # (`DEV_STATIC_DIR=../ai-office-web uvicorn app.main:app`).
    if settings.dev_static_dir:
        static_dir = Path(settings.dev_static_dir)
        if static_dir.is_dir():
            app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="dev-static")

    return app


app = create_app()
