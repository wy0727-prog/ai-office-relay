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


def _csv(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _int(value: str | None, default: int) -> int:
    try:
        return int(str(value).strip())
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
    # 뮤즈 자리를 서버가 대신 답할지. 외부 뮤즈 앱을 다시 붙일 때는
    # MUSE_AUTO_REPLY=0 으로 두면 예전처럼 pending 으로 남는다.
    muse_auto_reply: bool = True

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
            muse_auto_reply=_flag(os.environ.get("MUSE_AUTO_REPLY"), True),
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
