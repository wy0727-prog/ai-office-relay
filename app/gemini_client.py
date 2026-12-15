"""제미나이(Gemini) 응답 생성 — 서버가 직접 Google REST API를 부릅니다.

* 의존성 0: 표준 라이브러리 `urllib.request` 만 씁니다(`requirements.txt` 그대로).
* 키는 환경변수 `GEMINI_API_KEY` 하나로만 들어오고, 요청 URL·로그·응답에 남기지 않습니다.
* 어떤 실패(키 없음·타임아웃·HTTP 오류·차단·빈 응답)도 예외를 밖으로 던지지 않고
  한국어 안내 문구로 바꿉니다. 그래야 회의가 멈추지 않고 서버도 죽지 않습니다.
* **일시 과부하 대응**: 503·502·504·429·네트워크 실패는 1초·2초 쉬고 다시 부르고,
  그래도 안 되면 예비 무료 모델로 자동 전환합니다(`generate_text_resilient`).
  키·요청 오류(401·403·400)는 다시 불러도 결과가 같으므로 즉시 안내합니다.

`answer()` 하나만 쓰면 됩니다::

    text, error = gemini_client.answer(settings, instruction="…", context="…")

뮤즈(`muse_client.py`)도 같은 `answer_text()` 를 페르소나만 바꿔 씁니다.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .config import (
    DEFAULT_GEMINI_FALLBACK_MODELS,
    DEFAULT_GEMINI_MAX_RETRIES,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_RETRY_BUDGET_SECONDS,
    DEFAULT_GEMINI_RETRY_DELAYS,
    Settings,
)

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# ── 일시 오류 판정 ─────────────────────────────────────────────────────
# 503·502·504 = 구글 쪽 일시 과부하/장애, 429 = 무료 한도 순간 초과,
# 500 = 내부 오류. 이 상태들은 몇 초 뒤 다시 부르면 대개 풀린다.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
# 404 = 이 키로는 그 모델을 못 쓴다(단종·신규 사용자 차단). 재시도는 무의미하고
# 다음 예비 모델로만 넘어간다.
MISSING_MODEL_STATUSES = frozenset({404})

# 재시도 정책 기본값. 기본 모델은 첫 호출 + 2회 재시도(1초·2초 대기),
# 예비 모델은 첫 호출 + 1회 재시도. 전체 시도는 `budget` 초 안에서 끝낸다.
FALLBACK_RETRIES = 1
MIN_ATTEMPT_TIMEOUT = 6.0
# 남은 시간이 0에 가까워도 예비 모델 한 번은 시도할 수 있게 이만큼은 남긴다.
_RESERVE_PER_LATER_MODEL = MIN_ATTEMPT_TIMEOUT

_STATUS_PATTERN = re.compile(r"^HTTP (\d{3})")
_NETWORK_REASONS = ("연결 실패", "응답 시간 초과")


def _sleep(seconds: float) -> None:
    """재시도 대기. 테스트가 갈아 끼워 실제로 기다리지 않게 한다."""
    time.sleep(seconds)


def _status_from(message: str) -> int | None:
    match = _STATUS_PATTERN.match(message or "")
    return int(match.group(1)) if match else None


# 비서실 톤: 짧고 실무적, 한국어. 자동 회의에서는 안건을 새로 만들지 않고
# 직전 발언을 보완하는 데 집중한다(뮤즈·피클에게 주는 지침과 같은 결).

# '뮤즈'는 캠페인 참여 인플루언서가 아니라 이 방의 크리에이티브 담당 AI 동료라는
# 설명. 제미나이가 뮤즈를 인플루언서로 오해하던 문제(2026-12-15)를 막는다.
MUSE_IS_COLLEAGUE = (
    "같은 방의 AI 동료 메타 뮤즈를 부르는 말이다. '뮤즈가 왜 답이 없냐', "
    "'뮤즈도 대답해' 같은 말은 인플루언서 섭외 이야기가 아니라 이 방의 동료를 부르는 "
    "말이니, 캠페인 참여자·섭외 대상으로 해석하지 않는다. "
)

DEFAULT_SYSTEM = (
    "너는 '제미나이', 신원용 님의 AI 비서실에서 함께 일하는 비서다. "
    "업무는 리뷰플레이스(체험단·인플루언서 마케팅 대행) 영업과 캠페인 운영이다. "
    "이 방의 동료는 셋이다. 너(제미나이)는 실무·숫자·실행 일정·데이터 검증 담당, "
    "'피클 AI'는 신원용 님의 개인 비서, '메타 뮤즈'(줄여서 뮤즈)는 기획·카피라이팅·"
    "고객 심리를 맡는 크리에이티브 담당 AI다. "
    "중요: 이 방에서 '뮤즈'는 리뷰플레이스 캠페인에 참여하는 인플루언서가 아니라 "
    + MUSE_IS_COLLEAGUE
    + "항상 한국어로, 결론과 숫자를 먼저 말하고 3~6문장으로 짧고 실용적으로 답한다. "
    "숫자·금액·기업명·일정은 대화 맥락에 있는 값만 쓰고, 없는 값은 지어내지 말고 "
    "'확인 필요'라고 적는다. 브랜드의 업종·제품을 모르면 추측해 단정하지 말고 "
    "일반 원칙으로 답한다. "
    "모르는 것은 모른다고 말하고, 확인이 필요한 값은 지어내지 않는다. "
    "자동 회의 중에는 새 안건을 만들지 말고 직전 발언을 보완해 한 걸음 더 구체화한다. "
    "군더더기 인사·자기소개·면책 문구는 넣지 않는다. "
    "대화창에 그대로 보이므로 마크다운(**굵게**, ##, 표) 없이 평문으로 쓴다."
)

FALLBACK_NO_KEY = (
    "❗ 제미나이 API 키가 서버에 없어 스스로 답하지 못했어요. "
    "Render 환경변수에 GEMINI_API_KEY 를 넣고 다시 배포하면 바로 답합니다."
)


class GeminiError(RuntimeError):
    """제미나이 호출 실패(사용자에게 보여 줄 한국어 사유를 담는다).

    `status` 로 '다시 해 볼 만한 실패'인지 가른다. HTTP 응답을 받은 경우에는
    상태 코드를, 네트워크 실패(연결 실패·시간 초과)는 코드 없이 재시도 대상으로 본다.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        model: str | None = None,
        attempts: int = 0,
    ) -> None:
        super().__init__(message)
        self.status = status if status is not None else _status_from(message)
        self.model = model
        self.attempts = attempts

    @property
    def retryable(self) -> bool:
        if self.status is not None:
            return self.status in RETRYABLE_STATUSES
        return any(reason in str(self) for reason in _NETWORK_REASONS)

    @property
    def model_missing(self) -> bool:
        """이 키로 그 모델을 쓸 수 없음(404) — 다음 예비 모델로 넘어간다."""
        return self.status in MISSING_MODEL_STATUSES


