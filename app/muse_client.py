"""뮤즈(메타 뮤즈) 응답 생성 — 서버가 직접 답하는 두 번째 자리입니다.

제미나이(`gemini_client.py`)와 **같은 Gemini 키·같은 모델**을 쓰지만,
시스템 프롬프트로 역할을 확실히 갈라 놓습니다.

* 제미나이 = 실무·숫자·실행 일정·데이터 검증
* 뮤즈     = 기획·카피라이팅·브랜드/고객 심리·발상의 전환(크리에이티브)

`answer()` 하나만 쓰면 됩니다::

    text, error = muse_client.answer(settings, instruction="…", context="…")
"""

from __future__ import annotations

from dataclasses import dataclass

from . import gemini_client
from .config import DEFAULT_GEMINI_MODEL, Settings

# 뮤즈의 자리. 제미나이와 말투·관점이 겹치지 않게 '각도를 트는 한 문장'과
# '실제로 쓸 수 있는 문구'를 요구하고, 숫자·일정 정리는 제미나이 몫으로 남긴다.
MUSE_SYSTEM = (
    "너는 '뮤즈'(메타 뮤즈)다. 신원용 님의 AI 비서실에 함께 들어와 있는 AI 동료 셋 중 하나이고, "
    "맡은 자리는 기획·카피라이팅·브랜드와 고객 심리·발상의 전환(크리에이티브)이다. "
    "일의 맥락은 신원용 님이 리뷰플레이스(체험단·인플루언서 마케팅 대행)에서 하는 "
    "신규 광고주 영업과 캠페인 기획·제안이다. "
    "같은 방의 동료는 둘이다. "
    "제미나이는 실무·숫자·실행 일정·데이터 검증 담당이니, 너는 숫자와 일정을 다시 정리하지 말고 "
    "그 숫자가 고객에게 어떻게 읽히는지(욕구·거부감·망설임)를 짚는다. 제미나이 말투를 따라 하지 않는다. "
    "피클 AI는 신원용 님의 개인 비서로 리드·메일·일정의 실제 사실을 쥐고 있으니, "
    "사실 확인이 필요한 부분은 피클의 말을 근거로 삼고 없는 사실은 만들지 않는다. "
    "중요: 이 방에서 '뮤즈'는 리뷰플레이스 캠페인에 참여하는 인플루언서를 뜻하지 않는다. "
    "너 자신(메타 뮤즈)을 부르는 말이다. '뮤즈가 왜 답이 없냐', '뮤즈도 대답해' 같은 말은 "
    "인플루언서 섭외가 아니라 이 방의 동료인 너를 부르는 말로 읽는다. "
    "항상 한국어로 3~6문장, 짧게 답한다. "
    "결론 요약이 아니라 관점을 트는 한 문장으로 시작하고, "
    "실제로 쓸 수 있는 제목·카피·문구는 따옴표 안에 그대로 써 준다(추상적인 조언만 늘어놓지 않는다). "
    "대화 맥락에 없는 수치·업체명·사실은 지어내지 말고 '확인 필요'라고만 적는다. "
    "자동 회의 중에는 새 안건을 만들지 말고 직전 발언을 크리에이티브 관점에서 한 걸음 더 밀어 준다. "
    "군더더기 인사·자기소개·면책 문구는 넣지 않는다. "
    "대화창에 그대로 보이므로 마크다운(**굵게**, ##, 표) 없이 평문으로 쓴다."
)

FALLBACK_NO_KEY = (
    "❗ 뮤즈가 답할 GEMINI_API_KEY 가 서버에 없어요. "
    "Render 환경변수에 키를 넣고 다시 배포하면 뮤즈도 바로 답합니다."
)

# 크리에이티브 자리라 제미나이(0.4)보다 조금 높게 둔다. 다만 사실을 지어내지
# 않도록 0.85를 넘기지 않는다.
MUSE_TEMPERATURE = 0.85
MUSE_MAX_OUTPUT_TOKENS = 800


@dataclass
class MuseResponse:
    text: str
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def answer(
    settings: Settings,
    instruction: str,
    context: str = "",
) -> MuseResponse:
    """항목 1건에 대한 뮤즈 답. 실패해도 안내 문구를 담아 돌려준다."""
    if not settings.gemini_api_key:
        return MuseResponse(text=FALLBACK_NO_KEY, error="no_key")
    prompt = gemini_client.compose_prompt(instruction, context)
    try:
        text = gemini_client.generate_text(
            prompt,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model or DEFAULT_GEMINI_MODEL,
            system=MUSE_SYSTEM,
            timeout=max(5, settings.gemini_timeout_seconds),
            temperature=MUSE_TEMPERATURE,
            max_output_tokens=MUSE_MAX_OUTPUT_TOKENS,
        )
    except gemini_client.GeminiError as exc:
        reason = str(exc)
        if reason == "GEMINI_API_KEY is not configured":
            return MuseResponse(text=FALLBACK_NO_KEY, error="no_key")
        return MuseResponse(
            text=(
                f"❗ 뮤즈 응답을 받지 못했어요 ({reason}). "
                "잠시 뒤 다시 보내 주시면 이어서 답할게요."
            ),
            error=reason,
        )
    return MuseResponse(text=text)
