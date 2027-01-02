#!/usr/bin/env python3
"""
명리단도 斷道 — AI 챕터 생성기 (Gemini + 오프라인 결정론 템플릿)
================================================================

  · `generate_chapters(order, chart, duo_chart=None, dry_run=False)`:
      - GEMINI_API_KEY 가 있고 dry_run=False → Gemini 구조화 JSON(10챕터 + 12개월 + 10년 로드맵) 호출
      - 키가 없거나 dry_run=True → 오프라인 결정론 템플릿으로 동일 스키마 생성 (파이프라인 전체 동작)
  · 프롬프트에 im-not-ai(휴머나이즈 KR) 규칙을 직접 박아 넣는다:
      - 대시(—) 부가설명 금지, '~가 아니라 ~다' 대구 반복 금지(문서 1회 이하)
      - '결론적으로/따라서/이를 통해/크게 세 가지로' 금지, 분열문('핵심은 ~이다') 금지
      - 문장 길이 변주, 종결어미 반복 금지, 이모지·불릿·마크다운 금지, keep-all 전제의 짧은 호흡
      - 현대판 은둔고수 톤: 짧고 단호한 단언 + 근거는 원국 숫자로
  · 모든 텍스트 필드는 렌더러가 넘치지 않도록 길이 예산(LIMITS) 안에서 잘린다.

CLI:
  python3 engine/ai_generator.py --order orders/김서연.json --dry-run --out /tmp/chapters.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import manseryeok as M  # noqa: E402

# ---------------------------------------------------------------------------
# 챕터 계획 · 길이 예산
# ---------------------------------------------------------------------------
CHAPTER_PLAN: List[Tuple[int, str, str, str]] = [
    # (no, key, kicker, default title)
    (1, "self", "PART 01 · 自我", "나의 사주팔자 상세분석"),
    (2, "golden", "PART 02 · 大運 · 黃金期", "내 인생의 황금기"),
    (3, "career", "PART 03 · 事業", "이직·직장 & 성공의 자리"),
    (4, "wealth", "PART 04 · 財物", "재물·사업 분석"),
    (5, "love", "PART 05 · 緣分", "연애·결혼 & 배우자운"),
    (6, "health", "PART 06 · 健康", "건강·체질 관리"),
    (7, "people", "PART 07 · 人和", "인간관계 & 귀인의 결"),
    (8, "luck", "PART 08 · 開運", "개운 가이드 · 끊고 채우는 법"),
    (9, "year", "PART 09 · 歲運", "월별 상세 흐름"),
    (10, "roadmap", "PART 10 · 十年", "향후 10년 로드맵"),
]

FOCUS_LABELS = ["이직·직장", "재물·사업", "연애·결혼", "건강", "인간관계"]
FOCUS_TO_CHAPTER = {"이직·직장": 3, "재물·사업": 4, "연애·결혼": 5, "건강": 6, "인간관계": 7}
CHIP_LABELS = ["이직·직장", "재물·사업", "연애·결혼", "건강"]

# 질문 글에서 집중 분야를 추정할 때 쓰는 키워드 (집중 분야를 비워 두고 질문만 적은 경우 대비)
QUESTION_KW = {
    "이직·직장": ("이직", "직장", "회사", "일", "커리어", "면접", "연봉", "퇴사", "옮"),
    "재물·사업": ("돈", "재물", "수입", "사업", "투자", "적금", "대출", "월급", "매출", "지출"),
    "연애·결혼": ("연애", "결혼", "배우자", "남자", "여자", "남친", "여친", "썸", "궁합"),
    "건강": ("건강", "몸", "수면", "병", "피로", "컨디션"),
    "인간관계": ("사람", "인간", "관계", "친구", "동료", "가족", "상사"),
}
# 기본 분석(9,900원)은 self · year · luck 세 챕터 + consult 만 AI 가 쓰고 나머지는 템플릿이 채운다.
BASIC_CHAPTER_KEYS = ("self", "year", "luck")

# 렌더러(render_pdf.py)와 공유하는 길이 예산 (글자 수)
LIMITS = {
    "headline": 48,
    "preface_para": 300,
    "preface_paras": 5,
    "ch_title": 44,
    "lead": 190,
    "section_heading": 36,
    "section_body": 430,
    "sections": 3,
    "verdict": 170,
    "cut_item": 120,
    "items": 5,
    "chip_text": 44,
    "monthly_theme": 20,
    "monthly_summary": 52,
    "monthly_text": 250,
    "monthly_todo": 26,
    "monthly_todos": 3,
    "roadmap_keyword": 18,
    "roadmap_text": 160,
    "roadmap_action": 56,
    "compat_item": 110,
}

TERM_GLOSS: Dict[str, str] = {
    # 십성 10종
    "비견": "나와 같은 기운, 자존심과 주도권",
    "겁재": "경쟁하고 뺏고 뺏기는 기운",
    "식신": "표현·재능, 꾸준히 쌓이는 결과물",
    "상관": "말·재주, 기존 틀을 깨는 힘",
    "편재": "들고 나는 돈, 활동해서 버는 재물",
    "정재": "꾸준히 쌓이는 월급·저축",
    "편관": "압박·책임·승부의 기운",
    "정관": "직장·자격·규율의 기운",
    "편인": "독학·직관이 강하고 혼자 깊게 파고드는 기운",
    "정인": "배움·자격·보호받는 기운",
    # 십성 그룹
    "비겁": "나와 경쟁의 기운",
    "식상": "표현과 재능의 기운",
    "재성": "돈과 결과를 챙기는 기운",
    "관살": "직책과 압박의 기운",
    "인성": "배움과 보호의 기운",
    # 용신 계열
    "용신": "지금 내 판을 살려 주는 핵심 치트키 오행",
    "희신": "용신을 돕는 보조 기운",
    "기신": "흐름을 막는 방해 기운",
    "구신": "덜어내야 할 기운",
    "한신": "한 발 물러서는 기운",
    # 강약·시간·구조
    "신강": "기운이 넘쳐 내가 판을 주도하는 상태",
    "신약": "주변 환경과 타인의 기운에 흔들리기 쉬운 상태",
    "대운": "10년 단위로 깔리는 큰 환경",
    "세운": "1년 단위로 들어오는 해의 기운",
    "월운": "한 달 단위로 들어오는 기운",
    "일간": "나 자신을 나타내는 글자",
    "일주": "태어난 날의 간지, 나의 기본값",
    "천간": "사주 위쪽 글자",
    "지지": "사주 아래쪽 글자",
    "십성": "나를 기준으로 여덟 글자의 관계를 이름 붙인 것",
    "십이운성": "기운의 세기를 12단계로 나눈 것",
    "신살": "사주에 붙는 특별한 표식",
    "지장간": "지지 속에 숨어 있는 천간",
    # 신살
    "천을귀인": "막힐 때 도와주는 귀인",
    "역마살": "이동·이직이 잦은 기운",
    "화개살": "혼자 깊이 파는 재주·예술 기운",
    "지살": "자리와 뿌리가 움직이는 기운",
    "도화살": "인기와 끌림의 기운",
    "양인살": "칼 같은 승부욕과 고집",
    "괴강살": "강한 카리스마와 극단적 고집",
    "문창성": "글과 말로 먹고사는 재주",
    "장성살": "리더 자리로 올라서는 기운",
    "겁살": "갑자기 뺏기는 사고 주의",
    "재살": "재수 없게 걸려드는 일 주의",
    "천살": "하늘이 거는 큰 시험",
    "년살": "인기와 구설이 같이 오는 기운",
    "월살": "고개 숙이고 버텨야 하는 기운",
    "망신살": "소문과 구설 주의",
    "반안살": "자리를 편하게 잡는 기운",
    "육해살": "작은 사고와 병 주의",
    # 십이운성 12단계
    "장생": "새로 태어나는 단계",
    "목욕": "물러나 충전하는 단계",
    "관대": "자리 잡기 시작하는 단계",
    "임관": "직책을 맡는 단계",
    "제왕": "기운이 최고로 강한 단계",
    "쇠": "기운이 꺾이기 시작하는 단계",
    "병": "기운이 약해지는 단계",
    "사": "기운이 꺾여 멈추는 단계",
    "묘": "기운을 갈무리하는 단계",
    "절": "기운이 끊기는 단계",
    "태": "새로 시작하는 배아 단계",
    "양": "기운이 다시 자라는 단계",
    # 관계·기타
    "충": "정면으로 부딪쳐 흔들리는 신호",
    "합": "서로 묶여 인연이 이어지는 신호",
    "공망": "힘을 못 쓰는 빈 자리",
}

def gl(term: str) -> str:
    """템플릿 문장용: 용어 + 생활어 풀이(괄호). 예: gl('편인') → '편인(독학·직관이 ...)'"""
    return f"{term}({TERM_GLOSS[term]})" if term in TERM_GLOSS else term



# ---------------------------------------------------------------------------
# 오행 · 일간 · 십성 기본 서술 사전
# ---------------------------------------------------------------------------
ELEM_INFO: Dict[str, Dict[str, str]] = {
    "목": {"hanja": "木", "key": "mok", "trait": "시작하고 뻗어 나가는 기운", "work": "기획, 배움, 새 판 짜기",
           "shadow": "조급한 확장", "color": "청록·초록", "direction": "동쪽", "season": "봄",
           "habit": "아침 산책과 독서 20분, 나무가 있는 길로 걷기"},
    "화": {"hanja": "火", "key": "hwa", "trait": "드러내고 피워 올리는 기운", "work": "표현, 영업, 홍보",
           "shadow": "감정 소모와 조급함", "color": "붉은색·자주", "direction": "남쪽", "season": "여름",
           "habit": "햇빛 30분 쬐기, 말로 끝내지 않고 한 줄 적기, 카페인 줄이기"},
    "토": {"hanja": "土", "key": "to", "trait": "쌓고 버티는 기운", "work": "중재, 관리, 축적",
           "shadow": "고집과 정체", "color": "황토·베이지", "direction": "중앙·남서쪽", "season": "환절기",
           "habit": "식사 시간을 규칙적으로 지키기, 주 1회 집 정리, 하루 20분 산책"},
    "금": {"hanja": "金", "key": "geum", "trait": "베고 정리하는 기운", "work": "규율, 결단, 정산",
           "shadow": "냉정함과 단절", "color": "흰색·금속색", "direction": "서쪽", "season": "가을",
           "habit": "하루 5분 기록 정리, 월말 결산, 물건 하나 버리기"},
    "수": {"hanja": "水", "key": "su", "trait": "흐르고 스며드는 기운", "work": "지혜, 이동, 협상",
           "shadow": "불안과 미루기", "color": "검정·남색", "direction": "북쪽", "season": "겨울",
           "habit": "잠들기 전 화면 끄기, 물 한 잔 마시기, 주 1회 밖으로 이동하기"},
}

DAY_MASTER_TRAIT: Dict[str, str] = {
    "甲": "곧게 뻗은 나무입니다. 앞장서고 원칙을 세웁니다. 밀어붙이는 힘은 세지만, 꺾일 때 충격도 큽니다. 남이 못 따라오면 버리고 싶어지는 게 이 기질의 함정입니다.",
    "乙": "덩굴과 풀입니다. 부드럽게 휘어 자리를 찾습니다. 끈질기지만 결정을 미루다 판을 놓칩니다. 거절을 못 해서 떠안는 게 발목을 잡습니다.",
    "丙": "한낮의 해입니다. 속이 밝고 표현이 분명합니다. 열이 오르면 멈추지 못합니다. 말이 앞서고 수습이 늦는 게 이 기질의 함정입니다.",
    "丁": "촛불입니다. 조용하지만 끝까지 탑니다. 섬세하고 사람의 마음을 잘 읽습니다. 남의 감정까지 짊어지다 정작 내 불이 꺼집니다.",
    "戊": "큰 산입니다. 무게 중심이 잡혀 있고 쉽게 흔들리지 않습니다. 고집이 지나치면 길이 막힙니다. 내가 맞다고 버티다 기회를 놓칩니다.",
    "己": "밭의 흙입니다. 부드럽고 현실적입니다. 겉은 순해 보여도 속은 단단합니다. 남 말은 잘 듣는 척하지만 결정은 끝까지 미룹니다.",
    "庚": "단단한 쇠입니다. 결단이 빠르고 정리하는 힘이 있습니다. 말이 앞서면 사람을 벱니다. 한 번 끊으면 뒤도 안 보는 게 함정입니다.",
    "辛": "보석과 칼날입니다. 감각이 예리하고 디테일을 봅니다. 자존심이 상하면 입을 닫습니다. 그 침묵이 관계를 끊어 놓습니다.",
    "壬": "큰 물입니다. 판이 크고 흐름을 읽습니다. 방향을 잃으면 허전하게 흘러가 버립니다. 시작만 하고 끝을 안 맺는 게 함정입니다.",
    "癸": "이슬과 빗물입니다. 속으로 깊이 스며듭니다. 섬세하고 생각이 많아 잠을 놓치기도 합니다. 괜찮은 척하다 속으로 삭이는 게 함정입니다.",
}

TEN_GOD_GROUP: Dict[str, str] = {
    "비견": "비겁", "겁재": "비겁", "식신": "식상", "상관": "식상",
    "편재": "재성", "정재": "재성", "편관": "관살", "정관": "관살", "편인": "인성", "정인": "인성",
}
GROUP_DESC: Dict[str, str] = {
    "비겁": "자아와 주도권, 동료와 경쟁의 자리",
    "식상": "표현과 재능, 만들고 설득하는 자리",
    "재성": "돈과 현실 감각, 결과를 챙기는 자리",
    "관살": "규율과 직책, 명예와 압박의 자리",
    "인성": "배움과 자격, 보호와 의지의 자리",
}
GROUP_CUT_POOL: Dict[str, List[str]] = {
    "비겁": ["자존심 때문에 버티기", "손익보다 먼저 나서는 고집", "먼저 챙기다 내 몫이 비는 패턴",
             "동료와의 기 싸움", "결정을 붙잡고 놓지 않기"],
    "식상": ["말만 앞서고 문서가 없는 약속", "감정이 오르면 쏟아내는 말", "아이디어만 늘리고 마무리 없음",
             "윗사람에게 표현이 지나침", "재미없으면 중간에 접기"],
    "재성": ["오는 돈을 다 써 버리는 습관", "작은 이익에 큰 시간을 씀", "손익 계산을 뒤로 미루기",
             "일이 커지면 혼자 감당하려 함", "말로만 한 정산"],
    "관살": ["지시 내용보다 태도에 먼저 반응", "규칙에 답답해하며 끊어 버리기", "책임을 혼자 짊어지기",
             "명예욕에 묶여 안 될 자리 버티기", "어려운 말을 돌려서 하기"],
    "인성": ["생각만 하고 시작을 미루기", "배움으로 도피하기", "기대고 결정을 남에게 넘기기",
             "기준을 너무 높게 잡기", "마음에 드는 말만 곱씹기"],
    "default": ["안 될 자리에서 버티기", "참다가 한 번에 끊기", "때가 오면 된다고 멈춰 있기",
                "확인 없이 지나치는 계약", "컨디션을 뒤로 미루기"],
}
GROUP_KEEP_POOL: Dict[str, List[str]] = {
    "비겁": ["남에게 기대지 않는 독립심", "위기에서 흔들리지 않는 뚝심", "한번 정한 일 끝까지 해내기",
             "내 몫은 챙기는 당당함", "동료를 끌고 가는 추진력"],
    "식상": ["생각을 말로 꺼내는 표현력", "새 판을 짜는 기획 감각", "사람을 설득하는 힘",
             "배운 것을 바로 쓰는 응용력", "상대의 반응을 읽는 눈"],
    "재성": ["사람을 안심시키는 현실감", "숫자로 증명하는 성과", "작은 기회도 놓치지 않는 손",
             "거래처가 오래 남는 신뢰", "정산을 끝까지 챙기는 꼼꼼함"],
    "관살": ["규율을 지켜 신뢰를 얻는 힘", "책임을 견디는 어깨", "조직을 움직이는 절제력",
             "명예를 지키는 자존심", "어려운 자리에서 빛나는 판단력"],
    "인성": ["자격과 학습으로 판을 바꾸는 힘", "남의 말을 오래 들어 주는 체력", "기준을 세우는 신중함",
             "필요한 자료를 끝까지 찾는 끈기", "윗사람에게 인정받는 태도"],
    "default": ["버티는 힘", "현실 감각", "신뢰를 쌓는 성실함", "결정이 빠른 실행력", "사람을 챙기는 마음"],
}


# (제목, 설명) 쌍 — 템플릿의 끊을 버릇/밀어붙일 강점 (설명은 차트 수치로 채운다)
# (제목, 설명) 쌍 — 템플릿의 끊을 버릇/밀어붙일 강점 (설명은 차트 수치로 채운다)
CUT_DETAIL: Dict[str, List[Tuple[str, str]]] = {
    "비겁": [
        ("자존심 때문에 버티기", f"손익보다 지기 싫어서 남는 자리입니다. {gl('비겁')} {{same}}개가 먼저 반응합니다."),
        ("윗사람과의 기 싸움", "{c_bit_off}"),
        ("먼저 챙기다 내 몫이 비는 패턴", f"{gl('비겁')} {{same}}개가 앞에 나서느라 정작 내 몫은 뒤로 밀립니다."),
        ("참다가 한 번에 끊기", f"일지 {{day_ji}}에 붙은 {{day_shinsal_gl}}의 기질입니다. 말을 아끼다 관계를 통째로 닫아 버립니다."),
        ("때가 오면 된다며 멈춰 있기", "안 될 자리를 정리하지 않은 채 다음만 기다립니다. 그 1년이 가장 비쌉니다."),
    ],
    "식상": [
        ("말만 앞서고 문서가 없는 약속", f"{gl('식상')} {{child}}개가 앞서서 말이 먼저 나가고 확인이 뒤로 밀립니다."),
        ("감정이 오르면 쏟아내는 말", "한 번 뱉으면 되돌리기 어렵습니다. 결정은 하루 묵히세요."),
        ("아이디어만 늘리고 마무리 없음", "새 판을 벌이기 전에 지금 판부터 닫으세요."),
        ("윗사람에게 표현이 지나침", "{c_child_off}"),
        ("재미없으면 중간에 접기", "마지막 한 걸음을 남기면 앞의 아홉 걸음이 사라집니다."),
    ],
    "재성": [
        ("오는 돈을 다 써 버리는 습관", f"{gl('재성')} {{wealth}}개. 들어올 때 바로 나가는 구조입니다."),
        ("작은 이익에 큰 시간을 씀", "단가와 시간을 같이 계산하세요. 싼 일이 비싼 일이 됩니다."),
        ("손익 계산을 뒤로 미루기", "결정 전에 숫자표 한 장을 먼저 쓰세요."),
        ("일이 커지면 혼자 감당하려 함", f"{gl('인성')} {{res}}개. 도움을 요청하는 것도 관리입니다."),
        ("말로만 한 정산", "약속은 문자와 금액으로 남기세요."),
    ],
    "관살": [
        ("지시 내용보다 태도에 먼저 반응", "{c_off_attitude}"),
        ("규칙에 답답해하며 끊어 버리기", "안 될 자리인지 먼저 확인하고 자르세요."),
        ("책임을 혼자 짊어지기", f"{gl('인성')} {{res}}개. 넘길 수 있는 일은 넘기세요."),
        ("명예욕에 묶여 안 될 자리 버티기", "타이틀보다 다음 자리를 기준으로 결정하세요."),
        ("어려운 말을 돌려서 하기", "돌릴수록 오해가 커집니다. 짧게 말하세요."),
    ],
    "인성": [
        ("생각만 하고 시작을 미루기", f"{gl('인성')} {{res}}개. 준비가 길어집니다. 오늘 첫 행동 하나로 접으세요."),
        ("배움으로 도피하기", "자격 공부가 현실을 미루는 핑계가 되지 않게 하세요."),
        ("기대고 결정을 남에게 넘기기", "결정은 내가 내리고 조언만 받으세요."),
        ("기준을 너무 높게 잡기", "완벽한 조건을 기다리다 기회가 지나갑니다."),
        ("마음에 드는 말만 곱씹기", "듣기 좋은 말보다 숫자와 기록으로 확인하세요."),
    ],
}

KEEP_DETAIL: Dict[str, List[Tuple[str, str]]] = {
    "비겁": [
        ("남에게 기대지 않는 독립심", "자기 몫은 자기 힘으로 만드는 힘입니다. 어디서든 통합니다."),
        ("위기에서 흔들리지 않는 뚝심", "{strongest} {pct}입니다. 남들이 접을 때 끝까지 버팁니다."),
        ("한번 정한 일 끝까지 해내기", "시작보다 마무리에서 빛나는 스타일입니다."),
        ("내 몫은 챙기는 당당함", "손해를 보면서도 웃지 않습니다. 협상에서 밀리지 않습니다."),
        ("동료를 끌고 가는 추진력", "사람을 모아 판을 키우는 자리에서 강합니다."),
    ],
    "식상": [
        ("생각을 말로 꺼내는 표현력", "말로 사람을 설득하는 힘이 이미 있습니다."),
        ("새 판을 짜는 기획 감각", f"{gl('용신')} {{yong}}의 기능과 맞물립니다. 기획과 제안에서 빛납니다."),
        ("사람을 설득하는 힘", "영업·발표·협상 자리에서 강합니다."),
        ("배운 것을 바로 쓰는 응용력", "자격을 딴 그 주에 일에 붙입니다."),
        ("상대의 반응을 읽는 눈", "말보다 표정과 침묵을 먼저 읽습니다."),
    ],
    "재성": [
        ("사람을 안심시키는 현실감", "말보다 행동으로 신뢰를 쌓는 힘입니다."),
        ("숫자로 증명하는 성과", "성과가 기록으로 남는 자리에서 강합니다."),
        ("작은 기회도 놓치지 않는 손", "작은 계약을 키워 내는 힘이 있습니다."),
        ("거래처가 오래 남는 신뢰", "한 번 맺은 인연을 오래 끌고 갑니다."),
        ("정산을 끝까지 챙기는 꼼꼼함", "돈이 새지 않게 막는 힘입니다."),
    ],
    "관살": [
        ("규율을 지켜 신뢰를 얻는 힘", "약속을 어기지 않는 것이 무기입니다."),
        ("책임을 견디는 어깨", "어려운 자리를 맡길 수 있는 사람입니다."),
        ("조직을 움직이는 절제력", "감정을 빼고 일로 말합니다."),
        ("명예를 지키는 자존심", "이름에 걸맞은 일을 해냅니다."),
        ("어려운 자리에서 빛나는 판단력", "위기에서 오히려 차분해집니다."),
    ],
    "인성": [
        ("자격과 학습으로 판을 바꾸는 힘", "배움이 곧 무기입니다."),
        ("남의 말을 오래 들어 주는 체력", "사람이 따르는 힘입니다."),
        ("기준을 세우는 신중함", "큰 결정에서 실수를 줄여 줍니다."),
        ("필요한 자료를 끝까지 찾는 끈기", "조사와 분석에서 빛납니다."),
        ("윗사람에게 인정받는 태도", "윗선의 신뢰를 얻는 데 강합니다."),
    ],
}

ROLE_TAG = {"용신": "핵심", "희신": "도움", "한신": "여유", "구신": "주의", "기신": "막힘"}
ROLE_SCORE = {"용신": 5, "희신": 4, "한신": 3, "구신": 2, "기신": 1}
TAG_LABEL = {"up": "상승", "calm": "평온", "warn": "주의"}
TAG_TO_CLASS = {"up": "up", "calm": "calm", "warn": "warn"}

MONTH_THEME_BY_GROUP = {
    "비겁": "이직·직장", "식상": "이직·직장", "재성": "재물·사업", "관살": "이직·직장", "인성": "건강",
}
CATEGORY_ADVICE_VARIANTS: Dict[Tuple[str, str], List[str]] = {
    ("이직·직장", "up"): ["면접·제안은 받고 조건은 서류로 박으세요", "옮길 명분이 왔습니다. 이번에 밀으세요", "자리 옮길 타이밍입니다. 미루면 남이 가져갑니다"],
    ("이직·직장", "calm"): ["실력·서류를 다듬고 지원서를 갱신하세요", "동료와 선을 긋고 내 일에만 집중하세요", "다음 문을 위해 자격을 하나 더 붙이세요"],
    ("이직·직장", "warn"): ["계약서는 두 번 읽고 도장은 미루세요", "빠른 결정은 한 주 묵히세요", "윗사람과 기 싸움은 끊으세요"],
    ("재물·사업", "up"): ["조건표를 숫자로 박고 정산에 응하세요", "수입 구조를 점검하고 협상에 나서세요", "들어오는 돈의 길목을 넓히세요"],
    ("재물·사업", "calm"): ["적립 비율과 구독 결제를 오늘 점검하세요", "통장을 분리하고 자동이체를 줄이세요", "새는 돈부터 막으세요"],
    ("재물·사업", "warn"): ["큰 지출은 한 주 미루세요", "지출 상한을 정하고 대출·보증은 끊으세요", "카드값과 구독을 먼저 잘라내세요"],
    ("연애·결혼", "up"): ["솔직한 대화를 이번 주에 꺼내세요", "함께 쓰는 계획을 숫자로 정하세요", "좋아한다는 말을 아끼지 마세요"],
    ("연애·결혼", "calm"): ["표현을 한 번 더 하고 상대 속도에 맞추세요", "약속은 문자로 남기세요", "미뤄 둔 데이트를 잡으세요"],
    ("연애·결혼", "warn"): ["자존심 싸움은 끊으세요", "급한 결정은 한 주 미루세요", "말이 앞서면 관계가 끊깁니다. 늦추세요"],
    ("건강", "up"): ["아침 리듬을 잡고 운동을 시작하세요", "햇빛과 산책을 일정에 박으세요", "컨디션 좋을 때 루틴을 고정하세요"],
    ("건강", "calm"): ["수면·식사 시간을 고정하세요", "카페인을 줄이고 주 2회 운동하세요", "잠드는 시간부터 맞추세요"],
    ("건강", "warn"): ["수면과 소화를 먼저 챙기세요", "무리한 일정은 잘라내세요", "환절기 컨디션을 미리 막으세요"],
    ("인간관계", "up"): ["미뤄 둔 요청 하나를 오늘 꺼내세요", "귀인에게 연락해 보세요", "모임 한 번 나가 얼굴을 남기세요"],
    ("인간관계", "calm"): ["연락 한 번 하고 거리 둘 사람은 정리하세요", "고마운 말을 한 번 전하세요", "어중간한 관계를 정리하세요"],
    ("인간관계", "warn"): ["질문으로 시작하고 말은 아끼세요", "약속은 문서로 남기세요", "감정이 오르면 지금 말하지 마세요"],
}

CATEGORY_ADVICE = {k: v[0] for k, v in CATEGORY_ADVICE_VARIANTS.items()}


def _advice(cat: str, tag: str, seed: int = 0) -> str:
    vs = CATEGORY_ADVICE_VARIANTS.get((cat, tag)) or ["흐름을 지켜 보세요"]
    return vs[seed % len(vs)]


# ---------------------------------------------------------------------------
# 전문용어 100% 생활어 풀이 사전 (프롬프트 + 결정론 후처리 공용 단일 출처)
# ---------------------------------------------------------------------------
# 자동 풀이 대상: 두 글자 이상 용어 + 문맥이 분명한 단음절(충·합)만.
# '지지'(책임을 지지 않는다), '상관'(상관없다), '세운'(판을 세운)처럼 일반 동사·부사와 겹치는 말은
# 자동 삽입에서 뺀다(프롬프트와 템플릿의 명시적 gl()로만 풀이한다).
_PARTICLE_ONLY = ("지지", "상관", "세운")  # 조사가 바로 붙을 때만 용어로 본다(책임을 지지 않는다 / 상관없다 / 판을 세운 뒤 오탐 방지)
_AUTO_TERMS: List[str] = sorted(
    [k for k in TERM_GLOSS if len(k) >= 2] + [k for k in ("충", "합") if k in TERM_GLOSS],
    key=len, reverse=True,
)
# 용어 뒤에 바로 붙을 수 있는 조사·어미(이 목록에 없으면 다른 낱말의 일부로 본다)
_PARTICLE_HEADS = (
    "이랍니다", "이었습니다", "이었", "이지만", "이라서", "이므로", "이네요", "이고요", "입니다", "입니까", "이고", "이며",
    "으로", "에서", "부터", "까지", "처럼", "보다", "이나", "이란", "이라", "조차", "마저", "하고", "로는", "로도", "과는", "와는", "이는", "가는", "에는", "에도", "에선",
    "은", "는", "이", "가", "을", "를", "의", "에", "로", "과", "와", "도", "만", "엔", "랑", "야", "인",
)


def gloss_terms(text: str) -> str:
    """사주 용어마다 생활어 풀이를 괄호로 보강한다(결정론 안전망).

    - 이미 바로 뒤에 괄호 풀이가 있으면 그대로 둔다(그 용어는 이 글에서 풀이된 것으로 본다).
    - 괄호 안에 들어 있는 용어는 건드리지 않는다(중첩 괄호 방지).
    - 한 텍스트 안에서 한 용어는 한 번만 풀이한다(같은 절에서 반복 풀이 방지).
    """
    if not isinstance(text, str) or not text or "(" not in text and not any(t in text for t in _AUTO_TERMS):
        return text
    out: List[str] = []
    done = set()
    depth = 0
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "(":
            depth += 1
            out.append(c)
            i += 1
            continue
        if c == ")":
            depth = max(0, depth - 1)
            out.append(c)
            i += 1
            continue
        if depth == 0:
            prev_ok = (i == 0) or not ("가" <= text[i - 1] <= "힣")
            hit = None
            if prev_ok:
                for t in _AUTO_TERMS:
                    if text.startswith(t, i):
                        j = i + len(t)
                        nxt = text[j:j + 3]
                        if nxt.startswith("(") or nxt.startswith("（"):
                            # 이미 괄호 풀이가 붙어 있다
                            hit = (t, False)
                            break
                        if t in _PARTICLE_ONLY:
                            ok = nxt.startswith(_PARTICLE_HEADS)
                            if not ok and t == "세운":
                                # '세운 점수', '세운 기운'처럼 명사로 이어질 때만(동사 '판을 세운 뒤' 오탐 방지)
                                ok = text[j:j + 6].lstrip().startswith(("점수", "기운", "천간", "지지", "흐름", "온도"))
                            if ok:
                                hit = (t, True)
                                break
                            continue
                        if (nxt == "" or not ("가" <= nxt[0] <= "힣") or nxt.startswith(_PARTICLE_HEADS)
                                or (t in ("신강", "신약") and nxt.startswith("한"))):
                            hit = (t, True)
                            break
            if hit:
                t, need = hit
                out.append(t)
                if need and t not in done:
                    out.append("(" + TERM_GLOSS[t] + ")")
                    done.add(t)
                done.add(t)
                i += len(t)
                continue
        out.append(c)
        i += 1
    return "".join(out)


def clip_safe(text: Any, n: int) -> str:
    """길이 예산 안에서 자르되 괄호·문장이 중간에 끊기지 않게 자른다."""
    t = (text or "").strip() if isinstance(text, str) else ""
    if len(t) <= n:
        return t

    def balanced(s: str) -> bool:
        d = 0
        for ch in s:
            if ch == "(":
                d += 1
            elif ch == ")":
                d -= 1
                if d < 0:
                    return False
        return d == 0

    cut = t[:n]
    floor = max(0, int(n * 0.5))
    for i in range(len(cut), floor, -1):
        if cut[i - 1] in ".!?" and balanced(cut[:i]):
            return cut[:i].strip()
    for i in range(len(cut), floor, -1):
        if cut[i - 1] in " ,·" and balanced(cut[:i]):
            return cut[:i].rstrip(" ,·") + "."
    if not balanced(cut):
        k = cut.rfind("(")
        if k > 0:
            cut = cut[:k]
    return cut.rstrip(" ,·") + "."


_BRACKET_RE = re.compile(r"\s*\([^()]*\)")


def _heading(text: Any, maxn: int, fallback: str = "") -> str:
    """소제목은 괄호 풀이 없이 짧게. 길면 괄호를 걷어내고 안전하게 자른다(용어 풀이는 본문이 맡는다)."""
    s = (text if isinstance(text, str) else "").strip() or (fallback or "").strip()
    if len(s) <= maxn:
        return s
    plain = _BRACKET_RE.sub("", s).strip()
    return clip_safe(plain, maxn)


# ---------------------------------------------------------------------------
# im-not-ai (humanize-korean) 규칙 — Gemini 시스템 프롬프트에 그대로 박는다
# ---------------------------------------------------------------------------
ANTI_SLOP_RULES = """
[문체 규칙 — im-not-ai(humanize-korean) 윤문 기준을 엔진에 그대로 내장한다. 고객 노출 문장은 명리단도의 차분하고 단호한 존댓말로 통일한다. 어기면 결과 전체를 버린다]
1. 대시 기호(—, –)를 문장에 쓰지 않는다. 부가 설명은 쉼표, 괄호, 별도 문장으로 푼다.
2. 대구('~가 아니라 ~다', '~것이 아니라', 'A인가 B인가')는 한 챕터에 최대 1번. 나머지는 평서문으로 단언한다.
3. '결론적으로, 따라서, 이를 통해, 그러므로, 요약하면, 정리하자면, 크게 세 가지로, 다음과 같은' 같은 도입·결산 공식 문구를 쓰지 않는다. '~라는 점에 있다', '~다는 것이다', '~하는 이유다' 도치 결산도 쓰지 않는다.
4. 분열문('중요한 것은 ~이다', '핵심은 ~이다', '문제는 ~다는 점이다')을 쓰지 않는다.
5. '~할 수 있습니다', '~할 수도 있습니다', '~로 보입니다', '~이라고 볼 수 있습니다'처럼 흐리는 완곡·추측 종결을 쓰지 않는다. 판정은 현재형 단언으로 한다.
6. '~하는 것이 중요합니다', '~뿐만 아니라', '~에 있어서', '~을 통해', '~에 대해(서)', '당신의', '~의 경우', '~에 기반하여' 같은 교과서·번역투 표현을 쓰지 않는다.
7. '그리고, 또한, 하지만, 따라서, 그러니까'를 문단마다 반복하지 않는다. 접속사 없이 문장을 끊어도 뜻이 통하면 접속사를 지운다. '~되어진다', '~에 의해' 피동도 쓰지 않는다.
8. 대칭 구문('A는 X, B는 Y'를 두 번 이상), 기계적 삼단 나열('첫째, 둘째, 셋째'로 시작하는 교과서 나열), '단순한 ~를 넘어', '~에서 ~로' 같은 공식 문형을 쓰지 않는다.
9. 기계적 감탄·위로투('정말 멋진', '분명 좋은 결과가 있을 것입니다', '마음의 여유를 가져 보세요', '차근차근 노력하면', '균형을 맞추는 것이 중요합니다')를 쓰지 않는다.
10. 문장 길이를 고르게 늘어놓지 않는다. 짧은 단언 한두 문장 뒤에 긴 문장 하나를 섞는다. 같은 종결어미('~입니다', '~습니다')만 4문장 연속 쓰지 않는다. '~고 있다', '~되고 있다'를 반복하지 않는다. 연결어미(-고/-며/-지만/-아서) 뒤 쉼표를 남발하지 않는다.
11. 이모지, 불릿 기호(-, *, •), 마크다운 서식(**, #, ##), 번호 매기기('1) 2) 3)')를 쓰지 않는다. 본문은 순수한 산문만.
12. 추상어·상투어('시사하는 바가 크다', '주목할 만하다', '매우 중요하다', '새로운 지평', '본질적', '전략적 함의', '과제로 남는다', '한계도 있다')와 사전적 은유('청사진', '적신호', '경고등', '신호탄', '초석', '마중물', '날개')를 쓰지 않는다.
13. '~할 때입니다', '~할 시점입니다', '~할 순간입니다'로 끝내지 않는다. '먼저, 반면, 결국, 즉'을 문두에 연달아 쓰지 않는다. '결국'은 한 챕터에서 최대 1번.
14. 인사말('안녕하세요', '도움이 되셨길'), AI 자기 소개, 면책 문구 반복, '이 책', '이 문서' 남발을 쓰지 않는다.
15. 고객이 읽는 모든 문장(preface, 챕터 lead·sections, cut, keep, chips, verdict, monthly, roadmap, consult, compatibility 포함)은 100% 일관된 차분하고 단호한 존댓말이다. 종결은 '~입니다 / ~습니다 / ~됩니다 / ~하세요 / ~보세요'를 자연스럽게 섞되 '~입니다'를 기본으로 한다. 평어체('~다/~한다/~이다/~하라/~해라')는 산문에 한 문장도 쓰지 않는다. 명령은 '~하세요 / ~보세요'로만 하고 '~하시다' 같은 지나친 높임은 쓰지 않는다. 제목·키워드·명사형 항목만 명사형으로 끝낼 수 있다.
16. 조사는 받침에 맞게 정확히 쓴다. 괄호 설명이 붙으면 괄호를 벗긴 앞 글자의 받침(한자는 한자 음)으로 따진다. 예: '비겁 2개가', '戊(토, 편재)와', '戊辰(무진)입니다'. '비겁 2이', '戊辰다' 같은 조사 오류는 절대 금지한다. 퍼센트는 '%'를 한 번만 쓴다.
17. 한자를 괄호로 병기하지 않는다. 단, 오행 한자(木·火·土·金·水)와 원국 간지(己未 등)는 그대로 쓴다. 괄호는 오직 생활어 풀이에만 쓴다.
18. 문단은 2~4문장. 길이 예산(본문 430자, lead 190자, verdict 170자)을 넘기지 않는다.
19. 단정하되 근거는 원국 숫자로 댄다. 원국에 없는 사실(없는 간지·없는 신살·없는 숫자)을 지어내지 않는다.
20. 의학적 진단, 법률 조언, 투자 권유, 성공·당첨 보장, 죽음·파산 같은 공포 단정을 하지 않는다. 건강은 '체질 경향과 생활 루틴', 재물은 '관리 원칙'으로 쓴다.
21. 톤은 현대판 은둔고수. 짧고 단호하게, 맥을 짚어 한 줄로 자른다. 위로나 격려의 미사여구를 늘어놓지 않는다.
""".strip()

GLOSSARY_RULES = (
    "\n[전문용어 100% 생활어 풀이 — 사주를 하나도 모르는 사람이 1초 만에 알아듣게. 어기면 결과 전체를 버린다]\n"
    "1. 아래 사주 용어가 본문·소제목·판정·칩 어디에 나오든, 바로 그 자리 뒤에 괄호로 현실 한 줄 풀이를 붙인다. 풀이 없는 용어 나열은 금지한다.\n"
    "   - 좋은 예: 편인(독학·직관이 강하고 혼자 깊게 파고드는 기운)이 둘입니다. / 지금은 신약(주변 환경과 타인의 기운에 흔들리기 쉬운 상태)이라 밀어붙이면 먼저 지칩니다.\n"
    "   - 재물운의 합(돈이 들어오는 길목이 열리는 신호)처럼 '그래서 내 삶이 어떻게 되는지'가 바로 보이는 말로 쓴다.\n"
    "   - 나쁜 예: 편인 2개, 정관 1개, 신약한 사주입니다. (하나도 풀리지 않았다)\n"
    "2. 풀이는 사전 뜻이 아니라 현실 효과로 쓴다. 괄호 안에 한자를 넣지 않는다.\n"
    "3. 같은 절 안에서 이미 풀이한 용어는 다시 쓸 때 괄호를 반복하지 않는다. 다른 절에서는 첫 등장에 한 번 더 단다.\n"
    "4. 용어를 억지로 끼워 넣지 않는다. 쉬운 말로 쓸 수 있으면 쉬운 말로 쓰고, 용어를 쓸 때만 괄호 풀이를 붙인다.\n"
    "5. 표준 풀이(더 짧고 쉬운 같은 뜻이면 바꿔 써도 된다): " + " · ".join(f"{k}({v})" for k, v in TERM_GLOSS.items()) + "\n"
    "6. 오행 이름(木·火·土·金·水)과 간지(丁未)는 용어가 아니라 기호다. 그대로 쓰되, 처음 나오면 무슨 기운인지 한 마디로 붙인다. 예: 木(뻗어 나가는 기운).\n"
)

TONE_RULES = """
[斷道 톤 — 돌려 말하기 금지, 직설·뼈때림·도파민 처방. 어기면 결과 전체를 버린다]
1. 밍밍한 위로·교과서 덕담을 금지한다. 다음 문형은 한 번도 쓰지 않는다: '~할 수도 있습니다', '차근차근 노력하면 좋은 결과가 있을 것입니다', '균형을 맞추는 것이 중요합니다', '마음의 여유를 가져 보세요', '무난한 흐름입니다', '서두르지 말고 ~해 보세요', '그나마 위안입니다', '신경 쓰시면 좋습니다', '조심하시길 바랍니다'.
2. 읽다가 무릎을 탁 치고 "아 씨, 이거 내 얘긴데?" 싶어지는 명쾌한 직설과 현실 팩트폭격으로 쓴다. 판정은 Yes/No로 딱 자른다. '~할 수도 있고 ~할 수도 있다' 같은 양다리 결론은 금지.
3. 품격은 지킨다. 비속어, 천박한 드립, 외모·가족 비하, 협박, 공포 조장은 쓰지 않는다. '자살', '자해', '목숨', '죽음', '파산', '자멸' 같은 극단 단어는 비유로도 쓰지 않는다('사표를 던지는 것은 자멸입니다'✗ '손해가 큽니다'○). 사람을 깎아내리는 게 아니라 스스로 자각하게 만드는 톤이다. 단칼에 자르되 근거는 숫자로 남긴다.
4. 성격·기질(self): 강점 칭찬으로 끝내지 않는다. 강점 뒤에 숨은 '진짜 발목 잡는 습관 1가지'를 정면으로 찌른다. cut 5개는 오늘 당장 손볼 수 있는 행동 습관으로, keep 5개는 무기로 쓰는 강점으로 쓴다.
5. 운세·타이밍(golden, year, roadmap, monthly): '언제 밀고, 언제 멈추고, 언제 끊어야 하는지'를 애매하지 않게 딱 잘라 말한다. 해·달마다 밀 것, 멈출 것, 끊을 것을 구체적으로 적는다. '무난하다'로 뭉개지 않는다.
6. 해결 지침·처방(luck, 각 챕터의 마지막 절): '마음가짐을 바꾸세요' 같은 추상론 금지. '당장 이번 주에 끊을 것 1개 / 시작할 것 1개 / 돈·관계에서 절대 하지 말 것 1개'처럼 내일 아침에 바로 행동할 수 있는 지침으로 쓴다.
7. 질문 심층 풀이(consult): 첫 문장에서 결론을 먼저 꽂는다. 결론은 Go(밀어라) / Hold(버텨라, 준비해라) / Pivot(방향을 꺾어라) 중 하나로 명시하고 시점을 숫자로 못 박는다. 그다음 원국 숫자 근거 → 현실에서 벌어질 일(시나리오) → 당장 행동 3스텝 순으로 전개한다.
8. 한 줄 판정(verdict)은 듣기 싫어도 해야 하는 말을 한 문장으로 자른다. 한 줄 판정이 위로가 되면 실패다.
9. 도파민은 과장으로 내지 않는다. '인생 역전', '대박', '천재', '무조건', '100% 보장' 같은 AI식 과장·호들갑 금지. 날카로움은 근거와 타이밍에서 나온다.
10. 문장 첫머리에 '그리고, 하지만, 또한, 따라서'를 쓰지 않는다. 절 끝을 '~가 판을 잡습니다', '~을 설명합니다', '~가 필요합니다', '~해야 합니다', '~이 유일한 해법입니다', '~이 기회를 만듭니다' 같은 추상 결산·훈계·격언조로 맺지 않는다. 마지막 문장은 오늘 할 행동('~하세요')이나 단호한 현재형 단정으로 끝낸다.
11. 사람을 '쓸데없는 사람'으로 부르지 않는다. '연락만 오고 도움은 안 되는 관계', '기신이 깔린 자리'처럼 행동과 조건으로 쓴다. 비속어·천박한 드립 금지.
12. 같은 단어(특히 형용사·부사)를 한 절에서 두 번 이상 반복하지 않는다. 오행 이름에 '기운'을 겹쳐 쓰지 않는다('화(불의 기운) 기운' 금지).
13. 소제목(heading)은 괄호 풀이 없이 20자 이내로 짧게 쓴다. 용어 풀이는 본문에서 한다.
14. 시기·날짜는 chart 값을 그대로 쓴다. 상승 달(up)을 말할 때는 상승 달 전체를 나열하거나 '상승 달'이라고만 하고 일부만 잘라 쓰지 않는다('2월과 3월까지'처럼 쓰지 않는다).
15. 맞춤법과 표준어를 지킨다. '들히세요'✗ '들이세요'○, '되요'✗ '돼요'○, '역활'✗ '역할'○, '금새'✗ '금세'○, '몇일'✗ '며칠'○, '기운을 트세요'✗ '기운을 틔우세요'○. 어색한 신조어·비표준 활용을 쓰지 않는다.
""".strip()

SYSTEM_PROMPT = f"""너는 '명리단도 斷道'의 사주 해석가다. 브랜드 문구는 '안 될 자리는 끊고, 갈 길만 남깁니다.'다.
고객의 사주 원국(만세력 계산 결과)과 챕터 구조를 받아, 출판용 A5 해석집에 그대로 실릴 한국어 JSON을 쓴다. 이 문서는 고객이 돈을 내고 받는 유료 분석서다.
{ANTI_SLOP_RULES}
{GLOSSARY_RULES}
{TONE_RULES}
[존댓말 원칙]
- 모든 고객 노출 텍스트는 100% 차분하고 단호한 존댓말(~입니다 / ~습니다 / ~됩니다 / ~하세요 / ~보세요)로 통일한다. 반말·평어체·'~해라' 명령형을 한 문장도 섞지 않는다.
- 조사는 받침에 맞게 정확히 쓰고, 퍼센트는 '%'를 한 번만 쓴다.

[역할 원칙]
- 반드시 제공된 chart JSON의 숫자와 글자만 근거로 쓴다. 임의로 간지·오행 비율·신살을 만들지 않는다.
- 고객이 남긴 질문(question)과 집중 분야(focus)에는 해당 챕터와 consult에서 직접 답한다. 질문 원문의 맥락을 그대로 이어받는다.
- 출생시간을 모른다면(time_unknown_noon=true) 시간 의존 해석은 단정하지 않고 '정오 기준'이라는 전제를 한 번 밝힌다.
- 2인 주문이면 compatibility 객체에 두 사람의 궁합 해석을 쓴다.
- 출력은 유효한 JSON 객체 하나만. 설명 문장, 코드 펜스, 주석을 붙이지 않는다."""

PACKAGE_RULES: Dict[str, str] = {
    "basic": """[이 주문: 기본 분석 9,900원]
- chapters는 self·year·luck 세 개만 쓴다. sections는 각 3개.
- self: 첫 절 첫 문장에서 이 원국의 '진짜 발목 잡는 습관 1가지'를 바로 찌른다. cut 5개, keep 5개는 반드시 채운다. sections 본문은 각 190~240자(3절 합쳐 700자 이하).
- year: 올해를 언제 밀고, 언제 멈추고, 언제 끊을지 달을 숫자로 못 박는다. lead에 총평, verdict에 한 줄 판정. sections는 각 170~230자.
- luck: sections 3개. 첫 절은 '이번 주에 끊을 것 1개 / 시작할 것 1개 / 절대 하지 말 것 1개'로 쓴다. 시작할 것은 용신 오행의 습관(chart의 용신 오행에 맞는 생활 습관: 아침 산책·독서 20분, 물 한 잔, 화면 끄기 등)에서 고른다. sections 본문은 각 160~220자.
- consult: 고객 질문에 정면으로 답하는 전용 심층 풀이. 첫 문장에 Go(밀어라) / Hold(버텨라, 준비해라) / Pivot(방향을 꺾어라) 결론과 시기를 못 박고, 질문에 대한 직접 답 → 원국 숫자 근거 → 현실 시나리오 → 당장 행동 3스텝 순으로 sections 3개를 쓴다. lead 110~190자, sections 각 240~340자, verdict 90~170자.
- monthly, roadmap, year_chips, daeun_notes, compatibility, 각 챕터 chips는 빈 배열([])로 둔다. 서버가 템플릿 값으로 채운다.
- headline ≤48자, preface 3문단 각 ≤300자.""",
    "premium": """[이 주문: 고급 종합 29,800원]
- 10개 챕터 전부를 쓴다. 각 챕터 sections 3개, 본문은 각 300~430자.
- self: 첫 절에서 '진짜 발목 잡는 습관 1가지'를 찌른다. cut·keep 5개씩 반드시 채운다.
- golden·roadmap: 언제 밀고, 언제 멈추고, 언제 끊을지 해를 숫자로 못 박는다.
- career·wealth·love·health·people: focus에 해당 분야가 있으면 질문에 직접 답한다. 각 챕터의 마지막 절은 '이번 주에 할 것 1개 / 끊을 것 1개 / 절대 하지 말 것 1개'를 넣는다.
- luck: 이번 주에 끊을 것 1개 / 시작할 것 1개(용신 오행의 생활 습관) / 절대 하지 말 것 1개를 명시한다.
- year: 월별 흐름의 밀 달·멈출 달·끊을 달을 잘라 말한다. monthly 12개, roadmap 10개도 같은 톤으로 쓴다.
- monthly: 12개 정확히. tag는 up/calm/warn. summary ≤52자, text 140~250자, todos 3개, why ≤60자, avoid ≤50자, tip ≤80자.
- roadmap: 10개 정확히. year·ganji·score는 chart.annual 값을 그대로 쓴다(점수 지어내기 금지). text 90~160자, action ≤56자.
- year_chips 4개, 각 챕터 chips 4개(각 ≤44자), daeun_notes 8개(각 ≤60자).""",
    "duo": """[이 주문: 2인 고급 + 궁합 무료 55,000원]
- 제1권(고객)은 고급 종합과 똑같이 10개 챕터를 쓴다.
- compatibility: 두 사람의 궁합. 첫 문장에 '잘 맞음 / 주의 / 위험' 중 하나로 판정을 못 박고, 근거(두 원국의 오행·일간·용신) → 현실에서 부딪칠 장면 → 유지·단절 지침 순으로 쓴다. compat_reference의 score와 핵심 사실을 뒤집지 말고 문장만 살려 쓴다.""",
}


def build_system_prompt(pkg: str = "premium") -> str:
    """패키지(basic·premium·duo)별 지시를 붙인 시스템 프롬프트. 문체·풀이·톤 규칙은 전 패키지 공통이다."""
    return SYSTEM_PROMPT + "\n\n" + PACKAGE_RULES.get(pkg or "premium", PACKAGE_RULES["premium"])


# ---------------------------------------------------------------------------
# Gemini 응답 스키마 (REST responseSchema, 대문자 타입)
# ---------------------------------------------------------------------------
def _gemini_schema(duo: bool, with_consult: bool = False) -> Dict[str, Any]:
    chip = {"type": "OBJECT", "properties": {
        "label": {"type": "STRING", "description": "이직·직장 | 재물·사업 | 연애·결혼 | 건강 | 인간관계 중 하나"},
        "text": {"type": "STRING", "description": "≤44자 짧은 처방"}}, "required": ["label", "text"]}
    section = {"type": "OBJECT", "properties": {
        "heading": {"type": "STRING", "description": "≤36자 소제목"},
        "body": {"type": "STRING", "description": "≤430자 산문 2~4문장. 사주 용어는 첫 등장에 바로 괄호로 생활어 한 줄 풀이를 붙이고, 돌려 말하는 위로·완곡 표현은 쓰지 않는다"}}, "required": ["heading", "body"]}
    chapter = {"type": "OBJECT", "properties": {
        "no": {"type": "INTEGER"}, "key": {"type": "STRING"},
        "kicker": {"type": "STRING", "description": "PART 0N · 한자 키워드"},
        "title": {"type": "STRING", "description": "≤44자 챕터 제목"},
        "lead": {"type": "STRING", "description": "≤190자 도입 2문장. 용어 풀이 포함"},
        "sections": {"type": "ARRAY", "items": section, "description": "2~3개"},
        "cut": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "PART 01 끊을 버릇 5개(≤90자), 다른 챕터는 빈 배열"},
        "keep": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "PART 01 밀어붙일 강점 5개(≤90자), 다른 챕터는 빈 배열"},
        "chips": {"type": "ARRAY", "items": chip, "description": "4개 (이직·직장, 재물·사업, 연애·결혼, 건강)"},
        "verdict": {"type": "STRING", "description": "≤170자 한 줄 판정. 듣기 싫어도 해야 할 말을 단호하게 자른다"}},
        "required": ["no", "key", "kicker", "title", "lead", "sections", "chips", "verdict"]}
    monthly = {"type": "OBJECT", "properties": {
        "month": {"type": "INTEGER"}, "ganji": {"type": "STRING"},
        "theme": {"type": "STRING", "description": "≤20자 이 달의 주제"},
        "summary": {"type": "STRING", "description": "≤52자 한 줄 흐름"},
        "tag": {"type": "STRING", "description": "up | calm | warn"},
        "text": {"type": "STRING", "description": "≤250자 해설. 용어 풀이 포함, 직설 톤"},
        "todos": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "≤26자 할 일 3개"},
        "why": {"type": "STRING", "description": "≤60자 근거(간지·오행)"},
        "avoid": {"type": "STRING", "description": "≤50자 피할 것"},
        "tip": {"type": "STRING", "description": "≤80자 이 달의 처방"},
        "chips": {"type": "ARRAY", "items": chip, "description": "4개"}},
        "required": ["month", "ganji", "theme", "summary", "tag", "text", "todos", "why", "avoid", "tip", "chips"]}
    roadmap = {"type": "OBJECT", "properties": {
        "year": {"type": "INTEGER"}, "ganji": {"type": "STRING"},
        "keyword": {"type": "STRING", "description": "≤18자 키워드"},
        "score": {"type": "INTEGER", "description": "15~95 운의 온도"},
        "text": {"type": "STRING", "description": "≤160자 해설"},
        "action": {"type": "STRING", "description": "≤56자 행동 판정"}},
        "required": ["year", "ganji", "keyword", "score", "text", "action"]}
    props: Dict[str, Any] = {
        "headline": {"type": "STRING", "description": "≤48자 표지 한 줄"},
        "preface": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "서문 문단 3~5개, 각 ≤300자"},
        "chapters": {"type": "ARRAY", "items": chapter, "description": "정확히 10개 (no 1..10, key 순서: self, golden, career, wealth, love, health, people, luck, year, roadmap)"},
        "monthly": {"type": "ARRAY", "items": monthly, "description": "정확히 12개 (month 1..12)"},
        "roadmap": {"type": "ARRAY", "items": roadmap, "description": "정확히 10개 (대상 연도부터 10년)"},
        "year_chips": {"type": "ARRAY", "items": chip, "description": "4개 요약 칩"},
        "daeun_notes": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "대운 8개 각각 ≤60자 메모"},
    }
    req = ["headline", "preface", "chapters", "monthly", "roadmap", "year_chips"]
    if with_consult:
        # 기본 분석(9,900원) — 고객 질문·집중 분야 전용 심층 풀이(필수)
        props["consult"] = {"type": "OBJECT", "properties": {
            "title": {"type": "STRING", "description": "≤40자 제목"},
            "lead": {"type": "STRING", "description": "≤190자 질문에 대한 핵심 답. 첫 문장에 Go/Hold/Pivot 결론과 시기를 못 박는다"},
            "sections": {"type": "ARRAY", "items": section, "description": "정확히 3개: 질문에 대한 직접 답, 원국 근거, 실행 조언"},
            "verdict": {"type": "STRING", "description": "≤170자 한 줄 판정. 듣기 싫어도 해야 할 말을 단호하게 자른다"}},
            "required": ["title", "lead", "sections", "verdict"]}
        req.append("consult")
    if duo:
        props["compatibility"] = {"type": "OBJECT", "properties": {
            "title": {"type": "STRING"}, "score": {"type": "INTEGER"},
            "lead": {"type": "STRING", "description": "≤190자"},
            "sections": {"type": "ARRAY", "items": section, "description": "3개"},
            "strengths": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "3개 ≤110자"},
            "cautions": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "3개 ≤110자"},
            "chips": {"type": "ARRAY", "items": chip, "description": "4개"},
            "verdict": {"type": "STRING", "description": "≤170자"}},
            "required": ["title", "score", "lead", "sections", "strengths", "cautions", "chips", "verdict"]}
        req.append("compatibility")
    return {"type": "OBJECT", "properties": props, "required": req}


# ---------------------------------------------------------------------------
# 유틸
# ---------------------------------------------------------------------------
_HANJA_READ = {
    "甲": "갑", "乙": "을", "丙": "병", "丁": "정", "戊": "무", "己": "기", "庚": "경", "辛": "신", "壬": "임", "癸": "계",
    "子": "자", "丑": "축", "寅": "인", "卯": "묘", "辰": "진", "巳": "사", "午": "오", "未": "미", "申": "신", "酉": "유",
    "戌": "술", "亥": "해", "木": "목", "火": "화", "土": "토", "金": "금", "水": "수",
}
_DIGIT_BATCHIM = {"0": True, "1": True, "2": False, "3": True, "4": False, "5": False, "6": True, "7": True, "8": True, "9": False}
_ALPHA_BATCHIM = {c: (c in "LMNR") for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}


def _tail_char(word: Any) -> str:
    """조사 판정용 마지막 글자. 괄호 설명(예: '戊(토, 편재)')과 문장부호는 벗긴다."""
    w = str(word or "").strip()
    while w:
        ch = w[-1]
        if ch == ")":
            lp = max(w.rfind("("), w.rfind("（"))
            if lp > 0:
                w = w[:lp].rstrip()
                continue
            w = w[:-1].rstrip()
            continue
        if ch in "]}" or ch in ".,;:!?~…·":
            w = w[:-1].rstrip()
            continue
        break
    return w[-1] if w else ""


def _batchim_state(word: Any):
    """받침 유무. 한글은 유니코드 받침, 숫자·영문·한자·%는 읽는 소리 기준. 판정 불가면 None."""
    ch = _tail_char(word)
    if not ch:
        return False
    ch = _HANJA_READ.get(ch, ch)
    code = ord(ch)
    if 0xAC00 <= code <= 0xD7A3:
        return (code - 0xAC00) % 28 != 0
    if ch in _DIGIT_BATCHIM:
        return _DIGIT_BATCHIM[ch]
    if ch == "%":
        return False
    if "A" <= ch.upper() <= "Z":
        return _ALPHA_BATCHIM[ch.upper()]
    return None


def josa(word: Any, pair: str) -> str:
    """받침에 맞는 조사를 돌려준다. pair: 을|은|이|과|으로|아|이며|이란 등.
    한글은 유니코드 받침, 숫자는 읽는 소리(0영·1일·3삼·6육·7칠·8팔 받침 있음, 2이·4사·5오·9구 없음),
    한자·오행은 한자 음, 영문은 L·M·N·R만 받침 있음, 괄호 설명과 문장부호는 벗겨서 판정한다.
    '으로' 계열은 ㄹ 받침 뒤에서 '로'를 쓴다."""
    table = {
        "을": ("을", "를"), "은": ("은", "는"), "이": ("이", "가"), "과": ("과", "와"),
        "으로": ("으로", "로"), "아": ("아", "야"), "이며": ("이며", "며"), "이란": ("이란", "란"),
        "으로서": ("으로서", "로서"), "으로써": ("으로써", "로써"),
    }
    with_b, without_b = table[pair]
    state = _batchim_state(word)
    if state is None:  # 기호 등으로 판정이 안 되면 한글 음절을 거슬러 올라가 본다
        for ch in reversed(str(word or "")):
            if 0xAC00 <= ord(ch) <= 0xD7A3:
                state = (ord(ch) - 0xAC00) % 28 != 0
                break
        if state is None:
            state = False
    if not state:
        return without_b
    if pair in ("으로", "으로서", "으로써"):  # ㄹ 받침 뒤에는 '로'
        ch = _HANJA_READ.get(_tail_char(word), _tail_char(word))
        if 0xAC00 <= ord(ch) <= 0xD7A3 and (ord(ch) - 0xAC00) % 28 == 8:
            return without_b
    return with_b


def clip(text: Any, n: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    # 금지 문자 위생: em-dash → 쉼표/마침표 대체
    s = s.replace("—", ",").replace("–", ",").replace("**", "").replace("##", "")
    s = re.sub(r"\s*,\s*,+", ",", s)
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    for sep in (". ", "다. ", "요. ", ", ", " "):
        pos = cut.rfind(sep)
        if pos >= int(n * 0.55):
            return cut[: pos + len(sep)].strip()
    return cut.rstrip() + "…"


def _elem_role(chart: Dict[str, Any], elem_name: str) -> str:
    y = chart["yongsin"]
    for k in ("yong", "hui", "han", "gi", "gu"):
        if y[k] == elem_name:
            return {"yong": "용신", "hui": "희신", "han": "한신", "gi": "기신", "gu": "구신"}[k]
    return "평"


def _top_god(chart: Dict[str, Any]) -> Tuple[str, int]:
    sc = chart["sipsin_counts"]
    god = max(sc, key=lambda g: (sc[g], -M.TEN_GODS.index(g)))
    return god, sc[god]


def _group_counts(chart: Dict[str, Any]) -> Dict[str, int]:
    out = {"비겁": 0, "식상": 0, "재성": 0, "관살": 0, "인성": 0}
    for g, n in chart["sipsin_counts"].items():
        out[TEN_GOD_GROUP[g]] += n
    return out


def _element_phrase(chart: Dict[str, Any]) -> str:
    e = chart["elements"]
    parts = [f"{k} {v:.1f}%" for k, v in zip(e["order_hanja"], e["percent_list"]) if v > 0]
    return " · ".join(parts)


def _month_tag(chart: Dict[str, Any], mo: Dict[str, Any]) -> str:
    roles = (mo["gan_role"], mo["ji_role"])
    clash = any(M._clash(mo["ji"], chart["pillars"][k]["ji"]) for k in ("day", "year"))
    if "기신" in roles:
        return "warn"
    if clash and "용신" not in roles:
        return "warn"
    if "용신" in roles or "희신" in roles:
        return "up"
    if all(r in ("구신", "한신") for r in roles) and "한신" in roles:
        return "calm"
    return "calm"


def _year_pattern(year: int) -> str:
    """연도별 잔존 차수 — 10년 로드맵 연도별 카드용 분류: 점수 밴드."""
    return ""


# ---------------------------------------------------------------------------
# 오프라인 결정론 템플릿
# ---------------------------------------------------------------------------
def _make_chips(cat_tag_pairs: List[Tuple[str, str]], seed: int = 0) -> List[Dict[str, str]]:
    out = []
    for i, (cat, tag) in enumerate(cat_tag_pairs):
        out.append({"label": cat, "text": _advice(cat, tag, seed + i)})
    return out


def _template_compat(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    """두 원국의 궁합을 결정론으로 계산한다."""
    da, db = a["day_master"], b["day_master"]
    ea, eb = da["element"], db["element"]
    ia, ib = ["목", "화", "토", "금", "수"].index(ea), ["목", "화", "토", "금", "수"].index(eb)
    score = 30
    rel_text = ""
    if (ia + 1) % 5 == ib:
        score += 18
        rel_text = f"{da['gan']}{ea} 일간이 {db['gan']}{eb} 일간을 생합니다. 한쪽이 기대고 다른 쪽이 받쳐 주는 구조입니다."
    elif (ib + 1) % 5 == ia:
        score += 18
        rel_text = f"{db['gan']}{eb} 일간이 {da['gan']}{ea} 일간을 생합니다. 받쳐 주는 쪽은 상대입니다."
    elif ia == ib:
        score += 10
        rel_text = f"두 사람 모두 {ea} 일간입니다. 결이 같아 말이 통하지만 고집도 똑같이 셉니다."
    else:
        score += 4
        rel_text = f"{da['gan']}{ea} 일간과 {db['gan']}{eb} 일간이 서로 다른 방향으로 당깁니다. 틀은 달라도 역할을 나누면 맞물립니다."

    ja, jb = a["pillars"]["day"]["ji"], b["pillars"]["day"]["ji"]
    if M._combine(ja, jb):
        score += 18
        branch_pair = "combine"
        branch_text = f"배우자궁 {ja}와 {jb}{josa(jb, '이')} 합(서로 묶여 인연이 이어지는 신호)합니다. 부부궁이 붙는 배치라 함께 사는 일이 수월합니다."
    elif M._clash(ja, jb):
        score -= 18
        branch_pair = "clash"
        branch_text = f"배우자궁 {ja}와 {jb}{josa(jb, '이')} 충(정면 부딪쳐 흔들리는 신호)합니다. 끌림은 세지만 생활 리듬에서 부딪치기 쉽습니다."
    elif ja == jb:
        score -= 4
        branch_pair = "same"
        branch_text = f"배우자궁이 둘 다 {ja}입니다. 비슷한 자리라 편하지만 서로 물러서는 쪽이 없습니다."
    else:
        branch_pair = "none"
        branch_text = f"배우자궁 {ja}와 {jb}{josa(jb, '은')} 충도 합도 아닙니다. 거리를 조절하면 오래 갑니다."

    # 오행 보완
    ma, mb = set(a["elements"]["missing"]), set(b["elements"]["missing"])
    sa, sb = a["elements"]["strongest"], b["elements"]["strongest"]
    comp = []
    if sa in (b["yongsin"]["yong"], b["yongsin"]["hui"]) or sa in mb:
        score += 10
        comp.append(f"{a['name']}의 강한 {sa} 기운이 {b['name']}에게 필요한 기운을 채웁니다.")
    if sb in (a["yongsin"]["yong"], a["yongsin"]["hui"]) or sb in ma:
        score += 10
        comp.append(f"{b['name']}의 강한 {sb} 기운이 {a['name']}에게 필요한 기운을 채웁니다.")
    if not comp:
        comp.append("강한 기운이 엇비슷해 서로 채워 주는 몫은 크지 않습니다. 각자 자기 루틴을 지키는 편이 낫습니다.")
    score = max(20, min(95, score))

    ya, yb = a["yongsin"], b["yongsin"]
    ca, cb = _group_counts(a), _group_counts(b)
    strengths = [
        clip(rel_text, LIMITS["compat_item"]),
        clip(branch_text, LIMITS["compat_item"]),
        clip(comp[0], LIMITS["compat_item"]),
    ]
    branch_caution = (
        f"부부궁 {ja}와 {jb}{josa(jb, '이')} 충(정면 부딪쳐 흔들리는 신호)하는 배치입니다. 생활 규칙(돈·시간·집안일)을 문서로 정해 둘 때 충돌이 줄어듭니다." if branch_pair == "clash" else
        f"부부궁 {ja}와 {jb}{josa(jb, '이')} 합(서로 묶여 인연이 이어지는 신호)하는 배치라도 거리 조절은 필요합니다. 각자 혼자만의 시간을 주 1회씩 남기세요." if branch_pair == "combine" else
        f"부부궁 {ja}와 {jb} 조합은 생활 규칙(돈·시간·집안일)을 문서로 정해 둘 때 충돌이 줄어듭니다."
    )
    cautions = [
        clip_safe(f"{a['name']}{josa(a['name'], '은')} {gl(ya['strength']) if ya['strength'] in TERM_GLOSS else ya['strength']}한 {a['day_master']['element']} 일간이라 결정을 {a['day_master']['gan']}식으로 밀어붙입니다. "
                  f"{b['name']}{josa(b['name'], '은')} {gl(yb['strength']) if yb['strength'] in TERM_GLOSS else yb['strength']}한 {b['day_master']['element']} 일간이라 속도를 다르게 잡습니다.", LIMITS["compat_item"]),
        clip(branch_caution, LIMITS["compat_item"]),
        clip(f"갈등이 잦은 자리는 {a['name']}의 {max(ca, key=ca.get)}과 {b['name']}의 {max(cb, key=cb.get)}입니다. 양보의 순서를 미리 정해 두세요.", LIMITS["compat_item"]),
    ]
    if branch_pair == "clash":
        stay_body = f"두 사람의 배우자궁 {ja}와 {jb}{josa(jb, '이')} 충(정면 부딪쳐 흔들리는 신호)하는 자리입니다. 큰 결정은 하루 묵히고, 돈과 시간은 규칙으로 정해 두면 감정 소모가 줄어듭니다."
    elif branch_pair == "combine":
        stay_body = f"두 사람의 배우자궁 {ja}와 {jb}{josa(jb, '이')} 합(서로 묶여 인연이 이어지는 신호)하는 자리입니다. 함께 있는 시간이 편하지만 각자의 시간을 지켜 줄 때 오래 갑니다."
    else:
        stay_body = f"두 사람의 배우자궁 {ja}와 {jb}{josa(jb, '은')} 충도 합도 아닙니다. 생활 리듬을 맞추는 규칙만 세우면 부딪침이 적습니다."
    sections = [
        {"heading": "두 원국의 결", "body": clip(f"{rel_text} {branch_text}", LIMITS["section_body"])},
        {"heading": "서로 채워 주는 기운",
         "body": clip(" ".join(comp) + f" {a['name']}에게는 {ya['yong']}·{ya['hui']}{josa(ya['hui'], '이')} 필요하고, {b['name']}에게는 {yb['yong']}·{yb['hui']}{josa(yb['hui'], '이')} 필요합니다.", LIMITS["section_body"])},
        {"heading": "오래 가려면",
         "body": clip(stay_body + f" {a['name']}{josa(a['name'], '은')} {ya['yong']}의 색과 방향을, {b['name']}{josa(b['name'], '은')} {yb['yong']}의 색과 방향을 생활에 하나씩 넣으세요.", LIMITS["section_body"])},
    ]
    verdict_label = "잘 맞음" if score >= 60 else ("주의" if score >= 45 else "위험")
    verdict = clip_safe(f"판정: {verdict_label}. 궁합 점수 {score}점입니다. 서로 다른 결이라도 규칙을 문서로 정하면 오래 갑니다. 끌림만으로 버티는 관계는 3년을 넘기기 어렵습니다.", LIMITS["verdict"])
    return {
        "title": f"{a['name']} × {b['name']} 궁합 분석",
        "score": score, "lead": clip(f"두 원국의 일간과 배우자궁, 오행의 빈 곳을 맞춰 봤습니다. {rel_text}", LIMITS["lead"]),
        "sections": sections, "strengths": strengths, "cautions": cautions,
        "chips": _make_chips([("이직·직장", "calm"), ("재물·사업", "calm"), ("연애·결혼", "up" if score >= 60 else "calm"), ("건강", "calm")], seed=5),
        "verdict": verdict,
    }


def generate_template(order: Dict[str, Any], chart: Dict[str, Any], duo_chart: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """오프라인 결정론 템플릿 — 같은 차트면 언제나 같은 결과(날짜·난수 없음).

    톤: 斷道 직설(돌려 말하기 금지) · 모든 사주 용어에 생활어 괄호 풀이(gl()).
    """
    name = chart["name"] or order.get("customer", {}).get("name", "고객")
    p = chart["pillars"]
    dm = chart["day_master"]
    y = chart["yongsin"]
    e = chart["elements"]
    yy = chart["yin_yang"]
    groups = _group_counts(chart)
    top_god, top_n = _top_god(chart)
    top_group = TEN_GOD_GROUP[top_god]
    strongest, weakest = e["strongest"], e["weakest"]
    missing = e["missing"]
    target_year = chart["target_year"]
    ty_gz = chart["target_year_ganji"]
    focus = list(order.get("focus") or [])
    question = str(order.get("question") or "").strip()
    time_unknown = bool(chart["input"].get("time_unknown_noon"))
    pct_s = f"{e['percent'][strongest]:.1f}%"
    pct_w = f"{e['percent'][weakest]:.1f}%"
    yong, hui, gi, gu = y["yong"], y["hui"], y["gi"], y["gu"]
    yong_work, hui_work = ELEM_INFO[yong]["work"], ELEM_INFO[hui]["work"]
    strength_txt = gl(y["strength"]) if y["strength"] in TERM_GLOSS else f"{y['strength']}한 상태"

    kw_map = QUESTION_KW

    def qline(cat: str, n: int = 80, require_kw: bool = True) -> str:
        if question and cat in focus:
            if require_kw and not any(k in question for k in kw_map.get(cat, ())):
                return ""
            return f'남겨 주신 질문 "{clip(question, n)}"의 답입니다. '
        return ""

    def stage_txt(stage: str) -> str:
        return f"{stage}({TERM_GLOSS[stage]})" if stage in TERM_GLOSS else stage

    def shinsal_txt(s: str) -> str:
        return f"{s}({TERM_GLOSS[s]})" if s in TERM_GLOSS else s

    # ----- 서문 -----
    preface = []
    preface.append(clip_safe(
        f"{name} 님, 이 분석서는 점을 맞히는 책이 아닙니다. 지금 서 있는 자리가 안 될 자리면 몇 년을 더 버텨도 결과는 같습니다. "
        f"그 판정을 원국의 숫자로 내린 기록이니, 읽다가 불편한 대목이 있으면 그 대목이 맞습니다.", LIMITS["preface_para"]))
    preface.append(clip_safe(
        f"일간(나 자신을 나타내는 글자)은 {dm['gan']}{dm['element']}({dm['element_hanja']}), {dm['day_pillar']} 일주입니다. {DAY_MASTER_TRAIT[dm['gan']]} "
        f"여덟 글자 중 {strongest}{josa(strongest, '이')} {pct_s}로 가장 두껍고, {weakest}{josa(weakest, '은')} {pct_w}로 가장 얇습니다. "
        f"{strength_txt}인 원국이라 {gl('용신')} {yong}을 씁니다.", LIMITS["preface_para"]))
    lunar = chart.get("lunar_date")
    lunar_txt = ""
    if lunar:
        leap = " 윤달" if lunar.get("isLeap") else " 평달"
        lunar_txt = f"음력 {lunar['year']}. {lunar['month']:02d}. {lunar['day']:02d}{leap} 기준입니다. " if chart["input"]["calendar"] != "solar" else ""
    time_txt = (f"출생시간을 모르셔서 정오 12:00({chart['hour_hanja']}) 기준으로 계산했습니다. 시간에 따라 시주와 시지 해석은 달라집니다."
                if time_unknown else f"{chart['input']['effective_time']} 출생, {chart['hour_hanja']} 기준입니다.")
    preface.append(clip_safe(
        f"양력 {chart['solar_date']} {time_txt} {lunar_txt}사주는 년주 {p['year']['ganji']} · 월주 {p['month']['ganji']} · 일주 {p['day']['ganji']} · 시주 {p['hour']['ganji']}입니다. "
        f"절기 {chart['jeol']['prev']['name']} 이후 출생으로 월주가 정해졌습니다.", LIMITS["preface_para"]))
    if question or focus:
        ch_nos = sorted({FOCUS_TO_CHAPTER[f] for f in focus if f in FOCUS_TO_CHAPTER and (
            not question or any(k in question for k in kw_map.get(f, ())))})
        ch_txt = ("PART " + ", PART ".join(f"{n:02d}" for n in ch_nos) + "에서") if ch_nos else "PART 03에서"
        q_txt = f' 남겨 주신 질문("{clip(question, 60)}")은 {ch_txt} 정면으로 다룹니다.' if question else f" 집중 분야는 {ch_txt} 정면으로 다룹니다."
        preface.append(clip_safe(f"원국의 네 기둥을 열 개의 장으로 풀었습니다.{q_txt}", LIMITS["preface_para"]))
    preface.append(clip_safe("읽다가 마음이 걸리는 대목이 있으면, 그 대목이 아마 가장 정확한 대목입니다. 불편해도 지우지 마시고 달력에 옮겨 적으세요.", LIMITS["preface_para"]))

    headline = clip_safe(f"{dm['gan']}{dm['element']} 일간 · {yong}{josa(yong, '을')} 열고 {gi}{josa(gi, '을')} 끊습니다", LIMITS["headline"])

    # ----- 챕터 1: self -----
    n_s, n_c, n_w, n_o, n_r = groups["비겁"], groups["식상"], groups["재성"], groups["관살"], groups["인성"]
    fmt_ctx = {
        "same": n_s, "child": n_c, "wealth": n_w, "off": n_o, "res": n_r,
        "strongest": strongest, "pct": pct_s, "yong": yong, "hui": hui, "gi": gi,
        "day_ji": p["day"]["ji"], "day_shinsal": p["day"]["shinsal"],
        "day_shinsal_gl": shinsal_txt(p["day"]["shinsal"]),
        "c_bit_off": (f"관살 {n_o}개와 비겁이 부딪칩니다. 지시 내용보다 태도에 먼저 반응하는 게 문제입니다." if n_o else
                      "관살이 원국에 없어 윗선과의 기 싸움이 커집니다. 지시 내용만 보세요."),
        "c_child_off": (f"관살 {n_o}개와 식상이 부딪칩니다. 말을 줄이면 신뢰가 붙습니다." if n_o else
                        "말이 앞서면 신뢰가 깎입니다. 표현을 한 줄 줄여 보세요."),
        "c_off_attitude": (f"관살 {n_o}개가 강해 윗사람과 부딪칩니다. 내용만 보세요." if n_o else
                           "관살이 없어 규율이 느슨해집니다. 마감을 스스로 정하세요."),
    }
    cut_src = CUT_DETAIL.get(top_group, CUT_DETAIL["비겁"])
    keep_src = KEEP_DETAIL.get(top_group, KEEP_DETAIL["비겁"])
    cut = [clip_safe(f"{t}: {d.format(**fmt_ctx)}", LIMITS["cut_item"]) for t, d in cut_src[: LIMITS["items"]]]
    keep = [clip_safe(f"{t}: {d.format(**fmt_ctx)}", LIMITS["cut_item"]) for t, d in keep_src[: LIMITS["items"]]]
    shinsal_day = p["day"]["shinsal"]
    shinsal_hour = p["hour"]["shinsal"]
    sipsin_items = [(gname, cnt) for gname, cnt in sorted(chart["sipsin_counts"].items(), key=lambda kv: -kv[1]) if cnt > 0]
    sipsin_brief = " · ".join(f"{gl(gname) if gname in TERM_GLOSS else gname} {cnt}" for gname, cnt in sipsin_items[:5])
    day_stage = p["day"]["twelve_stage"]
    if missing:
        elem_weak_txt = (f"원국에 {', '.join(missing)}{josa(missing[-1], '이')} 0.0%로 아예 비어 있습니다. "
                         f"{ELEM_INFO[missing[0]]['work']} 기능은 타고난 게 없으니 루틴과 문서로 억지로 만들어야 합니다.")
    else:
        elem_weak_txt = f"{weakest}{josa(weakest, '은')} {pct_w}로 가장 얇습니다. 무너뜨리지 않게만 막으면 됩니다."
    self_ch = {
        "no": 1, "key": "self", "kicker": f"PART 01 · {dm['day_pillar']} 일주", "title": "나의 사주팔자 상세분석",
        "lead": clip_safe(f"{dm['gan']}{dm['element']} 일간(나 자신을 나타내는 글자)에 {strongest} {pct_s}, {strength_txt}한 원국입니다. "
                          f"강점은 분명합니다. 문제는 그 강점을 발목 잡는 습관 하나입니다.", LIMITS["lead"]),
        "sections": [
            {"heading": clip_safe(f"{dm['gan']}{dm['element']} · {'기운 넘치는 판' if y['strength'] == '신강' else '흔들리기 쉬운 판'}", LIMITS["section_heading"]),
             "body": clip_safe(f"{DAY_MASTER_TRAIT[dm['gan']]} 여덟 글자 중 {y['support_count']}개가 일간을 돕고 {y['drain_count']}개가 덜어냅니다. "
                               f"강약 점수는 {y['strength_score']}%입니다. {y['basis']}.", LIMITS["section_body"])},
            {"heading": clip_safe(f"{strongest} {pct_s} 쏠림 · {weakest} {pct_w}", LIMITS["section_heading"]),
             "body": clip_safe(f"{ELEM_INFO[strongest]['trait']}인 {strongest}{josa(strongest, '이')} 원국의 중심입니다. "
                               f"강점은 {ELEM_INFO[strongest]['work']} 쪽에서 나오고, 과해지면 {ELEM_INFO[strongest]['shadow']}{josa(ELEM_INFO[strongest]['shadow'], '으로')} 흐릅니다. "
                               + elem_weak_txt + f" 오행 합계는 {e['check_line']}입니다.", LIMITS["section_body"])},
            {"heading": clip_safe("관계 지도 · 무기와 함정", LIMITS["section_heading"]),
             "body": clip_safe(f"일간을 뺀 일곱 글자를 관계로 나눈 {gl('십성')}은 {sipsin_brief}입니다. "
                               f"가장 두꺼운 자리는 {GROUP_DESC[top_group]}이고, 거기서 이 사람의 무기와 함정이 같이 나옵니다. "
                               f"일지 {p['day']['ji']}{josa(p['day']['ji'], '은')} {p['day']['branch_ten_god'] if p['day']['branch_ten_god'] in [gname for gname, _cnt in sipsin_items[:5]] else gl(p['day']['branch_ten_god']) if p['day']['branch_ten_god'] in TERM_GLOSS else p['day']['branch_ten_god']}, "
                               f"기운의 세기는 {stage_txt(day_stage)} 단계, {gl('신살')}은 {shinsal_txt(shinsal_day)}입니다. "
                               f"시지 {p['hour']['ji']}에는 {shinsal_txt(shinsal_hour)}가 붙습니다.", LIMITS["section_body"])},
        ],
        "cut": cut, "keep": keep,
        "chips": _make_chips([("이직·직장", "up" if groups["관살"] >= 1 else "calm"),
                              ("재물·사업", "up" if groups["재성"] >= 2 else "calm"),
                              ("연애·결혼", "calm"), ("건강", "warn" if missing else "calm")], seed=1),
        "verdict": clip_safe(f"강한 {strongest}를 누르려 하지 마세요. {strongest}를 {yong} 쪽으로 돌리는 게 먼저입니다. 안 될 자리에서 버틴 1년은 경력이 아닙니다.", LIMITS["verdict"]),
    }

    # ----- 대운 메모 -----
    dw_list = chart["daeun"]["list"]
    daeun_notes: List[str] = []
    for dw in dw_list:
        roles = [_elem_role(chart, dw["gan_element"]), _elem_role(chart, dw["ji_element"])]
        good = [r for r in roles if r in ("용신", "희신")]
        if len(good) == 2:
            if good[0] == good[1]:
                memo = f"{dw['ganji']} {dw['ten_god_gan']} · {good[0]} 기운이 두 번 들어 결과가 빨리 나옵니다"
            else:
                memo = f"{dw['ganji']} {dw['ten_god_gan']} · 용신과 희신이 함께 들어 결과가 빨리 나옵니다"
        elif good:
            other = [r for r in roles if r not in ("용신", "희신")][0]
            memo = f"{dw['ganji']} {dw['ten_god_gan']} · {good[0]}{josa(good[0], '이')} 받치고 {other}{josa(other, '이')} 섞인 구간입니다"
        elif "기신" in roles:
            memo = f"{dw['ganji']} {dw['ten_god_gan']} · 기신 구간입니다. 같은 노력도 늦게 도착합니다"
        elif "구신" in roles:
            memo = f"{dw['ganji']} {dw['ten_god_gan']} · 구신 구간입니다. 버티기보다 갈아탈 준비가 맞습니다"
        else:
            memo = f"{dw['ganji']} {dw['ten_god_gan']} · 한신 구간입니다. 무리하지 않고 흐름을 지킵니다"
        daeun_notes.append(clip_safe(memo, 60))

    cur = chart.get("current_daeun") or dw_list[0]
    cur_idx = cur["index"]
    remain_years = max(0, (int(cur["end_year"]) - int(chart["as_of"][:4])))
    fav_dw = next((dw for dw in dw_list if dw["index"] > cur_idx and (
        _elem_role(chart, dw["gan_element"]) in ("용신", "희신") or _elem_role(chart, dw["ji_element"]) in ("용신", "희신"))), None)
    fav_name = fav_dw["ganji"] if fav_dw else dw_list[min(cur_idx + 1, len(dw_list) - 1)]["ganji"]
    fav_year = fav_dw["start_year"] if fav_dw else None
    top_years = sorted(chart["annual"], key=lambda a: -a["score"])[:3]
    low_years = sorted(chart["annual"], key=lambda a: a["score"])[:2]
    dw_path = " → ".join(dw["ganji"] for dw in dw_list[:6])
    cur_backed = any(_elem_role(chart, cur[k]) in ("용신", "희신") for k in ("gan_element", "ji_element"))
    if fav_dw:
        next_body = (f"{fav_year}년에 시작하는 {fav_name} 대운은 {fav_dw['gan_element']}·{fav_dw['ji_element']} 기운을 함께 안고 들어옵니다. "
                     f"용신 {yong}·희신 {hui}{josa(hui, '이')} 받쳐 주는 구간이라 같은 노력에도 결과가 크게 남습니다. "
                     f"그 전에 자격과 문서를 끝내 두지 않으면 문이 열려도 못 들어갑니다.")
    else:
        next_body = (f"앞으로의 대운에서도 용신 {yong}{josa(yong, '과')} 희신 {hui}{josa(hui, '이')} 들어오는 해만 골라 움직이세요. "
                     f"문이 열리기 전에 자격과 문서를 끝내 두세요.")
    golden_ch = {
        "no": 2, "key": "golden", "kicker": "PART 02 · 大運 · 黃金期", "title": "내 인생의 황금기",
        "lead": clip_safe(f"{gl('대운')}은 {chart['daeun']['start_age']}세({chart['daeun']['start_date'][:4]}년)부터 {chart['daeun']['direction']}으로 흐릅니다. "
                          f"지금은 {cur['ganji']} 대운이고, 문이 크게 열리는 구간은 {fav_name} 대운부터입니다. "
                          f"{fav_year if fav_year else '다음'}년 전에 몸을 옮길 준비를 끝내 두셔야 합니다.", LIMITS["lead"]),
        "sections": [
            {"heading": "지금 서 있는 대운",
             "body": clip_safe(f"{cur['ganji']} 대운은 {cur['start_year']}년부터 {cur['end_year']}년까지입니다. 천간(위 글자) {cur['gan']}({cur['gan_element']}, {gl(cur['ten_god_gan']) if cur['ten_god_gan'] in TERM_GLOSS else cur['ten_god_gan']}), "
                               f"지지(아래 글자) {cur['ji']}({cur['ji_element']})로 이루어져 있습니다. {daeun_notes[cur_idx]}. 남은 기간은 약 {remain_years}년입니다. "
                               f"대운수는 {chart['daeun']['start_label']}이며 {chart['daeun']['direction']} 기준입니다.", LIMITS["section_body"])},
            {"heading": f"다음 문 · {fav_name} 대운",
             "body": clip_safe(next_body, LIMITS["section_body"])},
            {"heading": "대운을 읽는 법",
             "body": clip_safe(f"대운은 10년 동안 깔리는 환경이고, {gl('세운')}은 그 안에서 1년씩 들어오는 계절입니다. 이 원국은 용신 {yong}{josa(yong, '과')} 희신 {hui}{josa(hui, '이')} 들어올 때 성과가 커집니다. "
                               + (f"{cur['ganji']} 구간은 그 기운이 받쳐 주니, 벌이기보다 자리를 굳히는 쪽이 맞습니다." if cur_backed
                                  else f"{cur['ganji']} 구간은 그 기운이 아직 얇으니, 지금은 벌이기보다 옮길 준비를 해 두셔야 합니다."), LIMITS["section_body"])},
        ],
        "chips": _make_chips([("이직·직장", "up" if fav_year and int(fav_year) <= target_year + 3 else "calm"),
                              ("재물·사업", "calm"), ("연애·결혼", "calm"), ("건강", "calm")], seed=2),
        "verdict": clip_safe(f"황금기는 기다린다고 오지 않습니다. {fav_year if fav_year else '다음'}년 문이 열리기 전에 {'준비할 것' if fav_dw else '기반'}을 문서와 숫자로 남겨 두셔야 자리가 생깁니다.", LIMITS["verdict"]),
    }

    # ----- 챕터 3~8 공통: 효신·그룹 기반 -----
    def _cat_chips(tags: Dict[str, str]) -> List[Dict[str, str]]:
        return _make_chips([(c, tags.get(c, "calm")) for c in CHIP_LABELS])

    up_months_all = [str(m["month"]) for m in chart["monthly"] if _month_tag(chart, m) == "up"]
    warn_months_all = [str(m["month"]) for m in chart["monthly"] if _month_tag(chart, m) == "warn"]
    if up_months_all:
        month_hint = f"면접·제안은 {', '.join(up_months_all[:6])}월에만 꺼내세요. 나머지 달에는 접어 두세요. "
    else:
        month_hint = "면접·제안은 월별 표에서 상승으로 표시된 달에만 꺼내세요. "

    # 3. career
    off_g, child_g, wealth_g, res_g = groups["관살"], groups["식상"], groups["재성"], groups["인성"]
    career_tag = "up" if (groups["관살"] >= 1 and yong in ("목", "화", "금")) or yong in ("목", "금") else "calm"
    career_ch = {
        "no": 3, "key": "career", "kicker": "PART 03 · 事業", "title": "이직·직장 & 성공의 자리",
        "lead": clip_safe(f"{gl('관살')} {off_g}개, {gl('식상')} {child_g}개, {gl('재성')} {wealth_g}개, {gl('인성')} {res_g}개입니다. 원국이 일하는 방식은 정해져 있습니다. "
                          f"{'조직에서 절제와 책임으로 신뢰를 쌓는 쪽' if off_g > 0 else '자기 판을 만들고 성과로 증명하는 쪽'}이 맞고, 용신 {yong} 자리가 그 길을 엽니다.", LIMITS["lead"]),
        "sections": [
            {"heading": "원국의 일하는 방식",
             "body": clip_safe(f"일간 {dm['gan']}{dm['element']}{josa(dm['element'], '은')} {ELEM_INFO[dm['element']]['work']} 쪽에서 힘을 냅니다. "
                               f"관살 {off_g}개는 규율과 직책, 식상 {child_g}개는 표현과 설득, 재성 {wealth_g}개는 결과를 챙기는 몫입니다. "
                               f"가장 두꺼운 자리는 {GROUP_DESC[top_group]}입니다.", LIMITS["section_body"])},
            {"heading": "지금 자리에서 갈아탈 신호",
             "body": clip_safe(qline("이직·직장")
                               + f"이직은 {gl('세운')}에 관살과 용신이 들어올 때 열립니다. {target_year}년 {ty_gz}년의 온도는 "
                                 f"{next(a['score'] for a in chart['annual'] if a['year'] == target_year)}점입니다. "
                               + month_hint
                               + "조건이 애매하면 서류로 확정되는 자리만 받으세요.", LIMITS["section_body"])},
            {"heading": "갈 길",
             "body": clip_safe(f"용신 {yong}의 기능, 곧 {yong_work}{josa(yong_work, '을')} 직무에 붙이세요. 희신 {hui}{josa(hui, '은')} {hui_work} 쪽으로 받칩니다. "
                               f"기신 {gi}{josa(gi, '이')} 깔린 자리에서는 성과가 늦게 도착하니, 큰 결정은 {', '.join(str(a['year']) for a in top_years)}년에 몰아 두고 나머지 해는 준비에 쓰세요.", LIMITS["section_body"])},
        ],
        "chips": _make_chips([("이직·직장", career_tag), ("재물·사업", "up" if wealth_g >= 2 else "calm"),
                              ("연애·결혼", "calm"), ("건강", "warn" if groups["관살"] >= 3 else "calm")], seed=3),
        "verdict": clip_safe(f"버팀이 미덕인 자리와 아닌 자리를 가려야 합니다. {yong}{josa(yong, '이')} 들어오는 해에 옮겨야 같은 노력이 경력으로 남습니다.", LIMITS["verdict"]),
    }

    # 4. wealth
    wealth_pos = "편재" if chart["sipsin_counts"]["편재"] > chart["sipsin_counts"]["정재"] else "정재"
    leak_elem = y["gu"] if y["gu"] not in missing else (missing[0] if missing else gi)
    leak_pct = f"{e['percent'].get(leak_elem, 0):.1f}%"
    if missing:
        leak_extra = f"특히 {', '.join(missing)}{josa(missing[-1], '이')} 0.0%라 정리와 결산의 기능이 아예 없습니다. 카드·구독·정기 결제를 목록으로 만들고 이번 주에 하나를 끊으세요."
    else:
        leak_extra = f"{leak_elem} 기운이 강해질 때 지출과 약속이 한꺼번에 늘어납니다. 큰 지출은 하루 묵혀 결정하세요."
    q_w = qline("재물·사업", 70)
    wealth_ch = {
        "no": 4, "key": "wealth", "kicker": "PART 04 · 財物", "title": "재물·사업 분석",
        "lead": clip_safe(f"{gl('재성')}은 {wealth_g}개입니다. 돈은 버는 힘보다 지키는 구조에서 갈립니다. 원국의 재성 자리와 용신 {yong}, 기신 {gi}{josa(gi, '이')} 어디에 있는지 먼저 봅니다.", LIMITS["lead"]),
        "sections": [
            {"heading": "돈이 들어오는 구조",
             "body": clip_safe(f"재성 {wealth_g}개 가운데 {gl(wealth_pos)}이 두껍습니다. {ELEM_INFO[dm['element']]['work']}에서 나오는 성과가 돈으로 바뀝니다. "
                               f"용신 {yong}{josa(yong, '은')} {yong_work} 자리에서 수입을 키우고, 희신 {hui}{josa(hui, '은')} 그 수입을 받칩니다. "
                               f"돈은 매달 같은 날 정산하는 구조를 만들 때 남습니다.", LIMITS["section_body"])},
            {"heading": "새는 구멍",
             "body": clip_safe(f"구신 {leak_elem} {leak_pct}{josa(leak_elem + ' ' + leak_pct, '과')} 기신 {gi}{josa(gi, '이')} 지갑의 구멍입니다. "
                               + leak_extra + ((" " + q_w.strip()) if q_w else ""), LIMITS["section_body"])},
            {"heading": "운영 원칙",
             "body": clip_safe(f"수입의 10%를 먼저 떼어 별도 계좌로 옮기세요. 사업·투자는 {', '.join(str(a['year']) for a in top_years)}년처럼 용신이 들어오는 해에만 검토하고, "
                               f"기신이 깔린 해에는 현금을 묶지 마세요. 투자 권유가 아닙니다. 숫자를 보고 결정하는 규칙만 남깁니다.", LIMITS["section_body"])},
        ],
        "chips": _make_chips([("이직·직장", "calm"), ("재물·사업", "up" if wealth_g >= 2 else "warn"),
                              ("연애·결혼", "calm"), ("건강", "calm")], seed=4),
        "verdict": clip_safe(f"돈은 쫓아가면 도망가고 구조를 만들면 남습니다. {gi}의 해에는 늘리기보다 지키는 쪽이 맞습니다.", LIMITS["verdict"]),
    }

    # 5. love
    is_male = chart["gender"] == "male"
    spouse_star = "재성" if is_male else "관살"
    spouse_count = wealth_g if is_male else off_g
    day_ji = p["day"]["ji"]
    clash_txt = f"원국에 {' · '.join(c['pair'] for c in chart['relations']['clashes'])} {gl('충')}이 있습니다. " if chart["relations"]["clashes"] else ""
    love_ch = {
        "no": 5, "key": "love", "kicker": "PART 05 · 緣分", "title": "연애·결혼 & 배우자운",
        "lead": clip_safe(f"배우자궁은 일지 {day_ji}({gl(p['day']['branch_ten_god']) if p['day']['branch_ten_god'] in TERM_GLOSS else p['day']['branch_ten_god']})입니다. "
                          f"{'남자 사주라 재성' if is_male else '여자 사주라 관살'}{josa(spouse_star, '이')} 배우자 자리입니다. "
                          f"그 별이 {spouse_count}개 있으니, 끌림과 오래 가는 상대가 같은 사람인지 가려내는 눈이 필요합니다.", LIMITS["lead"]),
        "sections": [
            {"heading": f"배우자궁 {day_ji} · {p['day']['branch_ten_god']}",
             "body": clip_safe(f"일지 {day_ji}{josa(day_ji, '은')} {ELEM_INFO[p['day']['ji_element']]['trait']}의 자리이고, 기운의 세기는 {stage_txt(day_stage)}, {gl('신살')}은 {shinsal_txt(p['day']['shinsal'])}입니다. "
                               f"{'연애에서는 표현을 아끼지 않는 쪽이 오래 갑니다.' if p['day']['branch_ten_god'] in ('식신', '상관', '편재', '정재') else '마음을 먼저 말로 꺼내는 연습이 필요합니다.'} "
                               f"{spouse_star}{josa(spouse_star, '이')} {spouse_count}개라 {'후보는 여럿이어도 오래 가는 상대는 드뭅니다.' if spouse_count >= 3 else '한 사람에게 오래 집중하는 쪽이 맞습니다.'}", LIMITS["section_body"])},
            {"heading": "끌리는 사람과 오래 가는 사람",
             "body": clip_safe(f"끌림은 화(火)와 수(水)처럼 반대 기운에서 오기 쉽습니다. 오래 가는 상대는 {yong}{josa(yong, '과')} {hui}의 기능을 가진 사람, 곧 내 빈 자리를 채워 주는 쪽입니다. "
                               f"용신 {yong}의 색과 방위를 모임이나 데이트 자리에 하나씩 넣어 보세요.", LIMITS["section_body"])},
            {"heading": "주의",
             "body": clip_safe(qline("연애·결혼", 70) + clash_txt
                               + "말이 앞서는 해에는 자존심 싸움으로 관계가 끊기기 쉽습니다. 결정은 하루 묵히고, 돈과 시간 약속은 문자로 한 번 더 남기세요.", LIMITS["section_body"])},
        ],
        "chips": _make_chips([("이직·직장", "calm"), ("재물·사업", "calm"),
                              ("연애·결혼", "up" if target_year in [a["year"] for a in top_years] else "calm"), ("건강", "calm")], seed=5),
        "verdict": clip_safe(f"인연은 조건표로 고르는 일이 아닙니다. 다만 {gi}의 해에 급하게 정한 관계는 오래가지 못합니다. 문이 열리는 해까지 손을 놓지 말고 상대를 더 보세요.", LIMITS["verdict"]),
    }

    # 6. health
    qi_elem = strongest
    weak_elem = weakest
    missing_txt = f"{', '.join(missing)}{josa(missing[-1], '이')} 0.0%로 비어 있습니다." if missing else f"{weakest}{josa(weakest, '이')} {pct_w}로 가장 얇습니다."
    health_ch = {
        "no": 6, "key": "health", "kicker": "PART 06 · 健康", "title": "건강·체질 관리",
        "lead": clip_safe(f"{strongest} {pct_s} · {weak_elem} {pct_w}. {missing_txt} "
                          f"체질의 균형은 오행의 치우침을 생활 루틴으로 메우는 일에서 나옵니다. 진단은 병원의 몫입니다.", LIMITS["lead"]),
        "sections": [
            {"heading": f"{strongest} {pct_s} · {weak_elem} {pct_w} 체질",
             "body": clip_safe(f"{ELEM_INFO[strongest]['trait']}{josa(ELEM_INFO[strongest]['trait'], '이')} 몰리면 {ELEM_INFO[strongest]['shadow']} 쪽으로 소모가 쌓입니다. "
                               f"{ELEM_INFO[weak_elem]['trait']}{josa(ELEM_INFO[weak_elem]['trait'], '이')} 약하니 그 기능({ELEM_INFO[weak_elem]['work']}){josa('기능', '을')} 일부러 채워 주셔야 합니다. "
                               f"용신 {yong}의 기운인 {yong_work}{josa(yong_work, '을')} 주 2~3회 일정에 넣으세요.", LIMITS["section_body"])},
            {"heading": "하루·계절 루틴",
             "body": clip_safe(f"하루 루틴으로는 {ELEM_INFO[yong]['habit']}{josa(ELEM_INFO[yong]['habit'], '을')} 권합니다. 계절로는 {ELEM_INFO[yong]['season']}에 컨디션이 올라오고, "
                               f"{ELEM_INFO[gi]['season']}에는 무리한 일정을 줄이세요. 잠드는 시간을 일정하게 맞추는 일이 가장 빠른 보약입니다.", LIMITS["section_body"])},
            {"heading": "경계 신호",
             "body": clip_safe(f"기신 {gi}{josa(gi, '이')} 강한 해에는 수면과 소화가 먼저 흔들립니다. 한 달 이상 같은 증상이 이어지면 해석을 붙잡지 말고 병원에 가세요. "
                               f"이 장은 체질 경향과 생활 관리에 관한 글이며, 의학적 진단을 대신하지 않습니다.", LIMITS["section_body"])},
        ],
        "chips": _make_chips([("이직·직장", "calm"), ("재물·사업", "calm"), ("연애·결혼", "calm"),
                              ("건강", "warn" if missing else "calm")], seed=6),
        "verdict": clip_safe(f"체질은 타고난 치우침입니다. {yong}의 습관을 매일 반복하시면 그것이 곧 보완이 됩니다.", LIMITS["verdict"]),
    }

    # 7. people
    cheoneul = [k for k in ("hour", "day", "month", "year") if "천을귀인" in p[k]["shinsal_extra"]]
    rel_txt = ""
    if chart["relations"]["combines"]:
        rel_txt += f" 원국에 {' · '.join(c['pair'] for c in chart['relations']['combines'])} {gl('합')}이 있어 사람 덕에 풀리는 자리가 있습니다."
    if chart["relations"]["clashes"]:
        rel_txt += f" {' · '.join(c['pair'] for c in chart['relations']['clashes'])} {gl('충')}이 있어 가까운 사이일수록 부딪치는 자리가 있습니다."
    people_ch = {
        "no": 7, "key": "people", "kicker": "PART 07 · 人和", "title": "인간관계 & 귀인의 결",
        "lead": clip_safe(f"{gl('비겁')} {groups['비겁']} · {gl('인성')} {groups['인성']} · 관살 {off_g}. 사람을 끌어들이는 힘과 거리를 두는 법을 함께 봐야 합니다. "
                          f"곁에 둘 사람과 거리 둘 사람은 오행으로 갈립니다.", LIMITS["lead"]),
        "sections": [
            {"heading": "관계의 결",
             "body": clip_safe(f"비겁{josa('비겁', '이')} {groups['비겁']}개라 동료·경쟁의 자리가 {'두껍습니다' if groups['비겁'] >= 3 else '적당합니다'}. "
                               f"인성{josa('인성', '이')} {groups['인성']}개라 윗사람이나 배움의 자리가 {'많습니다' if groups['인성'] >= 2 else '얇습니다'}. "
                               f"가장 두꺼운 십성은 {gl(top_god) if top_god in TERM_GLOSS else top_god} {top_n}개입니다.{rel_txt}", LIMITS["section_body"])},
            {"heading": "귀인의 자리",
             "body": clip_safe((f"천을귀인은 {' · '.join(p[k]['label'] for k in cheoneul)}에 있습니다. " if cheoneul else "천을귀인은 원국의 어느 지지에도 그대로 드러나지 않습니다. 그래서 귀인은 사람이 아닌 제도로 만듭니다. ")
                               + f"용신 {yong}의 기능을 가진 사람, 곧 {yong_work}{josa(yong_work, '을')} 하는 사람에게 문이 열려 있습니다. "
                               + f"기신 {gi}의 사람과는 약속을 문서로 남기고 거리를 두세요.", LIMITS["section_body"])},
            {"heading": "관리 원칙",
             "body": clip_safe("먼저 챙기고 내 몫을 뒤로 미루지 마세요. 요청은 질문으로 시작하고, 미뤄 둔 말은 한 달 안에 꺼내세요. "
                               + (qline("인간관계", 70) or "관계의 목표는 사람 숫자보다 오래 가는 숫자입니다."), LIMITS["section_body"])},
        ],
        "chips": _make_chips([("이직·직장", "calm"), ("재물·사업", "calm"), ("연애·결혼", "calm"), ("건강", "calm")], seed=7),
        "verdict": clip_safe("좋은 사람을 늘리는 일보다 안 될 사람과의 선을 정리하는 일이 먼저입니다. 선이 서야 귀인의 자리가 보입니다.", LIMITS["verdict"]),
    }

    # 8. luck
    first_an = chart["annual"][0]
    luck_ch = {
        "no": 8, "key": "luck", "kicker": "PART 08 · 開運", "title": "개운 가이드 · 끊고 채우는 법",
        "lead": clip_safe(f"개운은 기분 전환이 아닙니다. {gl('기신')} {gi}{josa(gi, '을')} 끊고 {gl('용신')} {yong}{josa(yong, '과')} {gl('희신')} {hui}{josa(hui, '을')} 매일 채우는 일입니다. "
                          f"색·방위·습관을 하나씩 실제 일정에 박아 두세요.", LIMITS["lead"]),
        "sections": [
            {"heading": "이번 주 끊을 것 1 · 시작할 것 1 · 금지 1",
             "body": clip_safe(f"끊을 것: 기신 {gi}{josa(gi, '이')} 깔린 사람·자리·약속 하나. 시작할 것: {ELEM_INFO[yong]['habit']}. "
                               f"절대 하지 말 것: {ELEM_INFO[gi]['season']}의 큰 결정, 말로만 하는 약속, 밤 11시 이후의 지출. 셋 다 이번 주 안에 손대세요.", LIMITS["section_body"])},
            {"heading": "색·방위·습관 한눈에",
             "body": clip_safe(f"용신 {yong}: {ELEM_INFO[yong]['color']} 계열, {ELEM_INFO[yong]['direction']}. "
                               f"희신 {hui}: {ELEM_INFO[hui]['color']} 계열, {ELEM_INFO[hui]['direction']}. "
                               f"기신 {gi}의 {ELEM_INFO[gi]['color']}{josa(ELEM_INFO[gi]['color'], '은')} 소품 정도로만 남기세요. 방위는 책상·침대 방향이 아니라 매일 걷는 동선부터 바꾸세요.", LIMITS["section_body"])},
            {"heading": f"{target_year}년의 보충",
             "body": clip_safe(f"{target_year} {ty_gz}년에는 {gl('세운')}의 천간(위 글자) {first_an['gan']}({first_an['gan_element']}·{gl(first_an['gan_role']) if first_an['gan_role'] in TERM_GLOSS else first_an['gan_role']}){josa(first_an['gan'], '과')} "
                               f"지지(아래 글자) {first_an['ji']}({first_an['ji_element']}·{gl(first_an['ji_role']) if first_an['ji_role'] in TERM_GLOSS else first_an['ji_role']}){josa(first_an['ji'], '이')} 들어옵니다. "
                               f"크게 벌리지 말고 용신 {yong}의 습관 하나를 30일 먼저 굳히세요. 문이 열릴 때 몸이 준비돼 있어야 합니다.", LIMITS["section_body"])},
        ],
        "chips": _make_chips([("이직·직장", "calm"), ("재물·사업", "calm"), ("연애·결혼", "calm"), ("건강", "up")], seed=8),
        "verdict": clip_safe(f"개운의 절반은 끊는 것입니다. 끊을 것 하나를 오늘 자르고, 용신 {yong}의 습관 하나를 30일 반복하세요. 나머지는 따라옵니다.", LIMITS["verdict"]),
    }

    # 9. year
    ytag = "up" if first_an["score"] >= 58 else ("warn" if first_an["score"] < 42 else "calm")
    up_months = up_months_all
    warn_months = warn_months_all
    up_txt = (", ".join(up_months[:5]) + "월") if up_months else "뚜렷한 달 없음"
    warn_txt = (", ".join(warn_months[:5]) + "월") if warn_months else "뚜렷한 달 없음"
    year_ch = {
        "no": 9, "key": "year", "kicker": f"PART 09 · {target_year}년 월별 상세 흐름",
        "title": f"{target_year} {ty_gz}년 · {'열리는 해' if ytag == 'up' else ('막는 해' if ytag == 'warn' else '고르는 해')}",
        "lead": clip_safe(f"{target_year} {ty_gz}년, {gl('세운')}의 온도는 {first_an['score']}점입니다. 천간(위 글자) {first_an['gan']}은 {first_an['gan_element']}·{first_an['gan_role']}, "
                          f"지지(아래 글자) {first_an['ji']}{josa(first_an['ji'], '은')} {first_an['ji_element']}·{first_an['ji_role']}입니다. "
                          f"밀 달은 {up_txt}, 멈출 달은 {warn_txt}. {'옮기고 확정하는 해' if ytag == 'up' else ('버티고 줄이는 해' if ytag == 'warn' else '고르고 다지는 해')}입니다.", LIMITS["lead"]),
        "sections": [
            {"heading": "이 해의 기조",
             "body": clip_safe(f"용신 {yong}{josa(yong, '과')} 희신 {hui}{josa(hui, '이')} 들어오는 달에는 같은 노력에도 결과가 빨리 붙습니다. 기신 {gi}{josa(gi, '이')} 겹치는 달에는 계약·지출·감정 싸움을 줄이세요. "
                               f"월별 표에서 상승·주의를 먼저 찍고, 달력에 옮겨 적으세요.", LIMITS["section_body"])},
            {"heading": "상반기",
             "body": clip_safe(" ".join(f"{m['month']}월 {m['ganji']}{josa(m['ganji'], '은')} {m['gan_role']}·{m['ji_role']} 기운으로 {TAG_LABEL[_month_tag(chart, m)]}입니다." for m in chart["monthly"][:6]), LIMITS["section_body"])},
            {"heading": "하반기",
             "body": clip_safe(" ".join(f"{m['month']}월 {m['ganji']}{josa(m['ganji'], '은')} {m['gan_role']}·{m['ji_role']} 기운으로 {TAG_LABEL[_month_tag(chart, m)]}입니다." for m in chart["monthly"][6:]), LIMITS["section_body"])},
        ],
        "chips": _year_chips(chart),
        "verdict": clip_safe(f"{target_year}년은 {'옮기고 확정하는 해' if ytag == 'up' else ('버티고 줄이는 해' if ytag == 'warn' else '고르고 다지는 해')}입니다. "
                             f"{(', '.join(up_months[:3]) + '월') if up_months else '중반'}에만 밀고 {(', '.join(warn_months[:3]) + '월') if warn_months else '후반'}에는 지출과 감정 계약을 끊으세요.", LIMITS["verdict"]),
    }

    # 10. roadmap
    roadmap = _template_roadmap(chart)
    win_txt = ", ".join(f"{a['year']} {a['ganji']}({a['score']}점)" for a in top_years)
    lose_txt = ", ".join(f"{a['year']} {a['ganji']}({a['score']}점)" for a in low_years)
    roadmap_ch = {
        "no": 10, "key": "roadmap", "kicker": "PART 10 · 十年", "title": f"향후 10년 로드맵 {target_year}~{target_year + 9}",
        "lead": clip_safe(f"{target_year}년부터 10년을 용신 {yong}·희신 {hui} 기준으로 온도를 매겼습니다. 가장 뜨거운 해는 {top_years[0]['year']}년, 가장 차가운 해는 {low_years[0]['year']}년입니다. "
                          f"문은 넓게 열고, 결정은 좁게 내리세요.", LIMITS["lead"]),
        "sections": [
            {"heading": "세 번의 창",
             "body": clip_safe(f"가장 뜨거운 해는 {win_txt}입니다. 이 해들에는 미뤄 둔 지원·계약·이사를 몰아넣으세요. 같은 노력이 두 배로 남는 구간입니다.", LIMITS["section_body"])},
            {"heading": "막히는 해",
             "body": clip_safe(f"가장 차가운 해는 {lose_txt}입니다. 이 해에는 새로 벌이지 말고 정리와 정산에 쓰세요. 큰 결정은 다음 창으로 미루세요.", LIMITS["section_body"])},
            {"heading": "쓰는 법",
             "body": clip_safe(f"연도별 카드의 키워드와 행동 판정을 달력에 옮겨 적으세요. 용신 {yong}의 해에는 옮기고, 기신 {gi}의 해에는 지킵니다. 그 규칙 하나면 10년이 흔들리지 않습니다.", LIMITS["section_body"])},
        ],
        "chips": _make_chips([("이직·직장", "up" if top_years[0]["score"] >= 70 else "calm"),
                              ("재물·사업", "calm"), ("연애·결혼", "calm"),
                              ("건강", "warn" if low_years[0]["score"] < 35 else "calm")], seed=10),
        "verdict": clip_safe(f"10년의 승부는 {top_years[0]['year']}년과 {top_years[1]['year']}년에 걸려 있습니다. 그 전까지 쌓아 둔 문서와 자격이 그때의 자본이 됩니다.", LIMITS["verdict"]),
    }

    chapters = [self_ch, golden_ch, career_ch, wealth_ch, love_ch, health_ch, people_ch, luck_ch, year_ch, roadmap_ch]

    # ----- 월별 12개 -----
    monthly: List[Dict[str, Any]] = []
    for mo in chart["monthly"]:
        tag = _month_tag(chart, mo)
        grp = TEN_GOD_GROUP[mo["gan_ten_god"]]
        theme = {"비겁": "이직·직장", "관살": "이직·직장", "식상": "재물·사업", "재성": "재물·사업", "인성": "건강"}[grp]
        summary = _month_summary(chart, mo, tag)
        text = _month_text(chart, mo, tag)
        why = (f"천간 {mo['gan']} {mo['gan_element']}·{gl(mo['gan_role']) if mo['gan_role'] in TERM_GLOSS else mo['gan_role']} · "
               f"지지 {mo['ji']} {mo['ji_element']}·{gl(mo['ji_role']) if mo['ji_role'] in TERM_GLOSS else mo['ji_role']}")
        monthly.append({
            "month": mo["month"], "ganji": mo["ganji"], "theme": clip(theme, LIMITS["monthly_theme"]),
            "summary": clip_safe(summary, LIMITS["monthly_summary"]), "tag": tag, "text": clip_safe(text, LIMITS["monthly_text"]),
            "todos": _month_todos(chart, mo, tag)[: LIMITS["monthly_todos"]],
            "why": clip_safe(why, 60),
            "avoid": clip_safe(_month_avoid(chart, mo, tag), 50),
            "tip": clip_safe(_month_tip(chart, mo, tag), 80),
            "chips": _make_chips([(c, _cat_tag_for_month(chart, mo, tag, c)) for c in CHIP_LABELS], seed=mo["month"]),
        })

    out = {
        "meta": {"generated_by": "template", "schema": "myeonglidando-chapters/1.2", "model": "offline-template",
                 "target_year": target_year, "person": name, "pkg": order.get("pkg")},
        "headline": headline, "preface": preface, "chapters": chapters,
        "monthly": monthly, "roadmap": roadmap, "year_chips": _year_chips(chart),
        "daeun_notes": daeun_notes, "compatibility": None,
        # 기본 분석(9,900원) 고객 맞춤 고민 질문 전용 심층 풀이 — 질문/집중 분야가 없으면 None
        "consult": build_consult(chapters, focus, question, chart),
    }
    if duo_chart is not None:
        out["compatibility"] = _template_compat(chart, duo_chart)
    return _apply_glossary_all(out)


# ---------------------------------------------------------------------------
# 기본 분석(9,900원) 전용 — 고객 맞춤 고민 질문 심층 풀이(consult)
# ---------------------------------------------------------------------------
_QLINE_RE = re.compile(r'남겨 주신 질문 "[^"]*"의 답입니다\.\s*')


def _strip_qline(text: str) -> str:
    """챕터 본문에 붙은 '남겨 주신 질문 …의 답입니다.' 문장을 뗀다(consult 에서 질문을 맨 앞으로 모아 한 번만 쓴다)."""
    return _QLINE_RE.sub("", text or "").strip()


def infer_focus_from_question(question: str) -> List[str]:
    q = question or ""
    return [cat for cat, kws in QUESTION_KW.items() if any(k in q for k in kws)]


# consult 결론별 분야 답변 (Go=밀어라 / Hold=버티되 시기를 가려라 / Pivot=방향을 꺾어라)
_CONSULT_ANSWER: Dict[str, Dict[str, str]] = {
    "이직·직장": {
        "GO": "지금이 옮길 때입니다. 밀 달에 지원하고 조건은 서류로 박으세요.",
        "HOLD": "지금 회사에 남는 게 손해가 아닙니다. 옮길 준비는 밀 달에만 하고, 멈출 달에는 면접 얘기를 꺼내지 마세요.",
        "PIVOT": "지금 회사에서 버티는 건 손해입니다. 즉시 퇴사보다 직무와 업종을 바꾸는 쪽으로 방향을 꺾으세요.",
    },
    "재물·사업": {
        "GO": "들어오는 문이 열린 해입니다. 조건표를 숫자로 박고 협상에 나서세요.",
        "HOLD": "버는 힘보다 지키는 구조가 먼저입니다. 지출 상한을 정하고 새는 돈부터 막으세요.",
        "PIVOT": "지금 방식으로 더 벌려고 하면 새기만 합니다. 수입원을 바꾸거나 규모를 줄이세요.",
    },
    "연애·결혼": {
        "GO": "관계를 확정할 해입니다. 미뤄 둔 말을 꺼내고 약속을 문서로 남기세요.",
        "HOLD": "급하게 정하지 마세요. 상대를 더 보되, 멈출 달의 감정 싸움만 피하면 됩니다.",
        "PIVOT": "지금 관계를 붙잡는 건 소모입니다. 기대를 접고 다음 사람에게 눈을 돌리세요.",
    },
    "건강": {
        "GO": "컨디션이 올라오는 해입니다. 운동과 수면 루틴을 지금 박으세요.",
        "HOLD": "무리하지 말고 수면·식사 시간부터 고정하세요. 큰 일정은 멈출 달에 줄이세요.",
        "PIVOT": "버티기만 하면 악화됩니다. 생활 패턴을 바꾸고, 한 달 이상 이어지는 증상은 병원부터 가세요.",
    },
    "인간관계": {
        "GO": "사람을 늘릴 해입니다. 미뤄 둔 요청을 꺼내고 모임에 나가세요.",
        "HOLD": "좋은 사람을 늘리기보다 선을 그어야 할 사람부터 정리하세요.",
        "PIVOT": "지금 관계망은 나를 소모시킵니다. 먼저 멀어져야 새 자리가 보입니다.",
    },
}

_CONSULT_ACTION: Dict[str, Tuple[str, str, str]] = {
    "이직·직장": ("이번 주에는 이력서와 포트폴리오의 최신 실적 세 줄을 고치세요",
                "{up}월 첫 주에는 미뤄 둔 지원과 면접을 한꺼번에 거세요",
                "{warn}월에는 충동 퇴사, 구두 제안, 말로만 하는 연봉 협상을 끊으세요"),
    "재물·사업": ("이번 주에는 카드값·구독·정기결제를 목록으로 만들고 하나를 끊으세요",
                "{up}월에는 조건표를 숫자로 박고 정산·협상에 나서세요",
                "{warn}월에는 보증, 큰 지출, 지인 투자 권유를 끊으세요"),
    "연애·결혼": ("이번 주에는 미뤄 둔 말 한 가지를 솔직하게 꺼내세요",
                "{up}월에는 함께 쓰는 계획을 숫자로 정하세요",
                "{warn}월에는 감정이 오를 때 바로 말하거나 자존심 싸움을 거세요"),
    "건강": ("이번 주에는 잠드는 시간을 30분 앞당기고 카페인 한 잔을 끊으세요",
            "{up}월에는 운동 주 2회를 일정에 박으세요",
            "{warn}월에는 밤샘, 과음, 무리한 일정을 끊으세요"),
    "인간관계": ("이번 주에는 미뤄 둔 요청 하나를 꺼내세요",
              "{up}월에는 모임 한 번 나가서 얼굴을 남기세요",
              "{warn}월에는 감정이 오르면 말하고 관계를 끊는 일을 멈추세요"),
}


def build_consult(chapters: List[Dict[str, Any]], focus: Optional[List[str]], question: str,
                  chart: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """질문·집중 분야 전용 심층 풀이(오프라인 템플릿).

    첫 문장에 Go/Hold/Pivot 결론과 시기를 꽂고 → 원국 숫자 근거 → 당장 행동 3스텝으로 전개한다.
    """
    q = str(question or "").strip()
    labels = [f for f in (focus or []) if f in FOCUS_TO_CHAPTER]
    if not labels and q:
        labels = infer_focus_from_question(q)
    if not labels and not q:
        return None
    if not labels:
        labels = ["이직·직장", "재물·사업"]
    labels = labels[:3]
    prim = labels[0]
    title = (f"{' · '.join(labels)} · 고민 질문 풀이" if q else f"{' · '.join(labels)} · 핵심 풀이")

    if chart is None:
        # 차트 없이 챕터만 넘어온 경우(구버전 호출) — 챕터 원문에서 엮는다
        by_no = {c["no"]: c for c in chapters}
        prim_ch = by_no.get(FOCUS_TO_CHAPTER[prim]) or {}
        secs = []
        for i, lab in enumerate(labels):
            c = by_no.get(FOCUS_TO_CHAPTER[lab]) or {}
            cs = c.get("sections") or []
            if i == 0 and cs:
                secs.append({"heading": clip(f"{lab} · 질문에 대한 답", LIMITS["section_heading"]), "body": clip_safe(_strip_qline(cs[0].get("body", "")), LIMITS["section_body"])})
            elif cs:
                secs.append({"heading": clip(f"{lab} · {cs[1].get('heading', '') if len(cs) > 1 else ''}", LIMITS["section_heading"]),
                             "body": clip_safe(_strip_qline((cs[1] if len(cs) > 1 else cs[0]).get("body", "")), LIMITS["section_body"])})
        while len(secs) < 3:
            secs.append({"heading": "갈 길", "body": clip_safe(prim_ch.get("verdict", ""), LIMITS["section_body"])})
        return {"title": clip(title, 40), "question": clip(q, 200), "lead": clip_safe(prim_ch.get("lead", ""), LIMITS["lead"]),
                "sections": secs[:3], "verdict": clip_safe(prim_ch.get("verdict", ""), LIMITS["verdict"]), "focus": labels}

    dm = chart["day_master"]
    y = chart["yongsin"]
    e = chart["elements"]
    p = chart["pillars"]
    groups = _group_counts(chart)
    top_god, top_n = _top_god(chart)
    top_group = TEN_GOD_GROUP[top_god]
    target_year = chart["target_year"]
    ty_gz = chart["target_year_ganji"]
    an = chart["annual"][0]
    score = int(an.get("score", 50))
    up_months = [str(m["month"]) for m in chart["monthly"] if _month_tag(chart, m) == "up"]
    warn_months = [str(m["month"]) for m in chart["monthly"] if _month_tag(chart, m) == "warn"]
    up_txt = (", ".join(up_months[:5]) + "월") if up_months else "상승 달 없음"
    warn_txt = (", ".join(warn_months[:5]) + "월") if warn_months else "주의 달 없음"
    first_up = up_months[0] if up_months else "다음"
    first_warn = warn_months[0] if warn_months else "주의"
    dec_code, dec_plain = ("GO", "밀어라") if score >= 58 else (("HOLD", "버티되 시기를 가려라") if score >= 42 else ("PIVOT", "방향을 꺾어라"))
    top_years = sorted(chart["annual"], key=lambda a: -a["score"])[:3]

    lead = clip_safe(f"결론부터: {dec_code}. {dec_plain}. {target_year} {ty_gz}년 {gl('세운')}의 온도는 {score}점입니다. "
                     f"밀 달은 {up_txt}, 멈출 달은 {warn_txt}. 움직일 때와 접을 때가 숫자로 갈립니다.", LIMITS["lead"])

    # 1) 질문에 대한 직접 답
    if len(labels) == 1:
        ans_lines = _CONSULT_ANSWER.get(labels[0], _CONSULT_ANSWER["이직·직장"])[dec_code]
    else:
        ans_lines = " ".join(f"{lab} · {_CONSULT_ANSWER.get(lab, _CONSULT_ANSWER['이직·직장'])[dec_code]}" for lab in labels)
    q_head = f'질문 "{clip(q, 70)}"의 답입니다. ' if q else ""
    s1_body = clip_safe(
        f"{q_head}{ans_lines} {target_year}년은 점수 {score}점이라 "
        f"{'밀 만한 해' if dec_code == 'GO' else ('버티며 시기를 고를 해' if dec_code == 'HOLD' else '접고 방향을 꺾을 해')}입니다. "
        f"{up_txt}에만 밀고, {warn_txt}에는 새로 벌이지 말고 접으세요.", LIMITS["section_body"])

    # 2) 원국 숫자 근거
    def _g(name: str, n: int) -> str:
        return f"{gl(name) if name in TERM_GLOSS else name} {n}개"

    if e["missing"]:
        weak_line = ", ".join(e["missing"]) + " 0.0%"
    else:
        weak_line = f"{e['weakest']} {e['percent'][e['weakest']]:.1f}%"
    s2_body = clip_safe(
        f"일간 {dm['gan']}{dm['element']}, 강약 점수 {y['strength_score']}%입니다. {y['basis']}. "
        f"{_g('관살', groups['관살'])} · {_g('식상', groups['식상'])} · {_g('재성', groups['재성'])} · {_g('인성', groups['인성'])}. "
        f"가장 두꺼운 자리는 {GROUP_DESC[top_group]}이고, 가장 약한 오행은 {weak_line}입니다. "
        f"{gl('용신')} {y['yong']}, {gl('희신')} {y['hui']}, {gl('기신')} {y['gi']}이 이 답의 근거입니다.", LIMITS["section_body"])

    # 3) 당장 행동 3스텝
    a1, a2, a3 = _CONSULT_ACTION.get(prim, _CONSULT_ACTION["이직·직장"])
    s3_body = clip_safe(
        f"{a1}. {a2.format(up=first_up)}. {a3.format(warn=first_warn)}. "
        f"셋만 지키면 됩니다. 가장 뜨거운 해는 {', '.join(str(a['year']) for a in top_years)}년이니, 큰 승부는 그때 몰아넣으세요.", LIMITS["section_body"])

    if dec_code == "GO":
        verdict = f"{target_year}년은 밀어야 할 해입니다. {up_txt}에 움직이고, {warn_txt}에는 접으세요."
    elif dec_code == "HOLD":
        verdict = f"버팀이 미덕인 자리와 아닌 자리를 가려야 합니다. {up_txt}에만 움직이고 {warn_txt}에는 접으세요."
    else:
        verdict = f"지금 자리는 오래 버텨도 답이 없습니다. 방향을 꺾고, 다음 문이 열리는 {top_years[0]['year']}년에 옮기세요."

    sections = [
        {"heading": clip_safe(f"{' · '.join(labels)} · 질문에 대한 답", LIMITS["section_heading"]), "body": s1_body},
        {"heading": "원국이 말하는 근거", "body": s2_body},
        {"heading": "당장 행동 3스텝", "body": s3_body},
    ]
    return {
        "title": clip(title, 40),
        "question": clip(q, 200),
        "lead": lead,
        "sections": sections,
        "verdict": clip_safe(verdict, LIMITS["verdict"]),
        "focus": labels,
    }


def _apply_glossary_all(out: Dict[str, Any]) -> Dict[str, Any]:
    """완성된 챕터 JSON의 모든 고객 노출 문장에 생활어 풀이를 보강하고 길이 예산 안으로 다듬는다(결정론)."""
    def gs(x: Any, n: int) -> str:
        return clip_safe(gloss_terms(_fix_typos(x) if isinstance(x, str) else ""), n)

    out["headline"] = gs(out.get("headline"), LIMITS["headline"])
    out["preface"] = [gs(x, LIMITS["preface_para"]) for x in (out.get("preface") or [])]
    for c in out.get("chapters", []):
        c["title"] = gs(c.get("title"), LIMITS["ch_title"])
        c["lead"] = gs(c.get("lead"), LIMITS["lead"])
        c["verdict"] = gs(c.get("verdict"), LIMITS["verdict"])
        for s in c.get("sections", []):
            s["heading"] = _heading(s.get("heading"), LIMITS["section_heading"])
            s["body"] = gs(s.get("body"), LIMITS["section_body"])
        for key in ("cut", "keep"):
            if isinstance(c.get(key), list):
                c[key] = [gs(x, LIMITS["cut_item"]) for x in c[key]]
        for chip in c.get("chips", []):
            chip["text"] = gs(chip.get("text"), LIMITS["chip_text"])
    for m in out.get("monthly", []):
        m["theme"] = gs(m.get("theme"), LIMITS["monthly_theme"])
        m["summary"] = gs(m.get("summary"), LIMITS["monthly_summary"])
        m["text"] = gs(m.get("text"), LIMITS["monthly_text"])
        m["why"] = gs(m.get("why"), 60)
        m["avoid"] = gs(m.get("avoid"), 50)
        m["tip"] = gs(m.get("tip"), 80)
        m["todos"] = [gs(x, LIMITS["monthly_todo"]) for x in m.get("todos", [])]
        for chip in m.get("chips", []):
            chip["text"] = gs(chip.get("text"), LIMITS["chip_text"])
    for r in out.get("roadmap", []):
        r["keyword"] = gs(r.get("keyword"), LIMITS["roadmap_keyword"])
        r["text"] = gs(r.get("text"), LIMITS["roadmap_text"])
        r["action"] = gs(r.get("action"), LIMITS["roadmap_action"])
    for chip in out.get("year_chips", []):
        chip["text"] = gs(chip.get("text"), LIMITS["chip_text"])
    if out.get("daeun_notes"):
        out["daeun_notes"] = [gs(x, 60) for x in out["daeun_notes"]]
    con = out.get("consult")
    if isinstance(con, dict):
        con["title"] = gs(con.get("title"), 40)
        con["lead"] = gs(con.get("lead"), LIMITS["lead"])
        con["verdict"] = gs(con.get("verdict"), LIMITS["verdict"])
        for s in con.get("sections", []):
            s["heading"] = _heading(s.get("heading"), LIMITS["section_heading"])
            s["body"] = gs(s.get("body"), LIMITS["section_body"])
    comp = out.get("compatibility")
    if isinstance(comp, dict):
        comp["title"] = gs(comp.get("title"), 60)
        comp["lead"] = gs(comp.get("lead"), LIMITS["lead"])
        comp["verdict"] = gs(comp.get("verdict"), LIMITS["verdict"])
        for s in comp.get("sections", []):
            s["heading"] = _heading(s.get("heading"), LIMITS["section_heading"])
            s["body"] = gs(s.get("body"), LIMITS["section_body"])
        for key in ("strengths", "cautions"):
            if isinstance(comp.get(key), list):
                comp[key] = [gs(x, LIMITS["compat_item"]) for x in comp[key]]
        for chip in comp.get("chips", []):
            chip["text"] = gs(chip.get("text"), LIMITS["chip_text"])
    return out


def _year_chips(chart: Dict[str, Any]) -> List[Dict[str, str]]:
    an = chart["annual"][0]
    tag = "up" if an["score"] >= 58 else ("warn" if an["score"] < 42 else "calm")
    y = chart["yongsin"]
    return [
        {"label": "이직·직장", "text": _advice("이직·직장", tag, 0)},
        {"label": "재물·사업", "text": _advice("재물·사업", "warn" if "구신" in (an["gan_role"], an["ji_role"]) else tag, 1)},
        {"label": "연애·결혼", "text": _advice("연애·결혼", tag, 2)},
        {"label": "건강", "text": _advice("건강", "warn" if y["gi"] in (an["gan_element"], an["ji_element"]) else tag, 3)},
    ]


def _cat_tag_for_month(chart: Dict[str, Any], mo: Dict[str, Any], tag: str, cat: str) -> str:
    if cat == "재물·사업" and "구신" in (mo["gan_role"], mo["ji_role"]):
        return "warn"
    if cat == "건강" and chart["yongsin"]["gi"] in (mo["gan_element"], mo["ji_element"]):
        return "warn"
    return tag


def _month_summary(chart: Dict[str, Any], mo: Dict[str, Any], tag: str) -> str:
    pick_ji = ROLE_SCORE.get(mo["ji_role"], 0) >= ROLE_SCORE.get(mo["gan_role"], 0)
    role = mo["ji_role"] if pick_ji else mo["gan_role"]
    el = mo["ji_element"] if pick_ji else mo["gan_element"]
    base = {
        "용신": f"판을 살려 줄 {el} 기운이 들어와 막힌 자리가 뚫립니다",
        "희신": "받쳐 주는 기운이 들어와 결과가 빨리 붙습니다",
        "한신": "무난한 달입니다. 벌이기보다 지키세요",
        "구신": "나가는 게 더 빠른 달입니다. 지출을 막으세요",
        "기신": "같은 노력도 늦게 도착합니다. 큰 결정은 미루세요",
    }[role]
    if tag == "warn" and role in ("용신", "희신"):
        base = base.rstrip(".") + ". 결정은 하루 묵히세요"
    if M._clash(mo["ji"], chart["pillars"]["day"]["ji"]):
        base = "일지와 충(정면 부딪쳐 흔들리는 신호)하는 달, 결정을 하루 묵히세요"
    return base


def _month_text(chart: Dict[str, Any], mo: Dict[str, Any], tag: str) -> str:
    y = chart["yongsin"]
    grole = f"{mo['gan_role']}({TERM_GLOSS[mo['gan_role']]})" if mo["gan_role"] in TERM_GLOSS else mo["gan_role"]
    jrole = f"{mo['ji_role']}({TERM_GLOSS[mo['ji_role']]})" if mo["ji_role"] in TERM_GLOSS else mo["ji_role"]
    s = (f"{mo['month']}월은 {mo['ganji']}월입니다. 천간(위 글자) {mo['gan']}은 {mo['gan_element']}·{grole}, "
         f"지지(아래 글자) {mo['ji']}는 {mo['ji_element']}·{jrole}입니다. ")
    if tag == "up":
        s += "받쳐 주는 기운이 들어오는 달입니다. 미뤄 둔 제안·면접·협상은 이 달에 꺼내세요. 조건이 애매하면 서류로 확정되는 자리만 받으세요."
    elif tag == "warn":
        s += f"흐름을 막는 기운이 섞여 지출과 감정이 앞서기 쉽습니다. 큰 결정은 한 주 미루고, 약속과 정산은 말이 아니라 기록으로 남기세요."
    else:
        s += "두드러진 기운이 약한 달입니다. 새로 벌이지 말고 쌓아 둔 것부터 점검하세요. 루틴을 지키면 손해는 없습니다."
    return s


def _month_todos(chart: Dict[str, Any], mo: Dict[str, Any], tag: str) -> List[str]:
    if tag == "up":
        return ["미뤄 둔 지원·제안 하나 걸기", "조건표를 숫자로 못 박기", "3개월 생활비부터 확인하기"]
    if tag == "warn":
        return ["큰 지출은 한 주 미루기", "카드값·구독 하나 끊기", "수면·식사 시간 지키기"]
    return ["밀린 문서·정산 끝내기", "적립·구독 점검하기", "운동 일정 주 2회 넣기"]


def _month_avoid(chart: Dict[str, Any], mo: Dict[str, Any], tag: str) -> str:
    if tag == "up":
        return "조건이 애매한 즉답, 말로만 하는 약속"
    if tag == "warn":
        return "큰 지출, 감정적인 계약 변경, 보증"
    return "대충 넘기는 확인, 밤늦은 술자리"


def _month_tip(chart: Dict[str, Any], mo: Dict[str, Any], tag: str) -> str:
    y = chart["yongsin"]
    if tag == "up":
        return "완벽한 조건을 기다리지 마세요. 서류로 확정되는 자리 하나에만 거세요."
    if tag == "warn":
        return f"결제 전 하루 묵히세요. {ELEM_INFO[y['yong']]['color']} 소품 하나로 기운을 바꿔 보세요."
    return "새 약속보다 잡아 둔 일의 마무리에 집중하세요."


def _template_roadmap(chart: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for an in chart["annual"]:
        sc = an["score"]
        if sc >= 70:
            kw, action = "황금기 정점", "지원·계약·이사를 몰아넣으세요"
        elif sc >= 58:
            kw, action = "문이 열리는 해", "면접·제안에 응하고 조건을 문서로 박으세요"
        elif sc >= 45:
            kw, action = "고르는 해", "한 가지에만 집중하고 정산하세요"
        elif sc >= 35:
            kw, action = "다지는 해", "새로 벌이지 말고 다음 창을 준비하세요"
        else:
            kw, action = "막히는 해", "큰 결정은 다음 창으로 미루세요"
        grole = f"{an['gan_role']}({TERM_GLOSS[an['gan_role']]})" if an["gan_role"] in TERM_GLOSS else an["gan_role"]
        jrole = f"{an['ji_role']}({TERM_GLOSS[an['ji_role']]})" if an["ji_role"] in TERM_GLOSS else an["ji_role"]
        tail = ("지금이 밀 때입니다. 미뤄 둔 지원·계약·이사를 몰아넣으세요." if sc >= 65 else
                ("깔린 기운이 무겁습니다. 새로 벌이지 말고 버티세요. 큰 결정은 다음 창으로." if sc < 38 else
                 "고르는 해입니다. 하나만 골라 밀고 나머지는 접으세요."))
        text = (f"{an['year']} {an['ganji']}년, 운의 온도 {sc}점. 천간(위 글자) {an['gan']}은 {an['gan_element']}·{grole}, "
                f"지지(아래 글자) {an['ji']}는 {an['ji_element']}·{jrole}입니다. {tail}")
        out.append({"year": an["year"], "ganji": an["ganji"], "keyword": kw, "score": sc,
                    "text": clip_safe(text, LIMITS["roadmap_text"]), "action": clip_safe(action, LIMITS["roadmap_action"])})
    return out


# ---------------------------------------------------------------------------
# Gemini 호출
# ---------------------------------------------------------------------------
def _user_prompt(order: Dict[str, Any], chart: Dict[str, Any], duo_chart: Optional[Dict[str, Any]], template: Dict[str, Any],
                 basic: bool = False, with_consult: bool = False) -> str:
    focus = order.get("focus") or []
    question = order.get("question") or ""
    facts = {
        "order": {"id": order.get("id"), "pkg": order.get("pkg"), "pkgName": order.get("pkgName"), "price": order.get("price"),
                  "focus": focus, "question": question},
        "chart": {
            "name": chart["name"], "gender_label": chart["gender_label"],
            "solar_date": chart["solar_date"], "lunar_date": chart.get("lunar_date"),
            "input": chart["input"], "hour_hanja": chart["hour_hanja"],
            "pillars": {k: {"ganji": chart["pillars"][k]["ganji"], "gan_ten_god": chart["pillars"][k]["gan_ten_god"],
                            "branch_ten_god": chart["pillars"][k]["branch_ten_god"], "twelve_stage": chart["pillars"][k]["twelve_stage"],
                            "shinsal": chart["pillars"][k]["shinsal"], "shinsal_extra": chart["pillars"][k]["shinsal_extra"],
                            "hidden": chart["pillars"][k]["hidden"]} for k in ("year", "month", "day", "hour")},
            "day_master": chart["day_master"], "elements": chart["elements"], "yin_yang": chart["yin_yang"],
            "yongsin": chart["yongsin"], "sipsin_counts": chart["sipsin_counts"],
            "daeun": {"direction": chart["daeun"]["direction"], "start_label": chart["daeun"]["start_label"],
                      "list": [{"ganji": d["ganji"], "start_year": d["start_year"], "end_year": d["end_year"],
                                "ten_god_gan": d["ten_god_gan"], "is_current": d["is_current"]} for d in chart["daeun"]["list"]]},
            "current_daeun": chart.get("current_daeun"), "relations": chart["relations"],
            "target_year": chart["target_year"], "target_year_ganji": chart["target_year_ganji"],
            "monthly": [{"month": m["month"], "ganji": m["ganji"], "gan_element": m["gan_element"], "ji_element": m["ji_element"],
                         "gan_role": m["gan_role"], "ji_role": m["ji_role"], "gan_ten_god": m["gan_ten_god"],
                         "ji_ten_god": m["ji_ten_god"]} for m in chart["monthly"]],
            "annual": [{"year": a["year"], "ganji": a["ganji"], "score": a["score"], "gan_element": a["gan_element"],
                        "ji_element": a["ji_element"], "gan_role": a["gan_role"], "ji_role": a["ji_role"]} for a in chart["annual"]],
        },
    }
    if duo_chart is not None:
        facts["duo_chart"] = {
            "name": duo_chart["name"], "gender_label": duo_chart["gender_label"], "solar_date": duo_chart["solar_date"],
            "pillars": {k: duo_chart["pillars"][k]["ganji"] for k in ("year", "month", "day", "hour")},
            "day_master": duo_chart["day_master"], "elements": duo_chart["elements"], "yongsin": duo_chart["yongsin"],
        }
        facts["compat_reference"] = template.get("compatibility")

    common = (
        "\n[반드시 지켜라] SYSTEM의 문체 규칙(im-not-ai) · 전문용어 100% 생활어 풀이(GLOSSARY) · 斷道 직설 톤(TONE)을 한 문장도 빠짐없이 적용한다. "
        "사주 용어가 나오면 바로 뒤에 괄호로 현실 한 줄 풀이를 붙이고, 돌려 말하는 위로·완곡 표현은 한 번도 쓰지 않는다. "
        "마지막으로 쓴 문장을 스스로 검사해, 풀이 없는 용어·금지 문형이 남았으면 고쳐서 출력한다. "
        "아래 초안의 lead·verdict·consult lead도 그대로 복사하지 말고 같은 사실로 새 문장을 쓴다.\n"
    )
    draft_head = "\n[참고용 템플릿 초안 — 사실과 구조는 같다. 문장을 더 날카롭고 구체적으로 다시 써라. 초안의 밍밍한 문장은 버리고 직설로 다시 써라. 초안을 그대로 베끼지 마라]\n"
    if basic:
        consult_txt = ""
        if with_consult:
            consult_txt = (
                "- consult: 고객 질문과 집중 분야에 정면으로 답하는 전용 심층 풀이. sections 정확히 3개 "
                "(1) 질문에 대한 직접 답 — 첫 문장에 Go(밀어라) / Hold(버텨라·준비해라) / Pivot(방향을 꺾어라) 중 하나로 결론과 시기를 못 박는다, "
                "2) 원국의 숫자 근거 — 어떤 글자·오행·십성 수가 그 결론을 받치는지, 3) 현실 시나리오와 당장 행동 3스텝 — 이번 주·다음 달·절대 하지 말 것). "
                "lead 110~190자, sections 각 240~340자로 자세히 쓴다. 질문 원문의 맥락을 그대로 이어받고, 집중 분야가 여러 개면 모두 다룬다. "
                "lead는 결론 한두 문장. 상승 달은 chart.monthly의 up 달 전체를 기준으로 쓰고 일부만 잘라 쓰지 않는다. verdict는 한 줄 판정.\n"
            )
        draft: Dict[str, Any] = {
            "headline": template["headline"], "preface": template["preface"],
            "chapters": [{"no": c["no"], "key": c["key"], "title": c["title"], "lead": c["lead"], "verdict": c["verdict"]}
                         for c in template["chapters"] if c["key"] in BASIC_CHAPTER_KEYS],
        }
        if with_consult and template.get("consult"):
            draft["consult"] = template["consult"]
        prompt = (
            "아래 chart JSON을 근거로 명리단도의 A5 [기본 분석] 해석집 본문 JSON을 써라. 모든 문장은 차분하고 단호한 존댓말(~입니다/~습니다/~하세요)로 통일한다.\n"
            "이 주문은 기본 분석(9,900원)이다. 분량이 정해져 있으니 아래 개수와 길이를 정확히 지켜라.\n"
            + common
            + "- headline: ≤48자 표지 한 줄.\n"
            "- preface: 3문단, 각 ≤300자. 첫 문단에서 이 원국의 판정을 바로 밀어붙인다.\n"
            "- chapters: 정확히 3개만. key 순서 self, year, luck.\n"
            "  1) self(no 1): 핵심 기질 — 일간 기질·강약·중심 오행·십성. sections 3개(각 190~240자). "
            "첫 절 첫 문장에서 '진짜 발목 잡는 습관 1가지'를 정면으로 찌른다. cut(끊을 버릇 5개)과 keep(밀어붙일 강점 5개)을 반드시 채운다.\n"
            f"  9) year(no 9): {chart['target_year']} {chart['target_year_ganji']}년 세운과 핵심 흐름. sections 3개(각 170~230자). "
            "lead에 총평, verdict에 '언제 밀고 언제 멈추고 언제 끊을지'를 달 숫자로 못 박은 한 줄 판정.\n"
            "  8) luck(no 8): 개운과 실천 조언. sections 3개(각 160~220자). 첫 절은 '이번 주에 끊을 것 1개 / 시작할 것 1개 / 절대 하지 말 것 1개'로 쓴다.\n"
            "- monthly, roadmap, year_chips, daeun_notes, compatibility, 각 챕터 chips는 빈 배열([])로 둔다.\n"
            + consult_txt
            + f"\n[chart JSON]\n{json.dumps(facts, ensure_ascii=False)}\n"
            + draft_head
            + json.dumps(draft, ensure_ascii=False)
        )
        return prompt

    prompt = (
        "아래 chart JSON을 근거로 명리단도의 A5 해석집 본문 JSON을 써라. 모든 문장은 차분하고 단호한 존댓말(~입니다/~습니다/~하세요)로 통일한다.\n"
        "반드시 다음 순서와 개수를 지켜라.\n"
        + common
        + "- chapters: 정확히 10개. no 1..10, key 순서 self, golden, career, wealth, love, health, people, luck, year, roadmap. 각 챕터 sections 3개(각 300~430자).\n"
        "  1) self: 나의 사주팔자. 첫 절에서 '진짜 발목 잡는 습관 1가지'를 정면으로 찌른다. cut(끊을 버릇 5개)과 keep(밀어붙일 강점 5개)을 반드시 채운다.\n"
        "  2) golden: 대운·황금기. 지금 대운과 다음 문을 짚고, 언제 밀고 언제 접을지 해를 못 박는다.\n"
        "  3) career: 이직·직장. focus에 '이직·직장'이 있으면 question에 직접 답한다. 마지막 절은 이번 주에 할 것 1개 / 끊을 것 1개 / 절대 하지 말 것 1개.\n"
        "  4) wealth: 재물·사업. focus에 '재물·사업'이 있으면 question에 직접 답한다. 마지막 절은 이번 주에 할 것 1개 / 끊을 것 1개 / 절대 하지 말 것 1개.\n"
        "  5) love: 연애·결혼. focus에 '연애·결혼'이 있으면 question에 직접 답한다.\n"
        "  6) health: 건강·체질. 진단이 아닌 체질 경향과 루틴만. focus에 '건강'이 있으면 question에 직접 답한다.\n"
        "  7) people: 인간관계. focus에 '인간관계'가 있으면 question에 직접 답한다.\n"
        "  8) luck: 개운 가이드(색·방위·습관). 첫 절은 이번 주에 끊을 것 1개 / 시작할 것 1개 / 절대 하지 말 것 1개.\n"
        f"  9) year: {chart['target_year']} {chart['target_year_ganji']}년 월별 흐름. lead에 총평, 밀 달·멈출 달·끊을 달을 달 숫자로 못 박는다.\n"
        "  10) roadmap: 향후 10년. annual의 연도·간지·score를 그대로 쓴다.\n"
        "- monthly: 정확히 12개. month 1..12의 ganji, 요소 role은 chart.monthly를 그대로 따른다. tag는 up/calm/warn. text 140~250자.\n"
        "- roadmap: 정확히 10개. year, ganji, score는 chart.annual 값을 그대로 쓴다(점수 지어내기 금지).\n"
        "- year_chips: 4개(이직·직장, 재물·사업, 연애·결혼, 건강).\n"
        "- 각 챕터 chips도 4개(이직·직장, 재물·사업, 연애·결혼, 건강)로 통일한다. 각 text는 44자 이내.\n"
        "- daeun_notes: 대운 8개 각각 60자 이내 메모.\n"
        + ("- compatibility: 두 사람의 궁합. 첫 문장에 '잘 맞음 / 주의 / 위험' 판정을 못 박고, compat_reference의 score와 핵심 사실을 뒤집지 말고 문장만 살려 쓴다.\n" if duo_chart else "")
        + f"\n[chart JSON]\n{json.dumps(facts, ensure_ascii=False)}\n"
        + draft_head
        + json.dumps({"headline": template["headline"], "preface": template["preface"],
                      "chapters": [{"no": c["no"], "key": c["key"], "title": c["title"], "lead": c["lead"], "verdict": c["verdict"]} for c in template["chapters"]]},
                     ensure_ascii=False)
    )
    return prompt


def call_gemini(system_prompt: str, user_prompt: str, schema: Dict[str, Any], *, api_key: str,
                model: str = "gemini-2.5-flash", timeout: int = 120, max_retries: int = 3,
                temperature: float = 0.8, max_output_tokens: int = 16384) -> Dict[str, Any]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "temperature": temperature,
            "maxOutputTokens": max_output_tokens,
        },
    }
    payload = json.dumps(body).encode("utf-8")
    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, data=payload, method="POST", headers={
            "content-type": "application/json", "x-goog-api-key": api_key})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
            data = json.loads(raw)
            text = ""
            for cand in data.get("candidates", []):
                for part in cand.get("content", {}).get("parts", []):
                    if "text" in part:
                        text += part["text"]
            if not text:
                raise AIGenerationError(f"Gemini 응답에 텍스트가 없습니다 (finishReason={data.get('candidates', [{}])[0].get('finishReason')})")
            return json.loads(_strip_fence(text))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, AIGenerationError) as e:
            last_err = e
            if attempt < max_retries:
                time.sleep(min(8, 2 ** attempt))
    raise AIGenerationError(f"Gemini 호출 실패({max_retries}회): {type(last_err).__name__}: {last_err}")


class AIGenerationError(RuntimeError):
    pass


def _strip_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t.strip()


# ---------------------------------------------------------------------------
# AI 결과 검증 + 템플릿 병합(빈칸/누락 보완, 길이 예산 강제)
# ---------------------------------------------------------------------------
_TYPO_FIX = [
    ("들히세요", "들이세요"), ("들히자", "들이자"), ("되요", "돼요"), ("역활", "역할"), ("금새", "금세"),
    ("몇일", "며칠"), ("오랫만에", "오랜만에"), ("왠만하면", "웬만하면"), ("뵈요", "봬요"), ("설겆이", "설거지"),
    ("어의없다", "어이없다"), ("할께요", "할게요"), ("일일히", "일일이"), ("거에요", "거예요"),
    ("그렇지 안습니다", "그렇지 않습니다"), ("안됩니다", "안 됩니다"), ("않됩니다", "않습니다"),
    ("도인을 찍", "도장을 찍"),
]


_PCT_RE = re.compile(r"(\d(?:[.,]\d+)?)\s*퍼센트")


def _fix_typos(text: str) -> str:
    for a, b in _TYPO_FIX:
        text = text.replace(a, b)
    text = _PCT_RE.sub(r"\1%", text)
    return text


def _gc(x: Any, maxn: int) -> str:
    """생활어 풀이를 보강한 뒤 길이 예산 안에서 안전하게 자른다."""
    return clip_safe(gloss_terms(_fix_typos(x) if isinstance(x, str) else ""), maxn)


def _str(x: Any, maxn: int, fallback: str) -> str:
    v = _gc(x, maxn) if isinstance(x, str) and x.strip() else ""
    return v or _gc(fallback, maxn)


def normalize_result(ai: Optional[Dict[str, Any]], tpl: Dict[str, Any], chart: Dict[str, Any],
                     duo: bool = False, generated_by: str = "gemini", model: str = "") -> Dict[str, Any]:
    """AI JSON을 템플릿과 병합·정규화한다. AI에 없거나 형식이 틀린 필드는 템플릿으로 채운다."""
    ai = ai if isinstance(ai, dict) else {}
    out: Dict[str, Any] = {
        "meta": dict(tpl["meta"], generated_by=generated_by, model=model or tpl["meta"].get("model")),
        "headline": _str(ai.get("headline"), LIMITS["headline"], tpl["headline"]),
        "preface": tpl["preface"],
        "chapters": [], "monthly": [], "roadmap": [], "year_chips": tpl["year_chips"],
        "daeun_notes": tpl["daeun_notes"], "compatibility": tpl.get("compatibility"),
    }
    # preface
    if isinstance(ai.get("preface"), list) and ai["preface"]:
        paras = [_gc(p, LIMITS["preface_para"]) for p in ai["preface"] if isinstance(p, str) and p.strip()]
        if paras:
            out["preface"] = paras[: LIMITS["preface_paras"]]
            if len(out["preface"]) < 3:
                out["preface"] = (out["preface"] + tpl["preface"])[: LIMITS["preface_paras"]]
    # chapters
    ai_ch = {c.get("key"): c for c in (ai.get("chapters") or []) if isinstance(c, dict)}
    for tc in tpl["chapters"]:
        ac = ai_ch.get(tc["key"]) or {}
        ch = {
            "no": tc["no"], "key": tc["key"],
            "kicker": tc["kicker"],  # PART 번호는 템플릿 고정(AI가 다른 번호를 붙이지 못하게)
            "title": _str(ac.get("title"), LIMITS["ch_title"], tc["title"]),
            "lead": _str(ac.get("lead"), LIMITS["lead"], tc["lead"]),
            "sections": [], "chips": [], "verdict": _str(ac.get("verdict"), LIMITS["verdict"], tc["verdict"]),
        }
        secs = ac.get("sections") if isinstance(ac.get("sections"), list) else []
        for i in range(LIMITS["sections"]):
            ts = tc["sections"][i] if i < len(tc["sections"]) else None
            s = secs[i] if i < len(secs) and isinstance(secs[i], dict) else {}
            if s or ts:
                fb_h = ts["heading"] if ts else ""
                fb_b = ts["body"] if ts else ""
                ch["sections"].append({
                    "heading": _heading(s.get("heading"), LIMITS["section_heading"], fb_h),
                    "body": _str(s.get("body"), LIMITS["section_body"], fb_b),
                })
        # chips: 4개 라벨 고정
        achips = {c.get("label"): c.get("text") for c in (ac.get("chips") or []) if isinstance(c, dict)}
        tchips = {c["label"]: c["text"] for c in tc["chips"]}
        ch["chips"] = [{"label": lab, "text": _gc(str(achips.get(lab) or tchips.get(lab, "")), LIMITS["chip_text"])} for lab in CHIP_LABELS]
        if tc["key"] == "self":
            ch["cut"] = [_gc(x, LIMITS["cut_item"]) for x in (ac.get("cut") if isinstance(ac.get("cut"), list) and ac.get("cut") else tc["cut"])][: LIMITS["items"]]
            ch["keep"] = [_gc(x, LIMITS["cut_item"]) for x in (ac.get("keep") if isinstance(ac.get("keep"), list) and ac.get("keep") else tc["keep"])][: LIMITS["items"]]
            while len(ch["cut"]) < LIMITS["items"]:
                ch["cut"].append(tc["cut"][len(ch["cut"]) % len(tc["cut"])])
            while len(ch["keep"]) < LIMITS["items"]:
                ch["keep"].append(tc["keep"][len(ch["keep"]) % len(tc["keep"])])
        out["chapters"].append(ch)

    # monthly
    ai_m = {m.get("month"): m for m in (ai.get("monthly") or []) if isinstance(m, dict)}
    for tm in tpl["monthly"]:
        am = ai_m.get(tm["month"]) or {}
        tag = am.get("tag") if am.get("tag") in ("up", "calm", "warn") else tm["tag"]
        m = {
            "month": tm["month"], "ganji": tm["ganji"],
            "theme": _str(am.get("theme"), LIMITS["monthly_theme"], tm["theme"]),
            "summary": _str(am.get("summary"), LIMITS["monthly_summary"], tm["summary"]),
            "tag": tag,
            "text": _str(am.get("text"), LIMITS["monthly_text"], tm["text"]),
            "todos": [_gc(x, LIMITS["monthly_todo"]) for x in (am.get("todos") if isinstance(am.get("todos"), list) and am.get("todos") else tm["todos"])][: LIMITS["monthly_todos"]],
            "why": _str(am.get("why"), 60, tm["why"]),
            "avoid": _str(am.get("avoid"), 50, tm["avoid"]),
            "tip": _str(am.get("tip"), 80, tm["tip"]),
            "chips": [],
        }
        while len(m["todos"]) < LIMITS["monthly_todos"]:
            m["todos"].append(tm["todos"][len(m["todos"]) % len(tm["todos"])])
        amchips = {c.get("label"): c.get("text") for c in (am.get("chips") or []) if isinstance(c, dict)}
        tmchips = {c["label"]: c["text"] for c in tm["chips"]}
        m["chips"] = [{"label": lab, "text": _gc(str(amchips.get(lab) or tmchips.get(lab, "")), LIMITS["chip_text"])} for lab in CHIP_LABELS]
        out["monthly"].append(m)

    # roadmap
    ai_r = {r.get("year"): r for r in (ai.get("roadmap") or []) if isinstance(r, dict)}
    for tr in tpl["roadmap"]:
        ar = ai_r.get(tr["year"]) or {}
        out["roadmap"].append({
            "year": tr["year"], "ganji": tr["ganji"],
            "keyword": _str(ar.get("keyword"), LIMITS["roadmap_keyword"], tr["keyword"]),
            "score": tr["score"],  # 점수는 엔진 계산값 고정
            "text": _str(ar.get("text"), LIMITS["roadmap_text"], tr["text"]),
            "action": _str(ar.get("action"), LIMITS["roadmap_action"], tr["action"]),
        })

    # year_chips
    ayc = {c.get("label"): c.get("text") for c in (ai.get("year_chips") or []) if isinstance(c, dict)}
    tyc = {c["label"]: c["text"] for c in tpl["year_chips"]}
    out["year_chips"] = [{"label": lab, "text": _gc(str(ayc.get(lab) or tyc.get(lab, "")), LIMITS["chip_text"])} for lab in CHIP_LABELS]

    # daeun_notes
    if isinstance(ai.get("daeun_notes"), list) and ai["daeun_notes"]:
        notes = [_gc(x, 60) for x in ai["daeun_notes"] if isinstance(x, str) and x.strip()]
        if len(notes) >= 8:
            out["daeun_notes"] = notes[:8]

    # consult — 기본 분석(9,900원) 고객 맞춤 고민 질문 전용 심층 풀이
    tcon = tpl.get("consult") if isinstance(tpl.get("consult"), dict) else None
    acon = ai.get("consult") if isinstance(ai.get("consult"), dict) else None
    if tcon or acon:
        tcon = tcon or {}
        acon = acon or {}
        tsecs = tcon.get("sections") if isinstance(tcon.get("sections"), list) else []
        asecs = acon.get("sections") if isinstance(acon.get("sections"), list) else []
        csecs: List[Dict[str, str]] = []
        for i in range(LIMITS["sections"]):
            ts = tsecs[i] if i < len(tsecs) and isinstance(tsecs[i], dict) else None
            s = asecs[i] if i < len(asecs) and isinstance(asecs[i], dict) else {}
            if s or ts:
                csecs.append({
                    "heading": _heading(s.get("heading"), LIMITS["section_heading"], (ts or {}).get("heading", "")),
                    "body": _str(s.get("body"), LIMITS["section_body"], (ts or {}).get("body", "")),
                })
        if csecs:
            out["consult"] = {
                "title": _str(acon.get("title"), 40, tcon.get("title", "고민 질문 풀이")),
                # 질문 원문은 고객이 적은 그대로 둔다(AI가 바꿔 쓰지 못하게 템플릿 값을 고정)
                "question": tcon.get("question", ""),
                "lead": _str(acon.get("lead"), LIMITS["lead"], tcon.get("lead", "")),
                "sections": csecs,
                "verdict": _str(acon.get("verdict"), LIMITS["verdict"], tcon.get("verdict", "")),
                "focus": tcon.get("focus", []),
            }

    # compatibility
    if duo:
        ac = ai.get("compatibility") if isinstance(ai.get("compatibility"), dict) else {}
        tc = tpl.get("compatibility")
        if tc:
            comp = {
                "title": _str(ac.get("title"), 60, tc["title"]),
                "score": tc["score"], "lead": _str(ac.get("lead"), LIMITS["lead"], tc["lead"]),
                "sections": [], "strengths": [], "cautions": [],
                "chips": [], "verdict": _str(ac.get("verdict"), LIMITS["verdict"], tc["verdict"]),
            }
            asec = ac.get("sections") if isinstance(ac.get("sections"), list) else []
            for i, ts in enumerate(tc["sections"]):
                s = asec[i] if i < len(asec) and isinstance(asec[i], dict) else {}
                comp["sections"].append({"heading": _heading(s.get("heading"), LIMITS["section_heading"], ts["heading"]),
                                         "body": _str(s.get("body"), LIMITS["section_body"], ts["body"])})
            for key in ("strengths", "cautions"):
                arr = ac.get(key) if isinstance(ac.get(key), list) and ac.get(key) else tc[key]
                comp[key] = [_gc(x, LIMITS["compat_item"]) for x in arr][:3]
                while len(comp[key]) < 3:
                    comp[key].append(tc[key][len(comp[key]) % len(tc[key])])
            acchips = {c.get("label"): c.get("text") for c in (ac.get("chips") or []) if isinstance(c, dict)}
            tcchips = {c["label"]: c["text"] for c in tc["chips"]}
            comp["chips"] = [{"label": lab, "text": _gc(str(acchips.get(lab) or tcchips.get(lab, "")), LIMITS["chip_text"])} for lab in CHIP_LABELS]
            out["compatibility"] = comp
    return _apply_glossary_all(out)


_AI_BAN_PHRASES = (
    "할 수 있습니다", "할 수도 있습니다", "하는 것이 중요합니다", "뿐만 아니라", "결론적으로",
    "이를 통해", "을 통해", "에 있어", "당신의", "의 경우", "크게 세 가지로", "시사하는 바가",
    "주목할 만하다", "할 때입니다", "핵심은 ", "유일한 해법", "무난한 흐름", "그나마 위안",
    "서두르지 말고", "차근차근", "마음의 여유", "균형을 맞추는", "—", "–", "**",
    "유일한", "비결입니다", "상책입니다", "도움이 됩니다", "것이 좋습니다", "것도 좋은 방법", "핵심 과제",
    "자살", "자해", "목숨", "죽음", "파산", "자멸",
)
_AI_BAD_END_RE = re.compile(r"(해야 합니다|가 필요합니다|이 필요합니다|을 설명합니다|가 판을 잡습니다|기회를 만듭니다)\.$")


def _prose_strings(ch: Dict[str, Any]) -> List[str]:
    """검증용: AI 결과의 고객 노출 산문 문자열 전부."""
    out: List[str] = [ch.get("headline") or ""]
    out += [p for p in (ch.get("preface") or []) if isinstance(p, str)]
    for c in (ch.get("chapters") or []):
        if not isinstance(c, dict):
            continue
        out += [c.get("title") or "", c.get("lead") or "", c.get("verdict") or ""]
        for s in (c.get("sections") or []):
            if isinstance(s, dict):
                out += [s.get("body") or ""]
        out += [x for x in (c.get("cut") or []) if isinstance(x, str)]
        out += [x for x in (c.get("keep") or []) if isinstance(x, str)]
        out += [c2.get("text") or "" for c2 in (c.get("chips") or []) if isinstance(c2, dict)]
    for m in (ch.get("monthly") or []):
        if isinstance(m, dict):
            out += [m.get("summary") or "", m.get("text") or "", m.get("tip") or "", m.get("avoid") or ""]
    for r in (ch.get("roadmap") or []):
        if isinstance(r, dict):
            out += [r.get("text") or "", r.get("action") or ""]
    con = ch.get("consult")
    if isinstance(con, dict):
        out += [con.get("lead") or "", con.get("verdict") or ""]
        for s in (con.get("sections") or []):
            if isinstance(s, dict):
                out += [s.get("body") or ""]
    comp = ch.get("compatibility")
    if isinstance(comp, dict):
        out += [comp.get("lead") or "", comp.get("verdict") or ""]
        for s in (comp.get("sections") or []):
            if isinstance(s, dict):
                out += [s.get("body") or ""]
    return [x for x in out if isinstance(x, str) and x.strip()]


def count_tone_violations(ch: Dict[str, Any]) -> int:
    """금지 문형·AI 티가 남은 개수(재생성 판단용)."""
    n = 0
    for t in _prose_strings(ch):
        for b in _AI_BAN_PHRASES:
            if b in t:
                n += 1
        if _AI_BAD_END_RE.search(t.strip()):
            n += 1
        if t.count("가 아니라") > 1:
            n += 1
    return n


def generate_chapters(order: Dict[str, Any], chart: Dict[str, Any], duo_chart: Optional[Dict[str, Any]] = None,
                      *, dry_run: bool = False, api_key: Optional[str] = None, model: Optional[str] = None,
                      fallback_on_error: bool = True, timeout: int = 120) -> Dict[str, Any]:
    """10챕터 구조 JSON 생성. dry_run=True 또는 키 없음 → 오프라인 결정론 템플릿."""
    template = generate_template(order, chart, duo_chart)
    key = api_key or os.environ.get("GEMINI_API_KEY") or ""
    mdl = model or os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash"
    if dry_run or not key:
        return template
    duo = duo_chart is not None
    basic = order.get("pkg") == "basic"
    with_consult = bool(basic and template.get("consult"))
    pkg = "duo" if duo else ("basic" if basic else "premium")
    try:
        sysp = build_system_prompt(pkg)
        usrp = _user_prompt(order, chart, duo_chart, template, basic=basic, with_consult=with_consult)
        schema = _gemini_schema(duo, with_consult=with_consult)
        best_ai = None
        best_v = 10 ** 9
        retried = False
        # 톤 재검수 최대 횟수 — duo(2인 48쪽)는 호출 한 번이 길어 최악 시간이 100초를 넘으므로 2회로 제한한다.
        max_attempts = 2 if (duo or order.get("pkg") == "duo") else 3
        for attempt in range(max_attempts):
            try:
                cand = call_gemini(sysp, usrp, schema, api_key=key, model=mdl, timeout=timeout)
            except Exception:
                if best_ai is None:
                    raise
                break
            v = count_tone_violations(cand)
            if v < best_v:
                best_ai, best_v = cand, v
            if v == 0:
                break
            retried = True
        ai, v1 = best_ai, best_v
        out = normalize_result(ai, template, chart, duo=duo, generated_by="gemini", model=mdl)
        out["meta"]["toneViolations"] = v1
        out["meta"]["toneRetried"] = retried
        return out
    except Exception as e:  # noqa: BLE001
        if not fallback_on_error:
            raise
        fb = dict(template)
        fb["meta"] = dict(template["meta"], generated_by="template-fallback", error=str(e)[:200], model=mdl)
        return fb


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="명리단도 AI 챕터 생성기")
    ap.add_argument("--order", help="order JSON 파일 (또는 -)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", help="출력 JSON 경로")
    ap.add_argument("--model", default=None)
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--target-year", type=int, default=None)
    args = ap.parse_args(argv)

    if not args.order:
        ap.error("--order 가 필요합니다")
    raw = sys.stdin.read() if args.order == "-" else open(args.order, encoding="utf-8").read()
    order = json.loads(raw)
    cust = order.get("customer") or order
    chart = M.compute(cust, as_of=args.as_of, target_year=args.target_year or order.get("targetYear"))
    duo_chart = None
    if order.get("partner"):
        duo_chart = M.compute(order["partner"], as_of=args.as_of, target_year=args.target_year or order.get("targetYear"))
    res = generate_chapters(order, chart, duo_chart, dry_run=args.dry_run, model=args.model)
    out = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out)
        print(f"[ai_generator] wrote {args.out} (generated_by={res['meta']['generated_by']}, chapters={len(res['chapters'])}, monthly={len(res['monthly'])}, roadmap={len(res['roadmap'])})")
    else:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