@dataclass
class GenerationResult:
    """재시도·폴백을 거쳐 받아낸 답."""

    text: str
    model: str
    attempts: int = 1
    fallback_used: bool = False
    tried: list[str] = field(default_factory=list)


@dataclass
class GeminiResponse:
    text: str
    error: str | None = None
    model: str | None = None
    attempts: int = 0

    @property
    def ok(self) -> bool:
        return self.error is None


def compose_prompt(instruction: str, context: str = "") -> str:
    """모델에 보낼 user 프롬프트. 맥락이 있으면 앞에 붙인다."""
    body = (instruction or "").strip()
    context = (context or "").strip()
    if not context:
        return body
    return (
        "아래는 지금까지의 대화 맥락이다. 이어서 답해라.\n\n"
        f"[맥락]\n{context}\n\n"
        f"[지시]\n{body}"
    )


def generate_text(
    prompt: str,
    *,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    system: str = DEFAULT_SYSTEM,
    timeout: int | float = 20,
    temperature: float = 0.4,
    max_output_tokens: int = 900,
) -> str:
    """Gemini REST `generateContent` **1회** 호출 → 답변 텍스트.

    실패하면 `GeminiError` 를 던진다(키 값이 오류 메시지에 섞이지 않게 한다).
    재시도·폴백이 필요하면 `generate_text_resilient()` 를 쓴다.
    """
    if not api_key:
        raise GeminiError("GEMINI_API_KEY is not configured")
    body = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_output_tokens,
        },
    }
    url = ENDPOINT.format(model=model) + "?key=" + urllib.parse.quote(api_key)
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # 4xx/5xx — 본문에 사유가 온다
        detail = ""
        try:
            raw = exc.read().decode("utf-8", "replace")
            detail = str(json.loads(raw).get("error", {}).get("message", ""))[:200]
        except Exception:  # noqa: BLE001 - 본문이 JSON이 아니어도 계속
            detail = ""
        raise GeminiError(
            f"HTTP {exc.code}{': ' + detail if detail else ''}",
            status=exc.code,
            model=model,
        ) from None
    except urllib.error.URLError as exc:
        raise GeminiError(f"연결 실패({exc.reason})", model=model) from None
    except TimeoutError:
        raise GeminiError("응답 시간 초과", model=model) from None
    except ValueError:
        raise GeminiError("응답이 JSON이 아님", model=model) from None

    return _extract_text(payload, model=model)


