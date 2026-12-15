"""제미나이(Gemini) 응답 생성 — 서버가 직접 Google REST API를 부릅니다.

* 의존성 0: 표준 라이브러리 `urllib.request` 만 씁니다(`requirements.txt` 그대로).
* 키는 환경변수 `GEMINI_API_KEY` 하나로만 들어오고, 요청 URL·로그·응답에 남기지 않습니다.
* 어떤 실패(키 없음·타임아웃·HTTP 오류·차단·빈 응답)도 예외를 밖으로 던지지 않고
  한국어 안내 문구로 바꿉니다. 그래야 회의가 멈추지 않고 서버도 죽지 않습니다.

`answer()` 하나만 쓰면 됩니다::

    text, error = gemini_client.answer(settings, instruction="…", context="…")
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .config import DEFAULT_GEMINI_MODEL, Settings

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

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

# 위 문장 뒤에 붙는 '뮤즈는 AI 동료' 설명은 위 MUSE_IS_COLLEAGUE 로 옮겼다.

FALLBACK_NO_KEY = (
    "❗ 제미나이 API 키가 서버에 없어 스스로 답하지 못했어요. "
    "Render 환경변수에 GEMINI_API_KEY 를 넣고 다시 배포하면 바로 답합니다."
)


class GeminiError(RuntimeError):
    """제미나이 호출 실패(사용자에게 보여 줄 한국어 사유를 담는다)."""


@dataclass
class GeminiResponse:
    text: str
    error: str | None = None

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
    """Gemini REST `generateContent` 1회 호출 → 답변 텍스트.

    실패하면 `GeminiError` 를 던진다(키 값이 오류 메시지에 섞이지 않게 한다).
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
        raise GeminiError(f"HTTP {exc.code}{': ' + detail if detail else ''}") from None
    except urllib.error.URLError as exc:
        raise GeminiError(f"연결 실패({exc.reason})") from None
    except TimeoutError:
        raise GeminiError("응답 시간 초과") from None
    except ValueError:
        raise GeminiError("응답이 JSON이 아님") from None

    return _extract_text(payload)


def _extract_text(payload: dict) -> str:
    feedback = payload.get("promptFeedback") or {}
    if feedback.get("blockReason"):
        raise GeminiError(f"요청이 차단됨({feedback['blockReason']})")
    candidates = payload.get("candidates") or []
    if not candidates:
        raise GeminiError("후보 응답이 없음")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))
    text = text.strip()
    if not text:
        finish = candidates[0].get("finishReason") or "빈 응답"
        raise GeminiError(f"빈 응답({finish})")
    return text


def answer(
    settings: Settings,
    instruction: str,
    context: str = "",
    *,
    system: str = DEFAULT_SYSTEM,
    temperature: float = 0.4,
) -> GeminiResponse:
    """항목 1건에 대한 제미나이 답. 실패해도 안내 문구를 담아 돌려준다."""
    if not settings.gemini_api_key:
        return GeminiResponse(text=FALLBACK_NO_KEY, error="no_key")
    prompt = compose_prompt(instruction, context)
    try:
        text = generate_text(
            prompt,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model or DEFAULT_GEMINI_MODEL,
            system=system,
            timeout=max(5, settings.gemini_timeout_seconds),
            temperature=temperature,
        )
    except GeminiError as exc:
        reason = str(exc)
        if reason == "GEMINI_API_KEY is not configured":
            return GeminiResponse(text=FALLBACK_NO_KEY, error="no_key")
        return GeminiResponse(
            text=(
                f"❗ 제미나이 응답을 받지 못했어요 ({reason}). "
                "잠시 뒤 다시 보내 주시면 이어서 답할게요."
            ),
            error=reason,
        )
    return GeminiResponse(text=text)
