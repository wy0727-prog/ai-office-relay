"""Environment-driven settings.

Every secret and every deployment-specific value arrives from the environment.
No key, client id, e-mail address or relay URL is hard-coded here or anywhere
else in this repository.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field

DEFAULT_ALLOWED_ORIGINS = (
    "https://wy0727-prog.github.io,http://localhost:8000,http://127.0.0.1:8000"
)

# `gemini-2.5-flash` 계열은 신규 사용자에게 404(no longer available),
# `gemini-flash-latest`는 응답이 느려 타임아웃이 난다. 2026-12 실호출로 확인한
# 기본값은 `gemini-3.5-flash-lite`(즉시 200 OK)이다.
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"

# 기본 모델이 503(과부하)로 막힐 때 순서대로 넘어갈 예비 무료 모델.
# 2026-12-15 이 키로 직접 호출해 살아 있는 것만 확인했다:
#   gemini-3.5-flash-lite(기본) 200 · gemini-3.1-flash-lite 200 ·
#   gemini-flash-lite-latest 200. 반면 gemini-2.5-flash/-lite 는 404(신규 사용자
#   사용 불가), gemini-3.x-flash(비-lite) 계열은 20초 타임아웃이었다.
DEFAULT_GEMINI_FALLBACK_MODELS = ("gemini-3.1-flash-lite", "gemini-flash-lite-latest")

# 일시 오류 재시도 기본값: 기본 모델 첫 호출 + 2회 재시도(1초, 2초 대기),
# 전체 시도에 쓰는 시간 상한(초).
DEFAULT_GEMINI_MAX_RETRIES = 2
DEFAULT_GEMINI_RETRY_DELAYS = (1.0, 2.0)
DEFAULT_GEMINI_RETRY_BUDGET_SECONDS = 45


# 실시간 핑퐁(gemini_muse) 안전 상한 — 무제한·즉각에서도 API 폭주·무한 체인을 막는다.
# 한 번의 자동응답 체인에 답할 최대 턴 수와, 체인 사이 안전 간격(초).
DEFAULT_GEMINI_MUSE_MAX_CHAIN = 10
DEFAULT_GEMINI_MUSE_PAUSE_SEC = 5.0


def _csv(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _int(value: str | None, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _floats(value: str | None, default: tuple[float, ...]) -> list[float]:
    """`1,2` → [1.0, 2.0]. 비었거나 숫자가 아니면 기본값."""
    parts = _csv(value)
    if not parts:
        return list(default)
    try:
        return [float(part) for part in parts]
    except ValueError:
        return list(default)


def _float(value: str | None, default: float) -> float:
    """환경변수 하나를 실수로. 비었거나 숫자가 아니면 기본값."""
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _flag(value: str | None, default: bool) -> bool:
    """환경변수 불리언. 비어 있으면 기본값, '0/off/false/no' 만 끔."""
    if value is None or not str(value).strip():
        return default
    return str(value).strip().lower() not in ("0", "false", "no", "off")


@dataclass
class Settings:
    shared_key: str = ""
    google_client_ids: list[str] = field(default_factory=list)
    allowed_emails: set[str] = field(default_factory=set)
    allowed_origins: list[str] = field(default_factory=list)
    state_path: str = "/tmp/ai_office_state.json"
    session_hours: int = 24
    rate_limit_per_minute: int = 120
    max_items: int = 100
    gist_id: str = ""
    github_token: str = ""
    dev_static_dir: str = ""
    gemini_api_key: str = ""
    gemini_model: str = DEFAULT_GEMINI_MODEL
    gemini_timeout_seconds: int = 20
    # 503 과부하 때 순서대로 넘어갈 예비 모델과 재시도 정책.
    gemini_fallback_models: list[str] = field(
        default_factory=lambda: list(DEFAULT_GEMINI_FALLBACK_MODELS)
    )
    gemini_max_retries: int = DEFAULT_GEMINI_MAX_RETRIES
    gemini_retry_delays: list[float] = field(
        default_factory=lambda: list(DEFAULT_GEMINI_RETRY_DELAYS)
    )
    gemini_retry_budget_seconds: int = DEFAULT_GEMINI_RETRY_BUDGET_SECONDS
    # 뮤즈 자리를 서버가 대신 답할지. 외부 뮤즈 앱을 다시 붙일 때는
    # MUSE_AUTO_REPLY=0 으로 두면 예전처럼 pending 으로 남는다.
    muse_auto_reply: bool = True
    # 실시간 핑퐁(gemini_muse) 안전 상한 — 한 체인 최대 턴 수와 체인 사이 간격(초).
    gemini_muse_max_chain: int = DEFAULT_GEMINI_MUSE_MAX_CHAIN
    gemini_muse_pause_sec: float = DEFAULT_GEMINI_MUSE_PAUSE_SEC

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            shared_key=os.environ.get("RELAY_SHARED_KEY", "").strip(),
            google_client_ids=_csv(os.environ.get("GOOGLE_CLIENT_ID")),
            allowed_emails={e.lower() for e in _csv(os.environ.get("ALLOWED_EMAILS"))},
            allowed_origins=_csv(
                os.environ.get("ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS)
            ),
            state_path=os.environ.get("STATE_PATH", "/tmp/ai_office_state.json"),
            session_hours=_int(os.environ.get("SESSION_HOURS"), 24),
            rate_limit_per_minute=_int(os.environ.get("RATE_LIMIT_PER_MINUTE"), 120),
            max_items=_int(os.environ.get("MAX_ITEMS"), 100),
            gist_id=os.environ.get("SNAPSHOT_GIST_ID", "").strip(),
            github_token=os.environ.get("GITHUB_TOKEN", "").strip(),
            dev_static_dir=os.environ.get("DEV_STATIC_DIR", "").strip(),
            gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            gemini_model=(
                os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
            ),
            gemini_timeout_seconds=_int(os.environ.get("GEMINI_TIMEOUT_SECONDS"), 20),
            gemini_fallback_models=(
                _csv(os.environ.get("GEMINI_FALLBACK_MODELS"))
                or list(DEFAULT_GEMINI_FALLBACK_MODELS)
            ),
            gemini_max_retries=_int(
                os.environ.get("GEMINI_MAX_RETRIES"), DEFAULT_GEMINI_MAX_RETRIES
            ),
            gemini_retry_delays=_floats(
                os.environ.get("GEMINI_RETRY_DELAYS"), DEFAULT_GEMINI_RETRY_DELAYS
            ),
            gemini_retry_budget_seconds=_int(
                os.environ.get("GEMINI_RETRY_BUDGET_SECONDS"),
                DEFAULT_GEMINI_RETRY_BUDGET_SECONDS,
            ),
            muse_auto_reply=_flag(os.environ.get("MUSE_AUTO_REPLY"), True),
            gemini_muse_max_chain=max(
                1,
                _int(
                    os.environ.get("GEMINI_MUSE_MAX_CHAIN"),
                    DEFAULT_GEMINI_MUSE_MAX_CHAIN,
                ),
            ),
            gemini_muse_pause_sec=max(
                0.0,
                _float(
                    os.environ.get("GEMINI_MUSE_PAUSE_SEC"),
                    DEFAULT_GEMINI_MUSE_PAUSE_SEC,
                ),
            ),
        )

    @property
    def session_secret(self) -> bytes:
        """Signing key for 24-hour session tokens, derived from the shared key."""
        material = self.shared_key or "unconfigured"
        return hmac.new(
            material.encode(), b"ai-office-session-v1", hashlib.sha256
        ).digest()

    @property
    def configured(self) -> bool:
        return bool(self.shared_key)

    @property
    def gemini_model_chain(self) -> list[str]:
        """기본 모델 → 예비 모델 순서(중복·빈 값 제거)."""
        chain: list[str] = []
        for name in [self.gemini_model or DEFAULT_GEMINI_MODEL, *self.gemini_fallback_models]:
            name = (name or "").strip()
            if name and name not in chain:
                chain.append(name)
        return chain

    @property
    def gemini_configured(self) -> bool:
        """True when the server can answer as 제미나이 by itself."""
        return bool(self.gemini_api_key)

    @property
    def muse_configured(self) -> bool:
        """True when the server holds the key 뮤즈 응답에 쓴다(제미나이와 같은 키)."""
        return bool(self.gemini_api_key)

    @property
    def muse_answers(self) -> bool:
        """True when the server answers the 뮤즈 자리 itself."""
        return self.muse_configured and self.muse_auto_reply
