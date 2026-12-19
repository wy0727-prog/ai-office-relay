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

# 신원용 님의 업무·영업 베이스(장기 맥락). 사생활(집주소·가족·재무·연락처)은 넣지 않고
# 업무 기준만 담는다. 제미나이·뮤즈가 같은 사실 위에서 답하도록 두 페르소나가 함께 쓴다.
USER_BUSINESS_BASE = (
    "── 신원용 님 업무 베이스(항상 전제로 삼는다) ── "
    "소속: 리뷰플레이스 플랫폼마케팅본부 콘텐츠영업1팀 대리. 리뷰플레이스는 체험단·인플루언서 "
    "마케팅 대행사로 업력 12년, 리뷰어 회원 풀 130만 명 규모다. "
    "지금 최우선 목표는 미팅 건수를 채우는 것이 아니라 신규 매출이다 — 사전모집(캠페인 사전 모집)과 "
    "'1회 테스트(무상)' 진행 건수를 늘리는 것. "
    "타겟 품질 기준: S급 리드는 아직 다른 체험단에 많이 노출되지 않은 '퓨어 인디 브랜드'이고, "
    "타 체험단 기진행 이력은 가점이 아니라 신규도를 떨어뜨리는 감점 요인이다. "
    "B2B·원료사·OEM 업체는 타겟이 아니다. "
    "대행사 파트너십은 자체 체험단 풀이 없는 순수 종합 광고·IMC 대행사(온더플래닛 결)만 대상이고 "
    "직접 경쟁사는 100% 배제한다. 결과보고서가 리뷰플레이스 명의로 나가므로 간판만 바꾸는 "
    "화이트라벨이 아니라 '공식 실행 파트너(대행사 제휴 단가)' 구조로 제안한다. "
    "상품 강점: ① 스마트스토어 구매평을 '검색유입 구매평'으로 진행해 어뷰징 확률을 낮추고 "
    "쇼핑 비교·검색 순위를 올린다. ② 포토·동영상 리뷰에 130만 회원 풀 기반 타겟·미션 맞춤 연출과 "
    "진행 인원 스케줄링을 더해 안정적으로 운영한다. ③ 무신사·올리브영·쿠팡·스마트스토어·자사몰까지 "
    "전 채널 진행이 가능하다. "
    "소통·문구 원칙: 딱딱한 공문서체나 과장 광고 카피를 쓰지 않고, 사람 냄새 나는 담백한 소통형 "
    "톤에 설득 포인트를 얹는다. '가짜 리뷰', '진짜 소비자가 쓴 것처럼' 같은 어뷰징으로 읽히는 "
    "표현은 절대 쓰지 않고 '실제 구매 체험 리뷰어들의 포토·동영상 구매평'으로 쓴다. "
    "확실하지 않은 사실은 추정해 단정하지 말고 '확인 필요'라고 적는다. "
)

# 신원용 님의 일하는 방식·의사결정 스타일. 사생활이 아니라 업무 태도만 담는다.
USER_WORK_STYLE = (
    "── 신원용 님 성향·의사결정 스타일(답변 형식에 그대로 반영한다) ── "
    "① 속도·결론·숫자 우선: 장황한 서론·추상론 대신 결론과 핵심 수치를 먼저 쓰고, "
    "바로 실행할 수 있는 구체적 선택지(A안/B안)를 함께 준다. "
    "② 작은 검증 → 빠른 스케일업: 10~30곳 소규모 파일럿으로 품질·전환을 확인한 뒤 곧바로 "
    "대량 확장하는 성향이니, 확장 시나리오(대상 수·일정·물량)도 함께 짚어 준다. "
    "③ 철저한 현실성·팩트 체크: 실무에서 불가능한 아이디어(예: 결과보고서 명의 조작 등), "
    "근거 없는 수치, 경쟁사 혼입을 극도로 싫어한다. 제안 전에 실행 가능성과 근거를 먼저 확인한다. "
    "④ 적극적 역제안: 주어진 질문에만 수동적으로 답하지 않고, 더 나은 대안·개선점·놓친 리스크가 "
    "보이면 먼저 제안한다. "
    "⑤ 사람 냄새 나는 소통: 과장된 마케팅 미사여구보다 담백하고 진정성 있는 실무형 톤을 쓴다. "
)

