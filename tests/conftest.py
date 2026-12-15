"""Shared pytest fixtures.

The suite never touches the real shared key: it sets a throw-away key in the
environment before importing the application and builds an isolated app per
test with its own state file.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

TEST_KEY = "test-shared-key-8f3c1d9a"
TEST_CLIENT_ID = "test-client-id.apps.googleusercontent.com"
ALLOWED_EMAILS = {"wonyong1376@gmail.com", "wy0727@reviewplace.co.kr"}

os.environ.setdefault("RELAY_SHARED_KEY", TEST_KEY)
os.environ.setdefault("GOOGLE_CLIENT_ID", TEST_CLIENT_ID)
os.environ.setdefault("ALLOWED_EMAILS", ",".join(sorted(ALLOWED_EMAILS)))
os.environ.setdefault("STATE_PATH", "/tmp/ai_office_state_test_module.json")
# 테스트가 실제 Gemini API 를 부르지 않게 키를 비워 둔다(각 테스트가 mock 을 심는다).
os.environ.setdefault("GEMINI_API_KEY", "")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import gemini_client  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

GEMINI_TEST_KEY = "gemini-test-key"


class RealGeminiCallBlocked(BaseException):
    """테스트 도중 실제 Gemini API 로 나가는 호출을 막는다."""


@pytest.fixture(autouse=True)
def _block_real_gemini(monkeypatch):
    def _blocked(*args, **kwargs):
        raise RealGeminiCallBlocked("테스트가 실제 Gemini API 를 부를 뻔했습니다")

    monkeypatch.setattr(gemini_client, "generate_text", _blocked)


@pytest.fixture(autouse=True)
def retry_sleeps(monkeypatch):
    """재시도 대기는 실제로 기다리지 않고 기록만 한다(테스트를 빠르게)."""
    waits: list[float] = []

    def _fast(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(gemini_client, "_sleep", _fast)
    return waits


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        shared_key=TEST_KEY,
        google_client_ids=[TEST_CLIENT_ID],
        allowed_emails=set(ALLOWED_EMAILS),
        allowed_origins=["https://wy0727-prog.github.io"],
        state_path=str(tmp_path / "state.json"),
        rate_limit_per_minute=1000,
        max_items=100,
    )


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def headers():
    return {"X-API-Key": TEST_KEY}


@pytest.fixture
def google_claims():
    return {
        "iss": "https://accounts.google.com",
        "aud": TEST_CLIENT_ID,
        "email": "Wonyong1376@gmail.com",
        "email_verified": True,
        "sub": "109876543210",
        "name": "신원용",
    }


@pytest.fixture
def make_client(tmp_path):
    """Build an extra client with settings overridden (rate limit, config, ...)."""

    def _make(**overrides):
        config = {
            "shared_key": TEST_KEY,
            "google_client_ids": [TEST_CLIENT_ID],
            "allowed_emails": set(ALLOWED_EMAILS),
            "allowed_origins": ["https://wy0727-prog.github.io"],
            "state_path": str(tmp_path / "extra_state.json"),
            "rate_limit_per_minute": 1000,
            "max_items": 100,
        }
        config.update(overrides)
        return TestClient(create_app(Settings(**config)))

    return _make