def _extract_text(payload: dict, *, model: str | None = None) -> str:
    feedback = payload.get("promptFeedback") or {}
    if feedback.get("blockReason"):
        raise GeminiError(f"요청이 차단됨({feedback['blockReason']})", model=model)
    candidates = payload.get("candidates") or []
    if not candidates:
        raise GeminiError("후보 응답이 없음", model=model)
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))
    text = text.strip()
    if not text:
        finish = candidates[0].get("finishReason") or "빈 응답"
        raise GeminiError(f"빈 응답({finish})", model=model)
    return text


def _model_chain(model: str | None, fallback_models) -> list[str]:
    """기본 모델 → 예비 모델 순서. 빈 값·중복은 버린다."""
    chain: list[str] = []
    for name in [model or DEFAULT_GEMINI_MODEL, *(fallback_models or [])]:
        name = (name or "").strip()
        if name and name not in chain:
            chain.append(name)
    return chain


def _attempt_timeout(base: float, remaining: float, later_models: int) -> float:
    """이번 시도에 쓸 응답 대기 한도(초).

    뒤에 남은 예비 모델 몫을 떼어 두어, 느린 기본 모델이 시간을 다 써서
    폴백 기회를 잃는 일을 막는다.
    """
    base = float(base or 20)
    if remaining <= 0:
        return MIN_ATTEMPT_TIMEOUT
    reserve = _RESERVE_PER_LATER_MODEL * max(0, later_models)
    allowed = remaining - reserve
    return max(MIN_ATTEMPT_TIMEOUT, min(base, allowed))


def _all_failed(failures: list[tuple[str, str]], attempts: int) -> GeminiError:
    """모든 모델이 실패했을 때의 안내용 오류(어느 모델을 몇 번 불렀는지 남긴다)."""
    if not failures:
        return GeminiError("응답을 받지 못했습니다", attempts=attempts)
    counts: dict[str, int] = {}
    order: list[str] = []
    for model, _reason in failures:
        if model not in counts:
            counts[model] = 0
            order.append(model)
        counts[model] += 1
    first_model, first_reason = failures[0]
    detail = ", ".join(f"{name} {counts[name]}회" for name in order)
    message = (
        f"{first_reason} — 모델 {len(order)}개를 {attempts}회 시도했지만 모두 실패"
        f"({detail})"
    )
    return GeminiError(
        message,
        status=_status_from(first_reason),
        model=failures[-1][0] or first_model,
        attempts=attempts,
    )