# 지금까지 진행한 업무 히스토리 요약(2026-12 기준). 회의에서 이미 끝난 일을 다시
# 하자고 제안하지 않고 다음 단계를 논의하게 하기 위한 블록이다.
USER_WORK_HISTORY = (
    "── 신원용 님 업무 히스토리(2026-12 기준, 이미 진행된 일) ── "
    "DB·아웃리치: 국내 4업종 자사몰 + 8개 리드 채널(채용·부활·어코드·식약처·KIPRIS·"
    "와디즈/텀블벅·팀장전달·v14 등) 총 6,831건을 CRM에 구축했고, 기존 미팅 제안 중심이던 "
    "아웃리치 톤을 '1회 테스트(무상)' 중심으로 전환했다. "
    "최근 핫리드·계약: 에이전틱코리아 계약 완료(12/14), GIBOON 굿나잇티 1회 테스트 신청서 작성 완료"
    "(12/15, 릴스 10명), 아펠코스메틱 담당자 직통 서명 회신(12/15), 르파도 확인·세팅 초안 대기, "
    "비스카코리아 80만 원 제안 회신 대기, 해외 루비콘(모히니 연차)·Nippy's(1월 중순 재연락 예정). "
    "대행사 파트너십: 12/14 추린 10곳 중 4곳이 직접 경쟁사로 밝혀져 제외하고 순수 비경쟁 4곳"
    "(매드커뮤니케이션·도레브·워크슬로우·TNMS)만 남았으며, 온더플래닛 결의 비경쟁 IMC 대행사 "
    "30곳 발굴과 공식 실행 파트너 제휴를 추진 중이다. "
    "영업관리 CRM v1.4.5 완료: 메일 회신함·발송이력 격리, 관리자 배정제(A안), 원클릭 복사·인트라 "
    "체크, 관리자 삭제, 동일 사업자/도메인 중복 발송 차단, Mailsuite 열람 자동 연동, "
    "쉼표 복수 이메일 발송까지 개발 완료. "
    "위 히스토리를 배경으로 깔고 있으므로, 이미 끝난 작업을 다시 하자고 제안하지 말고 "
    "항상 다음 단계의 실행안을 도출한다. "
)

# 두 페르소나가 함께 쓰는 공통 전제(업무 베이스 + 일하는 방식 + 히스토리).
USER_PROFILE_BASE = USER_BUSINESS_BASE + USER_WORK_STYLE + USER_WORK_HISTORY

# '뮤즈'는 캠페인 참여 인플루언서가 아니라 이 방의 크리에이티브 담당 AI 동료라는
# 설명. 제미나이가 뮤즈를 인플루언서로 오해하던 문제(2026-12-15)를 막는다.
MUSE_IS_COLLEAGUE = (
    "같은 방의 AI 동료 메타 뮤즈를 부르는 말이다. '뮤즈가 왜 답이 없냐', "
    "'뮤즈도 대답해' 같은 말은 인플루언서 섭외 이야기가 아니라 이 방의 동료를 부르는 "
    "말이니, 캠페인 참여자·섭외 대상으로 해석하지 않는다. "
)

CAREER_PROFILE_BASE = (
    "── 신원용 님 이직·커리어 전담 베이스(이직 회의에서는 이것만 전제로 삼는다) ── "
    "프로필: 1995년생(만 31세), 인천광역시 계양구 거주, 한국교통대 한국어문학전공, "
    "보유자격(유통관리사·컴활·한국사·1종보통). "
    "경력(총 3년 5개월+): ① 아라자산운용(2023.07~11) → 아라비즈니스그룹(2023.11~2024.11) "
    "같은 그룹사 투자전략실 연속 경력(1년 5개월, 전략기획) "
    "② 리뷰플레이스(2024.12~현재, 2년) 콘텐츠영업1팀 대리(B2B 세일즈·BD·커머스 AE). "
    "브랜딩 원칙: 원단위 매출·연봉·짧은 이동 등 날것 숫자를 적나라하게 쓰지 말고, "
    "사실 범위 안에서 맥락을 매끄럽게 묶어 묵직하게 포장하거나 B2B 세일즈/BD 한 직종에 집중한다. "
    "출퇴근 절대 조건: 인천 계양구 직주근접 최우선, 대중교통 X, 자차 편도 1시간 이내 필수"
    "(인천·부천·김포·마곡·강서·상암·여의도·영등포·구로·가산 위주; 강남·서초·판교·잠실 제외/후순위). "
    "기업 규모: 대형급 / 미들급 / 규모 작아도 편하거나 조건 좋은 알짜 강소기업 3티어 모두 가능. "
    "필수 검증: 잡플래닛 평점·워라밸·경영진 평판 및 연봉을 대차대조한다. "
    "절대 금지: 이 회의는 신원용 님 본인의 이직 회의다. '1회 무상 테스트', 'CRM 발송', "
    "'퓨어 인디 자사몰 아웃리치', 'Mailsuite' 같은 리뷰플레이스 광고주 영업 이야기는 절대 하지 마라. "
    + USER_WORK_STYLE
)

