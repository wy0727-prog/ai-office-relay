"""503·429 과부하 대응: 자동 재시도 → 예비 무료 모델 폴백.

검증 항목
* 503 한 번 → 1초 쉬고 두 번째 호출에서 성공한다.
* 기본 모델이 계속 503 → 1·2초 재시도 뒤 예비 모델로 넘어가 답을 받아낸다.
* 401/403/400 은 재시도·폴백 없이 그 자리에서 안내한다.
* 404(이 키로 못 쓰는 모델)는 재시도 없이 다음 예비 모델로만 건너뛴다.
* 모든 모델이 실패하면 어느 모델을 몇 번 불렀는지 담은 안내 문구를 돌려준다.
* 뮤즈도 같은 재시도·폴백 경로를 쓴다(페르소나만 다름).
"""

from __future__ import annotations

import pytest

from app import gemini_client, muse_client
from app.config import (
    DEFAULT_GEMINI_FALLBACK_MODELS,
    DEFAULT_GEMINI_MODEL,
    Settings,
)

PRIMARY = DEFAULT_GEMINI_MODEL
SPARE = DEFAULT_GEMINI_FALLBACK_MODELS[0]  # gemini-3.1-flash-lite


def _http_error(status: int, detail: str = "temporary") -> gemini_client.GeminiError:
    return gemini_client.GeminiError(f"HTTP {status}: {detail}", status=status)


def _script(monkeypatch, plan):
    """모델별 n번째 호출에 무엇을 할지 정해 두는 가짜 Gemini 호출.

    `plan(model, n)` 은 답 문자열 또는 예외를 돌려준다.
    """
    calls: list[dict] = []

    def _fake(prompt, *, api_key, model, system, timeout, **extra):
        calls.append(
            {
                "model": model,
                "prompt": prompt,
                "system": system,
                "timeout": timeout,
                "temperature": extra.get("temperature"),
            }
        )
        seen = len([call for call in calls if call["model"] == model])
        outcome = plan(model, seen)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(gemini_client, "generate_text", _fake)
    return calls


def _settings(**overrides) -> Settings:
    config = {"shared_key": "test-key", "gemini_api_key": "gemini-test-key"}
    config.update(overrides)
    return Settings(**config)


# ── 재시도 ────────────────────────────────────────────────────────────


def test_503_then_success_on_second_attempt(monkeypatch, retry_sleeps):
    calls = _script(
        monkeypatch,
        lambda model, n: _http_error(503, "high demand") if n == 1 else "두 번째에 성공",
    )

    result = gemini_client.generate_text_resilient("안건", api_key="k", model=PRIMARY)

    assert result.text == "두 번째에 성공"
    assert result.model == PRIMARY
    assert result.attempts == 2
    assert result.fallback_used is False
    assert [call["model"] for call in calls] == [PRIMARY, PRIMARY]
    assert retry_sleeps == [1.0]  # 1초 쉬고 다시 부른다


def test_repeated_503_waits_one_then_two_seconds(monkeypatch, retry_sleeps):
    _script(monkeypatch, lambda model, n: _http_error(503) if model == PRIMARY else "예비 답")

    gemini_client.generate_text_resilient("안건", api_key="k", model=PRIMARY)

    assert retry_sleeps == [1.0, 2.0]


def test_network_timeout_is_retried(monkeypatch, retry_sleeps):
    calls = _script(
        monkeypatch,
        lambda model, n: gemini_client.GeminiError("응답 시간 초과")
        if n == 1
        else "느렸지만 성공",
    )

    result = gemini_client.generate_text_resilient("안건", api_key="k", model=PRIMARY)

    assert result.text == "느렸지만 성공"
    assert len(calls) == 2
    assert retry_sleeps == [1.0]


# ── 예비 모델 폴백 ────────────────────────────────────────────────────


def test_primary_503_falls_back_to_first_spare_model(monkeypatch, retry_sleeps):
    calls = _script(
        monkeypatch,
        lambda model, n: _http_error(503, "high demand") if model == PRIMARY else "예비 모델 답",
    )

    result = gemini_client.generate_text_resilient("안건", api_key="k", model=PRIMARY)

    assert result.text == "예비 모델 답"
    assert result.model == SPARE
    assert result.fallback_used is True
    # 기본 모델 3회(첫 호출 + 2회 재시도) 뒤에 예비 모델로 넘어간다.
    assert [call["model"] for call in calls] == [PRIMARY, PRIMARY, PRIMARY, SPARE]
    assert retry_sleeps == [1.0, 2.0]


