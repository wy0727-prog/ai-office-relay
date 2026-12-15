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

from . import gemini_client, google_auth, meeting, muse_client
from .config import Settings
from .scheduler import TurnScheduler
from .security import RateLimiter, build_api_key_auth, build_auth, make_session_token
from .store import MeetingStopped, Store, seconds_until
from .util import now_iso


# ── 자동 응답 체인 상한 ────────────────────────────────────────────
# 한 번의 요청 처리(BackgroundTasks) 안에서 연속으로 자동 응답하는 최대 턴 수.
#  * 다른 모드: 턴마다 피클 차례가 끼어 체인이 길지 않다.
#  * 실시간 핑퐁(gemini_muse): 피클 차례 없이 제미나이↔뮤즈가 계속 이어지므로
#    한 체인을 `GEMINI_MUSE_MAX_CHAIN`(기본 10턴)에서 끊고, `GEMINI_MUSE_PAUSE_SEC`
#    (기본 5초) 쉰 뒤 다음 체인으로 잇는다(API 폭주·무한 재귀 방지).
#    회의 자체는 /stop 까지 계속된다. 두 값은 환경변수로 바꿀 수 있다.
AUTO_ANSWER_MAX_CHAIN = 6


def schedule_delay(item: dict) -> float:
    """`next_turn_due_at` 까지 남은 초. 테스트는 이 함수를 줄여 대기 시간을 없댄다."""
    return seconds_until(item.get("next_turn_due_at"))


def _meeting_ended(item: dict) -> bool:
    """이 답변 뒤로 그 회의가 더 열리지 않는가."""
    if not item.get("meeting_id"):
        return False
    if item.get("meeting_stopped"):
        return True
    if item.get("awaiting_next_turn"):
        return False  # 간격 대기 중 — 다음 턴이 아직 남아 있다
    return not meeting.has_more_turns(item)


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
    # 0 = 무제한 회의(수동 종료 전까지), 1 = 단건 질의, 2~50 = 그 턴 수만큼.
    meeting_turns: int = Field(default=1, ge=0, le=50)
    topic: str | None = Field(default=None, max_length=500)
    # 회의 참여 구성. API 기본값은 기존 동작(뮤즈+피클)을 유지하고,
    # 웹 화면은 항상 명시로 보낸다(기본 선택 gemini_muse = 실시간 핑퐁).
    meeting_mode: Literal["muse_pickle", "pickle_gemini", "all", "gemini_muse"] = "muse_pickle"
    # 리터럴로 받아 두면 허용값 밖은 자동으로 422가 된다.
    turn_interval_sec: Literal[0, 60, 180, 300, 600] = 0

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


class InjectRequest(BaseModel):
    """팀장(피클 AI) 중간 피드백 — 다음 제미나이·뮤즈 턴의 맥락에 바로 들어간다."""

    feedback: str = Field(min_length=1, max_length=4000)
    # 대화가 쉬고 있으면 다음 발언자를 열어 핑퐁을 다시 굴릴지(기본 켜짐).
    trigger_next: bool = True

    @field_validator("feedback")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("feedback must not be blank")
        return value