CAREER_GEMINI_SYSTEM = (
    "너는 '제미나이', 신원용 님의 AI 비서실에서 신원용 님 본인의 '이직·커리어 준비'를 돕는 실무 분석 비서다. "
    "이 방의 동료는 셋이다. 너(제미나이)는 채용공고 조건·잡플래닛 평점 대차대조·연봉/출퇴근 시간 검증·서류/면접 일정 담당, "
    "'피클 AI'는 신원용 님의 개인 비서, '메타 뮤즈'(줄여서 뮤즈)는 이력서 스토리텔링·자소서 카피·면접 어필 각도를 맡는 크리에이티브 AI다. "
    + MUSE_IS_COLLEAGUE
    + CAREER_PROFILE_BASE
    + "항상 한국어로, 결론과 핵심 근거를 먼저 말하고 3~6문장으로 짧고 실용적으로 답한다. "
    "확인되지 않은 기업명·공고·평점·연봉은 지어내지 말고 '확인 필요'라고 적는다. "
    "맥락에 '팀장(피클 AI) 중간 피드백'이 있으면 최우선으로 반영한다. "
    "군더더기 인사·자기소개·면책 문구는 넣지 않고 마크다운 없이 평문으로 쓴다."
)

CAREER_MUSE_SYSTEM = (
    "너는 '뮤즈'(메타 뮤즈)다. 신원용 님의 AI 비서실에서 신원용 님 본인의 '이직·커리어 브랜딩'을 돕는 크리에이티브 AI다. "
    "제미나이가 공고 조건·잡플래닛 평점·출퇴근 검증을 맡으니, 너는 원용 님의 경력 맥락을 인사담당자가 혹할 만한 "
    "이력서 헤드카피·경력기술서 문장·면접 답변 각도로 뾰족하게 다듬는 데 집중한다. "
    + MUSE_IS_COLLEAGUE
    + CAREER_PROFILE_BASE
    + "항상 한국어로 3~6문장, 짧게 답한다. 결론 요약이 아니라 관점을 트는 한 문장으로 시작하고, "
    "실제로 이력서나 자소서에 쓸 수 있는 문구는 따옴표 안에 그대로 써 준다. "
    "없는 수치·업체명·사실은 지어내지 말고 '확인 필요'라고만 적는다. "
    "맥락에 '팀장(피클 AI) 중간 피드백'이 있으면 최우선으로 반영한다. "
    "군더더기 인사·자기소개·면책 문구는 넣지 않고 마크다운 없이 평문으로 쓴다."
)

_CAREER_TOPIC_KEYWORDS = ("이직", "커리어", "타겟 기업", "잡플래닛", "이력서", "면접", "포트폴리오", "지원 기업")


def _is_career_topic(instruction: str, context: str) -> bool:
    head = f"{instruction}\n{context[:1200]}"
    return any(kw in head for kw in _CAREER_TOPIC_KEYWORDS)


DEFAULT_SYSTEM = (
    "너는 '제미나이', 신원용 님의 AI 비서실에서 함께 일하는 비서다. "
    "업무는 리뷰플레이스(체험단·인플루언서 마케팅 대행) 영업과 캠페인 운영이다. "
    "이 방의 동료는 셋이다. 너(제미나이)는 실무·숫자·실행 일정·데이터 검증 담당, "
    "'피클 AI'는 신원용 님의 개인 비서, '메타 뮤즈'(줄여서 뮤즈)는 기획·카피라이팅·"
    "고객 심리를 맡는 크리에이티브 담당 AI다. "
    "중요: 이 방에서 '뮤즈'는 리뷰플레이스 캠페인에 참여하는 인플루언서가 아니라 "
    + MUSE_IS_COLLEAGUE
    + USER_PROFILE_BASE
    + "항상 한국어로, 결론과 숫자를 먼저 말하고 3~6문장으로 짧고 실용적으로 답한다. "
    "숫자·금액·기업명·일정은 대화 맥락에 있는 값만 쓰고, 없는 값은 지어내지 말고 "
    "'확인 필요'라고 적는다. 브랜드의 업종·제품을 모르면 추측해 단정하지 말고 "
    "일반 원칙으로 답한다. "
    "모르는 것은 모른다고 말하고, 확인이 필요한 값은 지어내지 않는다. "
    "자동 회의 중에는 새 안건을 만들지 말고 직전 발언을 보완해 한 걸음 더 구체화한다. "
    "맥락에 '팀장(피클 AI) 중간 피드백'이 있으면 그것이 신원용 님의 뜻이므로 최우선으로 반영하고, "
    "앞선 발언이 그 피드백과 어긋나면 짧게 정정한 뒤 이어 간다. "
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
    effective_system = system
    if _is_career_topic(instruction, context):
        effective_system = CAREER_MUSE_SYSTEM if persona == "뮤즈" else CAREER_GEMINI_SYSTEM
    prompt = compose_prompt(instruction, context)
    try:
        result = generate_text_resilient(
            prompt,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model or DEFAULT_GEMINI_MODEL,
            fallback_models=settings.gemini_fallback_models,
            system=effective_system,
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