def test_second_spare_is_used_when_first_spare_also_fails(monkeypatch):
    second_spare = DEFAULT_GEMINI_FALLBACK_MODELS[1]

    def plan(model, n):
        if model == second_spare:
            return "세 번째 모델 답"
        return _http_error(503)

    calls = _script(monkeypatch, plan)

    result = gemini_client.generate_text_resilient("안건", api_key="k", model=PRIMARY)

    assert result.model == second_spare
    assert result.fallback_used is True
    assert [call["model"] for call in calls][-1] == second_spare


def test_unknown_model_404_skips_to_next_spare_without_retry(monkeypatch, retry_sleeps):
    calls = _script(
        monkeypatch,
        lambda model, n: _http_error(404, "no longer available") if model == PRIMARY else "예비 답",
    )

    result = gemini_client.generate_text_resilient("안건", api_key="k", model=PRIMARY)

    assert result.text == "예비 답"
    assert [call["model"] for call in calls] == [PRIMARY, SPARE]
    assert retry_sleeps == []  # 404 는 다시 불러도 같으니 바로 다음 모델로


def test_deprecated_model_in_fallback_list_is_skipped(monkeypatch):
    """설정에 단종 모델(gemini-2.5-flash-lite)이 있어도 회의는 살아남는다."""
    calls = _script(
        monkeypatch,
        lambda model, n: _http_error(404, "no longer available to new users")
        if model in (PRIMARY, "gemini-2.5-flash-lite")
        else "살아 있는 모델 답",
    )

    result = gemini_client.generate_text_resilient(
        "안건",
        api_key="k",
        model=PRIMARY,
        fallback_models=["gemini-2.5-flash-lite", SPARE],
    )

    assert result.model == SPARE
    assert [call["model"] for call in calls] == [PRIMARY, "gemini-2.5-flash-lite", SPARE]


# ── 재시도하면 안 되는 오류 ───────────────────────────────────────────


@pytest.mark.parametrize("status", [400, 401, 403])
def test_auth_or_bad_request_fails_immediately(monkeypatch, retry_sleeps, status):
    calls = _script(monkeypatch, lambda model, n: _http_error(status, "bad"))

    with pytest.raises(gemini_client.GeminiError) as caught:
        gemini_client.generate_text_resilient("안건", api_key="k", model=PRIMARY)

    assert caught.value.status == status
    assert caught.value.attempts == 1
    assert [call["model"] for call in calls] == [PRIMARY]  # 재시도·폴백 없음
    assert retry_sleeps == []


def test_error_classification_helpers():
    assert gemini_client.GeminiError("HTTP 503: busy").retryable is True
    assert gemini_client.GeminiError("HTTP 429: quota").retryable is True
    assert gemini_client.GeminiError("HTTP 401: key").retryable is False
    assert gemini_client.GeminiError("연결 실패([Errno -2])").retryable is True
    assert gemini_client.GeminiError("HTTP 404: gone").model_missing is True


# ── 모두 실패 ─────────────────────────────────────────────────────────


def test_all_models_failing_reports_each_model(monkeypatch):
    calls = _script(monkeypatch, lambda model, n: _http_error(503, "high demand"))

    with pytest.raises(gemini_client.GeminiError) as caught:
        gemini_client.generate_text_resilient("안건", api_key="k", model=PRIMARY)

    message = str(caught.value)
    assert "HTTP 503" in message
    assert PRIMARY in message and SPARE in message
    assert caught.value.attempts == len(calls) == 7  # 기본 3회 + 예비 각 2회(첫 호출+1회 재시도)


def test_answer_returns_guidance_when_every_model_fails(monkeypatch):
    _script(monkeypatch, lambda model, n: _http_error(503, "high demand"))

    response = gemini_client.answer(_settings(), "안건")

    assert response.ok is False
    assert "제미나이 응답을 받지 못했어요" in response.text
    assert "HTTP 503" in response.text
    assert "잠시 뒤 다시 보내" in response.text