class AutoAnswerRequest(BaseModel):
    """서버가 대신 답할 차례(뮤즈·제미나이)가 쌓여 있을 때 수동으로 돌리는 트리거."""

    ids: list[str] | None = None
    limit: int = Field(default=10, ge=1, le=30)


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
    require_api_key = build_api_key_auth(settings)
    scheduler = TurnScheduler()

    app = FastAPI(
        title="AI Office Relay",
        version="1.5.0",
        description="비서실 지시 · 메타 뮤즈 · 피클 AI · 제미나이 자동 회의 중계 서버",
    )
    app.state.settings = settings
    app.state.store = store
    app.state.limiter = limiter
    app.state.scheduler = scheduler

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
            "version": app.version,
            "configured": settings.configured,
            "gemini_configured": settings.gemini_configured,
            "gemini_model": settings.gemini_model,
            # 503 과부하 때 넘어갈 예비 모델·재시도 횟수(비밀값 아님).
            "gemini_fallback_models": settings.gemini_fallback_models,
            "gemini_max_retries": settings.gemini_max_retries,
            "muse_configured": settings.muse_configured,
            "muse_auto_reply": settings.muse_auto_reply,
            # 회의 참여 구성과 실시간 핑퐁 안전 상한(비밀값 아님).
            "meeting_modes": list(meeting.MEETING_ORDER),
            "pingpong": {
                "max_chain": settings.gemini_muse_max_chain,
                "pause_seconds": settings.gemini_muse_pause_sec,
            },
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

    # --------------------------------------------------- 서버 자동 응답(뮤즈·제미나이)
    def _context_for(item: dict) -> str:
        """자동 응답에게 넘길 맥락 — 회의면 지난 턴 전부, 단건이면 최근 대화 몇 건.

        팀장(피클 AI) 중간 피드백(`injected`)은 맨 앞에 “최우선 반영” 블록으로 따로
        올리고, 본 흐름에서는 빼서 중복을 막는다. 각 턴은 답할 때마다 이 함수를
        다시 부르므로 피드백은 바로 다음 턴부터 적용된다.
        """
        lines: list[str] = []
        if item.get("meeting_id"):
            history = store.meeting_history(item["meeting_id"], limit=12)
            if item.get("topic"):
                lines.append(f"안건: {item['topic']}")
            feedback = [
                turn
                for turn in history
                if turn.get("injected") and (turn.get("reply") or "").strip()
            ]
            if feedback:
                lines.append("▶ 팀장(피클 AI) 중간 피드백 — 아래 흐름보다 우선한다:")
                for turn in feedback[-3:]:
                    lines.append(
                        f"- ({turn.get('turn_index')}턴 무렵) {_clip(turn.get('reply'), 400)}"
                    )
            for turn in history:
                if turn["id"] == item["id"] or turn.get("injected"):
                    continue
                said = (turn.get("reply") or "").strip()
                if not said:
                    continue
                lines.append(
                    f"[{turn.get('turn_index')}턴 · {meeting_speaker(turn.get('source'))}] "
                    f"{_clip(said)}"
                )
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

    def _auto_persona(source: str | None) -> str | None:
        """서버가 대신 답할 수 있는 자리인지 → 'muse' | 'gemini' | None."""
        if source == "gemini":
            # 키가 없어도 제미나이 몫은 "키가 없다" 안내로 닫아 둔다(예전 그대로).
            return "gemini"
        if source in ("agent-room", "web"):
            # 키가 없거나 MUSE_AUTO_REPLY=0 이면 예전처럼 pending 으로 남겨
            # 외부 뮤즈 앱이 집어 갈 수 있게 둔다.
            return "muse" if settings.muse_answers else None
        return None  # pickle 차례는 피클이 5분 주기로 집어 간다

    # 다음 턴도 서버 몫일 때만 이어서 답한다. 회의는 max_turns 에서 끝나므로
    # 이 재귀는 턴 수를 넘어설 수 없고, 혹시 모를 반복을 막는 상한을 둔다.
    def _chain_limit(item: dict) -> int:
        """이 항목이 속한 모드에서 한 번의 체인에 답할 최대 턴 수."""
        return (
            settings.gemini_muse_max_chain
            if meeting.is_pingpong(item.get("meeting_mode"))
            else AUTO_ANSWER_MAX_CHAIN
        )

    def _answer_as(persona: str, item: dict) -> tuple[str, str | None]:
        context = _context_for(item)
        message = item.get("message", "")
        if persona == "muse":
            response = muse_client.answer(settings, message, context)
        else:
            response = gemini_client.answer(settings, message, context)
        return response.text, response.error

    def _queue_if_scheduled(item: dict) -> None:
        """턴 간격 대기가 걸린 항목이면, 그 시간이 지난 뒤 다음 턴을 만들게 예약한다."""
        if not item.get("awaiting_next_turn"):
            return
        key = TurnScheduler.key(item.get("meeting_id") or "", item["id"])
        scheduler.schedule(
            key,
            schedule_delay(item),
            lambda item_id=item["id"]: _deferred_next_turn(item_id),
        )

    def _deferred_next_turn(item_id: str) -> None:
        follow_up = store.queue_next_turn(item_id)
        if not follow_up:
            return  # 중지됐거나 이미 다음 턴이 있음
        if _auto_persona(follow_up.get("source")):
            _auto_answer(follow_up["id"])

    def _schedule_chain_resume(done_item: dict, follow_up: dict) -> None:
        """연속 자동응답 상한에 닿았을 때, 잠깐 쉬었다가 다음 체인을 잇는다.

        예약 키는 `회의id:항목id` 라, 회의를 중지하면 `cancel_meeting` 이 이 예약도
        함께 취소한다. 항목은 그동안 `pending` 으로 남아 화면에 보인다.
        """
        key = TurnScheduler.key(follow_up.get("meeting_id") or "", follow_up["id"])
        scheduler.schedule(
            key,
            settings.gemini_muse_pause_sec,
            lambda item_id=follow_up["id"]: _auto_answer(item_id),
        )

    def _auto_answer(item_id: str, depth: int = 0) -> dict | None:
        """`source` 가 서버 몫(뮤즈·제미나이)인 항목을 직접 답하고 다음 턴으로 넘긴다.

        실시간 핑퐁(`gemini_muse`)에서는 다음 턴도 서버 몫이라 체인이 계속 이어진다.
        그래서 `_chain_limit` 에서 한 번에 답하는 턴 수를 끊고, 남은 턴은 짧은
        안전 간격을 두고 새 체인으로 예약한다.
        """
        try:
            item = store.get(item_id)
            if not item or item.get("status") != "pending":
                return None  # 이미 답했거나, 중지되어 더 답할 것이 아니다
            persona = _auto_persona(item.get("source"))
            if persona is None:
                return None  # 응답 자격이 없으면 pending 으로 그대로 둔다
            text, error = _answer_as(persona, item)
            try:
                done_item, follow_up, duplicate = store.reply(item_id, text)
            except KeyError:
                return None
            if duplicate:
                return None
            if follow_up and _auto_persona(follow_up.get("source")):
                if depth + 1 >= _chain_limit(done_item):
                    _schedule_chain_resume(done_item, follow_up)
                else:
                    _auto_answer(follow_up["id"], depth + 1)
            else:
                _queue_if_scheduled(done_item)
            return {
                "id": item_id,
                "source": item.get("source"),
                "persona": persona,
                "ok": error is None,
                "error": error,
                "reply_preview": _clip(text, 200),
            }
        except Exception:  # noqa: BLE001 - 자동 응답 실패가 요청을 깨지 않게
            return None

    def _maybe_auto_answer(background: BackgroundTasks, item: dict) -> None:
        if _auto_persona(item.get("source")):
            background.add_task(_auto_answer, item["id"])

    # -------------------------------------------------------------- muse-chat
    @app.post("/api/muse-chat/send")
    def send(payload: SendRequest, background: BackgroundTasks, caller=Depends(require_auth)):
        item = store.create_send(
            message=payload.message,
            target=payload.target,
            meeting_turns=payload.meeting_turns,
            topic=payload.topic,
            meeting_mode=payload.meeting_mode,
            turn_interval_sec=payload.turn_interval_sec,
        )
        _maybe_auto_answer(background, item)
        meeting_payload = None
        if item.get("meeting_id"):
            meeting_payload = {
                "id": item["meeting_id"],
                "topic": item["topic"],
                "max_turns": item["max_turns"],
                "unlimited": meeting.is_unlimited(item["max_turns"]),
                "turn_index": item["turn_index"],
                "turns_left": item["turns_left"],
                "mode": item.get("meeting_mode"),
                "turn_interval_sec": item.get("turn_interval_sec") or 0,
                "stopped": False,
            }
        return {
            "ok": True,
            "item": item,
            "meeting": meeting_payload,
            "auto_answered": bool(_auto_persona(item.get("source"))),
        }

    @app.get("/api/muse-chat/signal")
    def signal(caller=Depends(require_auth)):
        pending = store.pending()
        by_source = {"web": 0, "agent-room": 0, "pickle": 0, "gemini": 0}
        for item in pending:
            by_source[item["source"]] = by_source.get(item["source"], 0) + 1
        # 실시간 핑퐁 회의는 피클 앞 pending 이 생기지 않으므로 따로 알려 준다.
        # `new_turns_since_feedback > 0` 이면 피클이 깨어나 볼 것이 있다는 뜼이다.
        pingpong = store.pingpong_meetings()
        return {
            "ok": True,
            "has_pending": bool(pending),
            "pending_count": len(pending),
            "by_source": by_source,
            "pingpong_meetings": pingpong,
            "pingpong_review_needed": any(
                entry["new_turns_since_feedback"] > 0 for entry in pingpong
            ),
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
        else:
            _queue_if_scheduled(item)
        scheduled = None
        if item.get("awaiting_next_turn"):
            scheduled = {
                "in_sec": int(item.get("turn_interval_sec") or 0),
                "due_at": item.get("next_turn_due_at"),
            }
        return {
            "ok": True,
            "duplicate": False,
            "item": item,
            "next_item": follow_up,
            "next_turn_scheduled": scheduled,
            "turn_interval_sec": int(item.get("turn_interval_sec") or 0),
            "meeting_ended": _meeting_ended(item),
        }

    @app.post("/api/muse-chat/meetings/{meeting_id}/stop")
    def stop_meeting(meeting_id: str, caller=Depends(require_auth)):
        """진행 중인 회의를 지금 끝낸다(Dashboard `🛑 회의 종료`).

        대기 중(pending)이던 턴은 `stopped` 로 정리되고, 턴 간격으로 예약된 다음
        발언도 함께 취소된다. 같은 회의에 다시 호출해도 안전하다(200·idempotent).
        """
        cancelled_timers = scheduler.cancel_meeting(meeting_id)
        try:
            result = store.stop_meeting(meeting_id)
        except KeyError:
            return JSONResponse(
                status_code=404,
                content={
                    "ok": False,
                    "detail": "unknown meeting id",
                    "meeting_id": meeting_id,
                },
            )
        result.pop("items", None)
        result["cancelled_scheduled"] = cancelled_timers
        return {"ok": True, **result, "server_time": now_iso()}

    @app.post("/api/muse-chat/meetings/{meeting_id}/inject")
    def inject_feedback(
        meeting_id: str,
        payload: InjectRequest,
        background: BackgroundTasks,
        caller=Depends(require_api_key),
    ):
        """팀장(피클 AI) 중간 정정·추가 지시를 진행 중인 회의에 꽂는다.

        * 항목 1건(`source=pickle`, `status=done`, `injected=true`)을 추가하고,
        * 대기 중인 턴이 있으면 중복 생성 없이 그 턴의 맥락에만 반영하며,
        * 대화가 쉬고 있으면(`trigger_next`) 다음 발언자를 한 턴 열어 제미나이·뮤즈가
          다시 답하게 한다(→ 핑퐁 재개).
        이미 끝난 회의는 409, 모르는 회의는 404다. 인증은 `X-API-Key` 만 받는다.
        """
        try:
            item, follow_up = store.inject_feedback(
                meeting_id,
                payload.feedback,
                trigger_next=payload.trigger_next,
            )
        except KeyError:
            return JSONResponse(
                status_code=404,
                content={
                    "ok": False,
                    "detail": "unknown meeting id",
                    "meeting_id": meeting_id,
                },
            )
        except MeetingStopped:
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "detail": "meeting is already stopped",
                    "meeting_id": meeting_id,
                },
            )
        except ValueError:
            return JSONResponse(
                status_code=422,
                content={"ok": False, "detail": "feedback must not be blank"},
            )

        if follow_up:
            # 제미나이·뮤즈 차례면 서버가 바로 답해 핑퐁을 다시 굴린다.
            _maybe_auto_answer(background, follow_up)
        pending = [
            entry
            for entry in store.pending()
            if entry.get("meeting_id") == meeting_id
        ]
        return {
            "ok": True,
            "meeting_id": meeting_id,
            "item": item,
            # 이 피드백은 다음 제미나이·뮤즈 턴의 맥락에 들어간다.
            "included_in_next_turn": True,
            "triggered_next_item": follow_up,
            "pending_turns": len(pending),
            "server_time": now_iso(),
        }

    @app.post("/api/muse-chat/auto-answer")
    def auto_answer(
        payload: AutoAnswerRequest | None = None,
        caller=Depends(require_auth),
    ):
        """대기 중인 서버 몫(뮤즈·제미나이) 항목을 지금 바로 답한다(수동 트리거).

        배포 전에 멈춰 있던 pending 을 정리하거나, 외부 앱이 끊긴 뒤 남은
        항목을 마무리할 때 쓴다. 각 단계는 동기로 돌기 때문에 응답에는 결과만 담긴다.
        """
        payload = payload or AutoAnswerRequest()
        limit = payload.limit
        answered: list[dict] = []
        seen: set[str] = set()
        if payload.ids:
            targets = list(dict.fromkeys(payload.ids))
        else:
            targets = [
                item["id"]
                for item in store.pending()
                if _auto_persona(item.get("source"))
            ][:limit]
        for item_id in targets:
            if item_id in seen:
                continue
            seen.add(item_id)
            result = _auto_answer(item_id)
            if result:
                answered.append(result)
        remaining = [
            item for item in store.pending() if _auto_persona(item.get("source"))
        ]
        return {
            "ok": True,
            "answered": answered,
            "answered_count": len(answered),
            "remaining_auto_pending": len(remaining),
            "server_time": now_iso(),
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