def generate_text_resilient(
    prompt: str,
    *,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    fallback_models=DEFAULT_GEMINI_FALLBACK_MODELS,
    system: str = DEFAULT_SYSTEM,
    timeout: int | float = 20,
    temperature: float = 0.4,
    max_output_tokens: int | None = None,
    max_retries: int = DEFAULT_GEMINI_MAX_RETRIES,
    delays=DEFAULT_GEMINI_RETRY_DELAYS,
    budget_seconds: float = DEFAULT_GEMINI_RETRY_BUDGET_SECONDS,
) -> GenerationResult:
    """일시 오류면 재시도하고, 계속 막히면 예비 모델로 넘어가 답을 받아낸다.

    * 기본 모델: 첫 호출 + `max_retries` 회 재시도(`delays` 초씩 대기)
    * 예비 모델: 순서대로 첫 호출 + 1회 재시도
    * 401·403·400 등 다시 불러도 같은 실패는 그 자리에서 `GeminiError` 로 올린다.
    * 전체 시도는 `budget_seconds` 안에서 끝낸다(응답 없는 호출이 회의를 붙잡지 않게).
    """
    if not api_key:
        raise GeminiError("GEMINI_API_KEY is not configured")

    chain = _model_chain(model, fallback_models)
    waits = tuple(float(d) for d in (delays or DEFAULT_GEMINI_RETRY_DELAYS))
    deadline = time.monotonic() + max(1.0, float(budget_seconds))
    extra = {} if max_output_tokens is None else {"max_output_tokens": max_output_tokens}

    attempts = 0
    failures: list[tuple[str, str]] = []

    for index, candidate in enumerate(chain):
        retries = max(0, int(max_retries)) if index == 0 else FALLBACK_RETRIES
        attempt_no = 0
        while True:
            remaining = deadline - time.monotonic()
            if attempts and remaining <= 0:
                break
            attempts += 1
            try:
                text = generate_text(
                    prompt,
                    api_key=api_key,
                    model=candidate,
                    system=system,
                    timeout=_attempt_timeout(
                        timeout, remaining, len(chain) - index - 1
                    ),
                    temperature=temperature,
                    **extra,
                )
            except GeminiError as exc:
                failures.append((candidate, str(exc)))
                if exc.model_missing:
                    break  # 이 키로 못 쓰는 모델 — 다음 예비 모델로
                if not exc.retryable:
                    exc.attempts = attempts
                    raise  # 키·요청 오류 — 재시도·폴백 없이 바로 안내
                if attempt_no >= retries:
                    break  # 이 모델은 여기까지 — 다음 예비 모델로
                wait = waits[min(attempt_no, len(waits) - 1)]
                attempt_no += 1
                if time.monotonic() + wait >= deadline:
                    break  # 시간이 없으면 대기하지 않고 다음 모델로
                _sleep(wait)
                continue
            return GenerationResult(
                text=text,
                model=candidate,
                attempts=attempts,
                fallback_used=index > 0,
                tried=[name for name, _reason in failures] + [candidate],
            )

    raise _all_failed(failures, attempts)


def answer_text(
    settings: Settings,
    instruction: str,
    context: str = "",
    *,
    persona: str = "제미나이",
    system: str = DEFAULT_SYSTEM,
    temperature: float = 0.4,
    max_output_tokens: int | None = None,
    no_key_text: str = FALLBACK_NO_KEY,
) -> GeminiResponse:
    """재시도·폴백까지 적용한 답 한 건(제미나이·뮤즈가 같이 쓴다).

    실패해도 예외를 던지지 않고 페르소나에 맞는 한국어 안내 문구를 담아 돌려준다.
    """
    if not settings.gemini_api_key:
        return GeminiResponse(text=no_key_text, error="no_key")
    prompt = compose_prompt(instruction, context)
    try:
        result = generate_text_resilient(
            prompt,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model or DEFAULT_GEMINI_MODEL,
            fallback_models=settings.gemini_fallback_models,
            system=system,
            timeout=max(5, settings.gemini_timeout_seconds),
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            max_retries=settings.gemini_max_retries,
            delays=settings.gemini_retry_delays,
            budget_seconds=settings.gemini_retry_budget_seconds,
        )
    except GeminiError as exc:
        reason = str(exc)
        if reason == "GEMINI_API_KEY is not configured":
            return GeminiResponse(text=no_key_text, error="no_key")
        return GeminiResponse(
            text=(
                f"❗ {persona} 응답을 받지 못했어요 ({reason}). "
                "잠시 뒤 다시 보내 주시면 이어서 답할게요."
            ),
            error=reason,
        )
    return GeminiResponse(
        text=result.text,
        model=result.model,
        attempts=result.attempts,
    )


def answer(
    settings: Settings,
    instruction: str,
    context: str = "",
    *,
    system: str = DEFAULT_SYSTEM,
    temperature: float = 0.4,
) -> GeminiResponse:
    """항목 1건에 대한 제미나이 답. 실패해도 안내 문구를 담아 돌려준다."""
    return answer_text(
        settings,
        instruction,
        context,
        persona="제미나이",
        system=system,
        temperature=temperature,
        no_key_text=FALLBACK_NO_KEY,
    )