def test_answer_uses_spare_model_quietly(monkeypatch):
    _script(
        monkeypatch,
        lambda model, n: _http_error(503) if model == PRIMARY else "예비 모델이 답한 내용",
    )

    response = gemini_client.answer(_settings(), "안건")

    assert response.ok is True
    assert response.text == "예비 모델이 답한 내용"
    assert response.model == SPARE
    assert response.attempts == 4


def test_retry_budget_stops_instead_of_hanging(monkeypatch, retry_sleeps):
    calls = _script(monkeypatch, lambda model, n: _http_error(503))

    with pytest.raises(gemini_client.GeminiError) as caught:
        gemini_client.generate_text_resilient(
            "안건", api_key="k", model=PRIMARY, budget_seconds=0.05
        )

    assert caught.value.attempts < 5
    assert len(calls) == caught.value.attempts
    assert retry_sleeps == []  # 남은 시간이 없으면 대기하지 않는다


def test_attempt_timeout_reserves_time_for_spare_model():
    assert gemini_client._attempt_timeout(20, 45, 0) == 20
    assert gemini_client._attempt_timeout(20, 10, 2) == gemini_client.MIN_ATTEMPT_TIMEOUT
    assert gemini_client._attempt_timeout(20, 0, 1) == gemini_client.MIN_ATTEMPT_TIMEOUT


# ── 뮤즈도 같은 경로 ──────────────────────────────────────────────────


def test_muse_uses_same_retry_and_fallback(monkeypatch, retry_sleeps):
    calls = _script(
        monkeypatch,
        lambda model, n: _http_error(503) if n == 1 else "뮤즈가 다듬은 카피",
    )

    response = muse_client.answer(_settings(), "제안 메일 첫 문장")

    assert response.ok is True
    assert response.text == "뮤즈가 다듬은 카피"
    assert response.attempts == 2  # 뮤즈도 503 한 번은 다시 부른다
    assert retry_sleeps == [1.0]
    assert calls[0]["system"].startswith("너는 '뮤즈'")
    assert calls[0]["model"] == PRIMARY


def test_muse_falls_back_and_reports_its_own_persona(monkeypatch):
    _script(
        monkeypatch,
        lambda model, n: _http_error(503) if model == PRIMARY else "예비 모델 뮤즈 답",
    )

    response = muse_client.answer(_settings(), "카피")

    assert response.ok is True
    assert response.model == SPARE

    _script(monkeypatch, lambda model, n: _http_error(401, "API key not valid"))
    failed = muse_client.answer(_settings(), "카피")
    assert failed.ok is False
    assert "뮤즈 응답을 받지 못했어요" in failed.text
    assert "HTTP 401" in failed.text


# ── 설정 ──────────────────────────────────────────────────────────────


def test_settings_model_chain_dedupes_and_skips_blank():
    settings = _settings(
        gemini_model=SPARE,
        gemini_fallback_models=[SPARE, "", "gemini-flash-lite-latest"],
    )
    assert settings.gemini_model_chain == [SPARE, "gemini-flash-lite-latest"]


def test_settings_read_retry_policy_from_env(monkeypatch):
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "gemini-2.5-flash-lite, gemini-3.1-flash-lite")
    monkeypatch.setenv("GEMINI_MAX_RETRIES", "3")
    monkeypatch.setenv("GEMINI_RETRY_DELAYS", "0.5,1.5")
    monkeypatch.setenv("GEMINI_RETRY_BUDGET_SECONDS", "30")

    settings = Settings.from_env()

    assert settings.gemini_fallback_models == [
        "gemini-2.5-flash-lite",
        "gemini-3.1-flash-lite",
    ]
    assert settings.gemini_max_retries == 3
    assert settings.gemini_retry_delays == [0.5, 1.5]
    assert settings.gemini_retry_budget_seconds == 30


def test_health_reports_retry_policy(make_client):
    with make_client(gemini_api_key="gemini-test-key") as client:
        health = client.get("/health").json()
        assert health["version"] == "1.5.0"
        assert health["gemini_model"] == PRIMARY
        assert health["gemini_fallback_models"] == list(DEFAULT_GEMINI_FALLBACK_MODELS)
        assert health["gemini_max_retries"] == 2
        assert "gemini-test-key" not in str(health)
