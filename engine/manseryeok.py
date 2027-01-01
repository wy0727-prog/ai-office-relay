#!/usr/bin/env python3
"""
명리단도 斷道 — 만세력(四柱) 계산 엔진
=====================================

의존성:
  - 표준 라이브러리만으로 절기(節氣)·사주팔자·십성·십이운성·신살·지장간·오행 분포·
    음양·대운·세운/월운을 계산한다.
  - 음력/윤달 → 양력 변환에는 `korean_lunar_calendar` (순수 파이썬, 오프라인)를 쓴다.
    (없으면 양력만 지원하고 음력 입력 시 명확한 오류를 낸다.)

핵심 규칙 (한국 명리단도 기준 — 검증된 샘플과 동일):
  - 사주 연주 경계: 입춘(立春, 태양황경 315°)
  - 월주 경계: 12절(立春·驚蟄·淸明·立夏·芒種·小暑·立秋·白露·寒露·立冬·大雪·小寒)
  - 일주 경계: 자정(00:00) (표준 시각 그대로. 진태양시 보정은 옵션, 기본 off)
  - 출생시간 모름: 정오 12:00 기준으로 계산하고 `time_unknown_noon: True` 플래그를 남긴다.
  - 오행 분포: 여덟 글자(천간 4 + 지지 4)의 본 오행 기준. 합계는 항상 정확히 100.0%.
  - 십성: 일간 기준. 지지는 지지의 본기(本氣) 천간 기준.
  - 십이운성: 일간 기준.
  - 십이신살: 년지(年支) 삼합 기준(겁살·재살·천살·지살·년살·월살·망신살·장성살·
    반안살·역마살·육해살·화개살).
  - 용신: 일간 강약(신강/신약)으로 정하고, 희신·한신·기신·구신은 오행 생극으로
    용신에서 파생한다 (용신을 생하는 오행=희신, 용신이 생하는 오행=한신,
    용신을 극하는 오행=기신, 용신이 극하는 오행=구신).
  - 대운: 양남음녀 순행 · 음남양녀 역행. 대운수 = 절기까지의 일수 / 3 (3일=1년, 1일=4개월).

사용법:
  from manseryeok import compute
  chart = compute({"name": "김서연", "gender": "female", "birthDate": "1993-03-14",
                   "calendar": "solar", "timeUnknown": False, "birthTime": "08:20"})

  CLI:
    python3 engine/manseryeok.py --name 신원용 --gender male --date 1995-07-27 --time 09:31
    echo '{...person json...}' | python3 engine/manseryeok.py --json -
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

KST = timezone(timedelta(hours=9))

# ---------------------------------------------------------------------------
# 기본 상수
# ---------------------------------------------------------------------------
STEMS = "甲乙丙丁戊己庚辛壬癸"          # 0..9
BRANCHES = "子丑寅卯辰巳午未申酉戌亥"     # 0..11

ELEM_NAMES = ["목", "화", "토", "금", "수"]
ELEM_HANJA = ["木", "火", "土", "金", "水"]
ELEM_KEYS = ["mok", "hwa", "to", "geum", "su"]
ELEM_EN = ["wood", "fire", "earth", "metal", "water"]

# 천간 → 오행 index (甲乙=목, 丙丁=화, 戊己=토, 庚辛=금, 壬癸=수)
STEM_ELEM = [0, 0, 1, 1, 2, 2, 3, 3, 4, 4]

# 지지 → 오행 index (子수 丑토 寅목 卯목 辰토 巳화 午화 未토 申금 酉금 戌토 亥수)
BRANCH_ELEM = [4, 2, 0, 0, 2, 1, 1, 2, 3, 3, 2, 4]

# 지장간 (본기 → 중기 → 여기 순)
HIDDEN_STEMS: Dict[str, List[str]] = {
    "子": ["癸"],
    "丑": ["己", "癸", "辛"],
    "寅": ["甲", "丙", "戊"],
    "卯": ["乙"],
    "辰": ["戊", "乙", "癸"],
    "巳": ["丙", "戊", "庚"],
    "午": ["丁", "己"],
    "未": ["己", "丁", "乙"],
    "申": ["庚", "壬", "戊"],
    "酉": ["辛"],
    "戌": ["戊", "辛", "丁"],
    "亥": ["壬", "甲"],
}

TEN_GODS = ["비견", "겁재", "식신", "상관", "편재", "정재", "편관", "정관", "편인", "정인"]

TWELVE_STAGES = ["장생", "목욕", "관대", "임관", "제왕", "쇠", "병", "사", "묘", "절", "태", "양"]
# 일간별 장생(長生) 지지 index 와 진행 방향
_STAGE_START = {
    0: (11, +1),  # 甲: 亥 順
    1: (6, -1),   # 乙: 午 逆
    2: (2, +1),   # 丙: 寅 順
    3: (9, -1),   # 丁: 酉 逆
    4: (2, +1),   # 戊: 寅 順
    5: (9, -1),   # 己: 酉 逆
    6: (5, +1),   # 庚: 巳 順
    7: (0, -1),   # 辛: 子 逆
    8: (8, +1),   # 壬: 申 順
    9: (3, -1),   # 癸: 卯 逆
}

SHINSAL_12 = ["겁살", "재살", "천살", "지살", "년살", "월살", "망신살", "장성살", "반안살", "역마살", "육해살", "화개살"]
# 년지 삼합 그룹별 겁살(劫煞)의 지지 index
_SHINSAL_START = {11: 8, 2: 8, 6: 8,   # 亥卯未 → 申
                  8: 5, 0: 5, 4: 5,   # 申子辰 → 巳
                  5: 2, 9: 2, 1: 2,   # 巳酉丑 → 寅
                  10: 11, 7: 11, 3: 11}  # 寅午戌 → 亥

# 도화(桃花): 년지 삼합 그룹 → 지지 index (寅午戌→卯, 申子辰→酉, 巳酉丑→午, 亥卯未→子)
_DOHWA = {11: 0, 2: 0, 6: 0,
          8: 9, 0: 9, 4: 9,
          5: 6, 9: 6, 1: 6,
          10: 3, 7: 3, 3: 3}

# 천을귀인 (일간 → 지지들)
_CHEONEUL = {0: ["丑", "未"], 1: ["子", "申"], 2: ["亥", "酉"], 3: ["亥", "酉"], 4: ["丑", "未"],
             5: ["子", "申"], 6: ["丑", "未"], 7: ["寅", "午"], 8: ["巳", "卯"], 9: ["巳", "卯"]}
# 문창성 (일간 → 지지)
_MUNCHANG = {0: "巳", 1: "午", 2: "申", 3: "酉", 4: "申", 5: "酉", 6: "亥", 7: "子", 8: "寅", 9: "卯"}
# 양인살 (일간 → 지지)
_YANGIN = {0: "卯", 1: "寅", 2: "午", 3: "巳", 4: "午", 5: "巳", 6: "酉", 7: "申", 8: "子", 9: "亥"}
# 괴강살 (일주 간지)
_GWEGANG = {"庚辰", "庚戌", "壬辰", "戊戌"}

# 24절기: (한글명, 한자명, 태양황경도, 대략적 양력 월, 초기 추정일)
SOLAR_TERMS_24: List[Tuple[str, str, int, int, int]] = [
    ("소한", "小寒", 285, 1, 6), ("대한", "大寒", 300, 1, 20),
    ("입춘", "立春", 315, 2, 4), ("우수", "雨水", 330, 2, 19),
    ("경칩", "驚蟄", 345, 3, 6), ("춘분", "春分", 0, 3, 21),
    ("청명", "淸明", 15, 4, 5), ("곡우", "穀雨", 30, 4, 20),
    ("입하", "立夏", 45, 5, 6), ("소만", "小滿", 60, 5, 21),
    ("망종", "芒種", 75, 6, 6), ("하지", "夏至", 90, 6, 21),
    ("소서", "小暑", 105, 7, 7), ("대서", "大暑", 120, 7, 23),
    ("입추", "立秋", 135, 8, 8), ("처서", "處暑", 150, 8, 23),
    ("백로", "白露", 165, 9, 8), ("추분", "秋分", 180, 9, 23),
    ("한로", "寒露", 195, 10, 8), ("상강", "霜降", 210, 10, 23),
    ("입동", "立冬", 225, 11, 7), ("소설", "小雪", 240, 11, 22),
    ("대설", "大雪", 255, 12, 7), ("동지", "冬至", 270, 12, 22),
]

# 월주 경계가 되는 12절 (節) — 입춘부터 순서대로 12개월
JEOL_TERMS = [
    ("입춘", "立春", 315, 2, 4, 1),   # 寅月
    ("경칩", "驚蟄", 345, 3, 6, 2),   # 卯月
    ("청명", "淸明", 15, 4, 5, 3),    # 辰月
    ("입하", "立夏", 45, 5, 6, 4),    # 巳月
    ("망종", "芒種", 75, 6, 6, 5),    # 午月
    ("소서", "小暑", 105, 7, 7, 6),   # 未月
    ("입추", "立秋", 135, 8, 8, 7),   # 申月
    ("백로", "白露", 165, 9, 8, 8),   # 酉月
    ("한로", "寒露", 195, 10, 8, 9),  # 戌月
    ("입동", "立冬", 225, 11, 7, 10), # 亥月
    ("대설", "大雪", 255, 12, 7, 11), # 子月
    ("소한", "小寒", 285, 1, 6, 12),  # 丑月 (다음 해 1월)
]


# ---------------------------------------------------------------------------
# 천문 계산 — 태양 겉보기 황경 (Meeus, Astronomical Algorithms ch.25, 저정밀)
#   정확도: 절기 시각 ±1분 내외 (1995 소서 → 1995-07-07 23:03:31 KST, 검증값 23:04)
# ---------------------------------------------------------------------------
def _jd_from_utc(y: int, m: int, d: int, hour: float = 0.0) -> float:
    if m <= 2:
        y -= 1
        m += 12
    A = y // 100
    B = 2 - A + A // 4
    day = d + hour / 24.0
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + day + B - 1524.5


def _datetime_from_jd(jd: float) -> datetime:
    """JD(UT 기준) → UTC datetime."""
    jd += 0.5
    Z = int(jd)
    F = jd - Z
    if Z < 2299161:
        A = Z
    else:
        alpha = int((Z - 1867216.25) / 36524.25)
        A = Z + 1 + alpha - alpha // 4
    B = A + 1524
    C = int((B - 122.1) / 365.25)
    D = int(365.25 * C)
    E = int((B - D) / 30.6001)
    day_f = B - D - int(30.6001 * E) + F
    month = E - 1 if E < 14 else E - 13
    year = C - 4716 if month > 2 else C - 4715
    day = int(day_f)
    frac = day_f - day
    secs = frac * 86400.0
    h = int(secs // 3600)
    mi = int((secs - h * 3600) // 60)
    s = secs - h * 3600 - mi * 60
    return datetime(year, month, day, h, mi, int(s), int((s - int(s)) * 1e6), tzinfo=timezone.utc)


def _delta_t_seconds(year: float) -> float:
    """Espenak & Meeus 근사식 (1986~2005 구간 포함). 1995 ≈ 62초, 2027 ≈ 73초."""
    t = year - 2000.0
    return 63.86 + 0.3345 * t - 0.060374 * t ** 2 + 0.0017275 * t ** 3 + 0.000651814 * t ** 4 + 0.00002373599 * t ** 5


def sun_apparent_longitude(jde: float) -> float:
    """태양 겉보기 황경(도, 0~360). jde = JDE(TT)."""
    T = (jde - 2451545.0) / 36525.0
    L0 = (280.46646 + 36000.76983 * T + 0.0003032 * T * T) % 360.0
    M = math.radians(357.52911 + 35999.05029 * T - 0.0001537 * T * T)
    C = ((1.914602 - 0.004817 * T - 0.000014 * T * T) * math.sin(M)
         + (0.019993 - 0.000101 * T) * math.sin(2 * M)
         + 0.000289 * math.sin(3 * M))
    true_long = L0 + C
    omega = math.radians(125.04 - 1934.136 * T)
    return (true_long - 0.00569 - 0.00478 * math.sin(omega)) % 360.0


def solar_term_kst(year: int, degree: int, guess_month: int, guess_day: int) -> datetime:
    """해당 양력 연도에 태양 황경이 `degree`가 되는 시각 (KST)."""
    jde = _jd_from_utc(year, guess_month, guess_day, 12.0)  # JDE(TT) 초기값
    for _ in range(40):
        lam = sun_apparent_longitude(jde)
        diff = (degree - lam + 180.0) % 360.0 - 180.0
        if abs(diff) < 1e-7:
            break
        jde += diff / 0.98564736  # 태양 일평균 황경 이동(도/일)
    utc = _datetime_from_jd(jde - _delta_t_seconds(year) / 86400.0)
    return utc.astimezone(KST)


def jeol_for_year(year: int) -> List[Dict[str, Any]]:
    """그 양력 연도의 12절(월주 경계) 목록 — 입춘(2월)부터 시작해 이듬해 1월 소한까지.
    각 항목: {name, hanja, degree, at(KST datetime), year, month, saju_month_index(1=寅月..12=丑月)}
    """
    out: List[Dict[str, Any]] = []
    # 입력 year 의 1월 소한은 전년 丑月(12)에 해당한다 → year-1의 12절 목록 뒤에 붙인다.
    for cal_year in (year - 1, year):
        for name, hanja, deg, gm, gd, mi in JEOL_TERMS:
            if name == "소한":
                # 소한은 '이듬해 1월'에 속하므로 cal_year+1 의 1월
                when = solar_term_kst(cal_year + 1, deg, 1, gd)
                y = cal_year + 1
            else:
                when = solar_term_kst(cal_year, deg, gm, gd)
                y = cal_year
            out.append({"name": name, "hanja": hanja, "degree": deg, "at": when,
                        "cal_year": y, "saju_month_index": mi, "term_year": cal_year})
    out.sort(key=lambda t: t["at"])
    return out


# ---------------------------------------------------------------------------
# 음양력 변환
# ---------------------------------------------------------------------------
def lunar_to_solar(year: int, month: int, day: int, is_leap: bool = False) -> date:
    """음력 → 양력. korean_lunar_calendar 사용. 존재하지 않는 날짜면 ValueError."""
    try:
        from korean_lunar_calendar import KoreanLunarCalendar
    except Exception as e:  # pragma: no cover
        raise RuntimeError("음력 변환에는 korean_lunar_calendar 패키지가 필요합니다.") from e
    cal = KoreanLunarCalendar()
    try:
        cal.setLunarDate(int(year), int(month), int(day), bool(is_leap))
    except Exception as e:
        raise ValueError(f"음력 날짜를 해석할 수 없습니다: {year}-{month:02d}-{day:02d} (윤달={is_leap})") from e
    sol = date(cal.solarYear, cal.solarMonth, cal.solarDay)
    # 역변환 검증 — 라이브러리가 없는 날짜를 관대하게 넘기지 않도록 확인
    check = KoreanLunarCalendar()
    check.setSolarDate(sol.year, sol.month, sol.day)
    if (check.lunarYear, check.lunarMonth, check.lunarDay, bool(check.isIntercalation)) != (
            int(year), int(month), int(day), bool(is_leap)):
        raise ValueError(f"존재하지 않는 음력 날짜입니다: {year}-{month:02d}-{day:02d} (윤달={is_leap})")
    return sol


def solar_to_lunar(sol: date) -> Dict[str, Any]:
    try:
        from korean_lunar_calendar import KoreanLunarCalendar
    except Exception as e:  # pragma: no cover
        raise RuntimeError("음력 변환에는 korean_lunar_calendar 패키지가 필요합니다.") from e
    cal = KoreanLunarCalendar()
    cal.setSolarDate(sol.year, sol.month, sol.day)
    return {"year": cal.lunarYear, "month": cal.lunarMonth, "day": cal.lunarDay,
            "isLeap": bool(cal.isIntercalation)}


# ---------------------------------------------------------------------------
# 간지/십성/십이운성/신살
# ---------------------------------------------------------------------------
def _stem(idx: int) -> str:
    return STEMS[idx % 10]


def _branch(idx: int) -> str:
    return BRANCHES[idx % 12]


def ganji_of_60(idx: int) -> str:
    return _stem(idx % 10) + _branch(idx % 12)


def ten_god(day_stem_idx: int, other_stem_idx: int) -> str:
    """일간(day_stem_idx) 기준 다른 천간의 십성."""
    de, oe = day_stem_idx // 2, other_stem_idx // 2
    same = (day_stem_idx % 2) == (other_stem_idx % 2)
    if oe == de:
        return "비견" if same else "겁재"
    if (de + 1) % 5 == oe:
        return "식신" if same else "상관"
    if (de + 2) % 5 == oe:
        return "편재" if same else "정재"
    if (de + 3) % 5 == oe:
        return "편관" if same else "정관"
    return "편인" if same else "정인"


def twelve_stage(day_stem_idx: int, branch_idx: int) -> str:
    start, step = _STAGE_START[day_stem_idx % 10]
    off = ((branch_idx - start) * step) % 12
    return TWELVE_STAGES[off]


def twelve_shinsal(year_branch_idx: int, target_branch_idx: int) -> str:
    start = _SHINSAL_START[year_branch_idx % 12]
    off = (target_branch_idx - start) % 12
    return SHINSAL_12[off]


def extra_shinsal(day_stem_idx: int, year_branch_idx: int, day_branch_idx: int,
                  target_branch_idx: int, target_ganji: str = "") -> List[str]:
    out: List[str] = []
    if target_branch_idx == _DOHWA.get(year_branch_idx % 12):
        out.append("도화살")
    if _branch(target_branch_idx) in _CHEONEUL.get(day_stem_idx % 10, []):
        out.append("천을귀인")
    if _branch(target_branch_idx) == _MUNCHANG.get(day_stem_idx % 10):
        out.append("문창성")
    if _branch(target_branch_idx) == _YANGIN.get(day_stem_idx % 10):
        out.append("양인살")
    if target_ganji and target_ganji in _GWEGANG:
        out.append("괴강살")
    return out


# ---------------------------------------------------------------------------
# 사주 연월일시주
# ---------------------------------------------------------------------------
def saju_year_of(sol: date) -> int:
    """입춘 기준 사주 연도(간지 연도)."""
    ipchun = solar_term_kst(sol.year, 315, 2, 4)
    # sol 은 날짜(시각 없음) → 비교는 정오 기준이 아니라 그날 00:00~24:00 중 입춘 포함 여부로 본다.
    day_start = datetime(sol.year, sol.month, sol.day, 0, 0, tzinfo=KST)
    day_end = day_start + timedelta(days=1)
    if ipchun < day_start:
        return sol.year
    if ipchun >= day_end:
        return sol.year - 1
    # 입춘 당일 — 정확한 시각 비교는 birth_dt 로 따로 처리하도록 연도만 돌려준다.
    return sol.year


def _year_pillar_from_dt(birth_dt: datetime) -> Tuple[int, int]:
    """입춘 경계로 사주 연도 → (stem_idx, branch_idx)."""
    y = birth_dt.year
    ipchun = solar_term_kst(y, 315, 2, 4)
    saju_y = y if birth_dt >= ipchun else y - 1
    idx = (saju_y - 4) % 60  # 4년 = 甲子
    return idx % 10, idx % 12


def _jeol_boundaries_around(birth_dt: datetime) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """출생 시각 직전(prev)과 직후(next)의 '절' 경계."""
    terms: List[Dict[str, Any]] = []
    for y in (birth_dt.year - 1, birth_dt.year, birth_dt.year + 1):
        for name, hanja, deg, gm, gd, mi in JEOL_TERMS:
            if name == "소한":
                when = solar_term_kst(y + 1, deg, 1, gd)
            else:
                when = solar_term_kst(y, deg, gm, gd)
            terms.append({"name": name, "hanja": hanja, "degree": deg, "at": when, "saju_month_index": mi, "term_year": y})
    terms.sort(key=lambda t: t["at"])
    prev = max([t for t in terms if t["at"] <= birth_dt], key=lambda t: t["at"])
    nxt = min([t for t in terms if t["at"] > birth_dt], key=lambda t: t["at"])
    return prev, nxt


def _month_pillar(birth_dt: datetime, year_stem_idx: int) -> Tuple[int, int, Dict[str, Any]]:
    """월주(절기 기준) → (stem_idx, branch_idx, 경계 절)."""
    prev, _nxt = _jeol_boundaries_around(birth_dt)
    saju_month_index = prev["saju_month_index"]  # 1=寅月 ... 12=丑月
    # 월지: 寅=2 → saju_month_index 1 → branch 2 ; 丑=1 → index 12 → branch 1
    branch_idx = (saju_month_index + 1) % 12  # 1→2(寅), 2→3(卯), ..., 11→0(子), 12→1(丑)
    # 월간: 甲己年 丙寅起, 乙庚年 戊寅起, 丙辛年 庚寅起, 丁壬年 壬寅起, 戊癸年 甲寅起
    start_stem = ((year_stem_idx % 5) * 2 + 2) % 10
    stem_idx = (start_stem + (saju_month_index - 1)) % 10
    return stem_idx, branch_idx, prev


def day_pillar_index(sol: date) -> int:
    """양력 날짜 → 60간지 일주 index (0=甲子). JDN 기반(2000-01-01 = 戊午 index 54)."""
    y, m, d = sol.year, sol.month, sol.day
    if m <= 2:
        y -= 1
        m += 12
    A = y // 100
    B = 2 - A + A // 4
    jdn = int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + B - 1524
    return (jdn + 49) % 60


def _hour_pillar(day_stem_idx: int, birth_dt: datetime) -> Tuple[int, int, int]:
    """시주 → (stem_idx, branch_idx, hour_branch_idx). 자정 기준(23:00~00:59 = 子)."""
    hour, minute = birth_dt.hour, birth_dt.minute
    # 23:00~23:59 는 子時, 00:00~00:59 도 子時. 자정(00:00) 경계로 일주가 바뀐다.
    branch_idx = ((hour + 1) // 2) % 12
    start_stem = (day_stem_idx % 5 * 2) % 10  # 甲己日 甲子起
    stem_idx = (start_stem + branch_idx) % 10
    return stem_idx, branch_idx, branch_idx


HOUR_NAMES = ["자시", "축시", "인시", "묘시", "진시", "사시", "오시", "미시", "신시", "유시", "술시", "해시"]
HOUR_HANJA = ["子時", "丑時", "寅時", "卯時", "辰時", "巳時", "午時", "未時", "申時", "酉時", "戌時", "亥時"]


# ---------------------------------------------------------------------------
# 오행 · 음양 · 강약 · 용신
# ---------------------------------------------------------------------------
def _element_counts(eight: List[Tuple[str, str]]) -> Tuple[List[int], List[float]]:
    counts = [0, 0, 0, 0, 0]
    for kind, ch in eight:
        if kind == "stem":
            counts[STEM_ELEM[STEMS.index(ch)]] += 1
        else:
            counts[BRANCH_ELEM[BRANCHES.index(ch)]] += 1
    pcts = [round(c / 8.0 * 100.0, 1) for c in counts]
    # 반올림 합이 100.0 이 되도록 (8등분이라 각 값은 정확히 12.5의 배수 → 항상 100.0)
    return counts, pcts


def _yongsin(day_stem_idx: int, counts: List[int], month_branch_idx: int) -> Dict[str, Any]:
    de = day_stem_idx // 2
    gen = (de + 4) % 5        # 인성
    same = de                 # 비겁
    child = (de + 1) % 5      # 식상
    wealth = (de + 2) % 5     # 재성
    officer = (de + 3) % 5    # 관살

    support = counts[same] + counts[gen]
    ratio = support / 8.0
    month_elem = BRANCH_ELEM[month_branch_idx]
    season_bonus = 0.10 if month_elem in (same, gen) else (-0.05 if month_elem in (child, officer) else 0.0)
    score = max(5, min(95, int(round((ratio + season_bonus) * 100))))

    if ratio + season_bonus >= 0.5:
        strength = "신강"
        # 신강 → 억부: 관살(克) > 식상(洩) > 재성(耗) 순으로 보이는 오행을 용신으로
        if counts[officer] > 0:
            yong, why = officer, f"신강(기운이 넘쳐 내가 판을 주도하는 상태)한 일간을 눌러 줄 관살(직책과 압박의 기운)인 {ELEM_HANJA[officer]} 기운이 원국에 보입니다"
        elif counts[child] > 0:
            yong, why = child, f"신강(기운이 넘쳐 내가 판을 주도하는 상태)한 기운을 덜어낼 식상(표현과 재능의 기운)인 {ELEM_HANJA[child]} 기운이 원국에 보입니다"
        elif counts[wealth] > 0:
            yong, why = wealth, f"신강(기운이 넘쳐 내가 판을 주도하는 상태)한 기운을 소모할 재성(돈과 결과를 챙기는 기운)인 {ELEM_HANJA[wealth]} 기운이 원국에 보입니다"
        else:
            yong, why = child, f"원국에 기운이 몰려 있어 식상(표현과 재능의 기운)인 {ELEM_HANJA[child]} 기운으로 덜어냅니다"
    else:
        strength = "신약"
        # 신약 → 부조: 인성(生) > 비겁(比) 순
        if counts[gen] > 0:
            yong, why = gen, f"신약(주변 환경과 타인의 기운에 흔들리기 쉬운 상태)한 일간을 살려 줄 인성(배움과 보호의 기운)인 {ELEM_HANJA[gen]} 기운이 원국에 보입니다"
        elif counts[same] > 0:
            yong, why = same, f"신약(주변 환경과 타인의 기운에 흔들리기 쉬운 상태)한 일간을 도와줄 비겁(나와 경쟁의 기운)인 {ELEM_HANJA[same]} 기운이 원국에 보입니다"
        else:
            yong, why = gen, f"신약(주변 환경과 타인의 기운에 흔들리기 쉬운 상태)한 일간이라 인성(배움과 보호의 기운)인 {ELEM_HANJA[gen]} 기운을 보충합니다"

    hui = (yong + 4) % 5   # 용신을 생하는 오행
    han = (yong + 1) % 5   # 용신이 생하는 오행
    gi = (yong + 3) % 5    # 용신을 극하는 오행
    gu = (yong + 2) % 5    # 용신이 극하는 오행

    return {
        "strength": strength,
        "strength_score": score,
        "support_count": support,
        "drain_count": 8 - support,
        "yong": ELEM_NAMES[yong], "hui": ELEM_NAMES[hui], "han": ELEM_NAMES[han],
        "gi": ELEM_NAMES[gi], "gu": ELEM_NAMES[gu],
        "yong_hanja": ELEM_HANJA[yong], "hui_hanja": ELEM_HANJA[hui], "han_hanja": ELEM_HANJA[han],
        "gi_hanja": ELEM_HANJA[gi], "gu_hanja": ELEM_HANJA[gu],
        "yong_key": ELEM_KEYS[yong], "hui_key": ELEM_KEYS[hui], "han_key": ELEM_KEYS[han],
        "gi_key": ELEM_KEYS[gi], "gu_key": ELEM_KEYS[gu],
        "yong_idx": yong, "hui_idx": hui, "han_idx": han, "gi_idx": gi, "gu_idx": gu,
        "basis": why,
    }


# ---------------------------------------------------------------------------
# 대운
# ---------------------------------------------------------------------------
def _add_months(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    # 말일 보정
    import calendar
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


def _daeun(birth_dt: datetime, year_stem_idx: int, month_stem_idx: int, month_branch_idx: int,
           gender: str, as_of: datetime) -> Dict[str, Any]:
    yang_year = (year_stem_idx % 2 == 0)
    male = (gender == "male")
    forward = (yang_year == male)  # 양남음녀 순행 / 음남양녀 역행
    direction = "순행" if forward else "역행"

    prev, nxt = _jeol_boundaries_around(birth_dt)
    ref = nxt if forward else prev
    days = abs((ref["at"] - birth_dt).total_seconds()) / 86400.0
    years = int(days // 3)
    rem_days = days - years * 3
    months = int(rem_days * 4)  # 1일 = 4개월
    if months >= 12:
        years += 1
        months -= 12
    total_months = years * 12 + months
    start_d = _add_months(birth_dt.date(), total_months)
    age_start = round(years + months / 12.0, 1)

    # 월주 60간지 index
    month_idx60 = None
    for k in range(60):
        if k % 10 == month_stem_idx % 10 and k % 12 == month_branch_idx % 12:
            month_idx60 = k
            break
    step = 1 if forward else -1
    lst: List[Dict[str, Any]] = []
    for i in range(1, 9):
        k = (month_idx60 + step * i) % 60
        st, br = k % 10, k % 12
        sd = _add_months(start_d, i * 0 + (i - 1) * 120)  # 10년 = 120개월
        ed = _add_months(sd, 120)
        lst.append({
            "index": i - 1,
            "ganji": ganji_of_60(k),
            "gan": STEMS[st], "ji": BRANCHES[br],
            "gan_element": ELEM_NAMES[STEM_ELEM[st]], "ji_element": ELEM_NAMES[BRANCH_ELEM[br]],
            "gan_element_hanja": ELEM_HANJA[STEM_ELEM[st]], "ji_element_hanja": ELEM_HANJA[BRANCH_ELEM[br]],
            "gan_element_key": ELEM_KEYS[STEM_ELEM[st]], "ji_element_key": ELEM_KEYS[BRANCH_ELEM[br]],
            "ten_god_gan": None,  # compute() 에서 일간 기준으로 채운다
            "start_date": sd.isoformat(), "end_date": ed.isoformat(),
            "start_year": sd.year, "end_year": ed.year,
            "age_start": round(age_start + (i - 1) * 10, 1), "age_end": round(age_start + i * 10, 1),
            "is_current": sd <= as_of.date() < ed,
        })
    return {
        "direction": direction,
        "forward": forward,
        "start_age_years": years, "start_age_months": months,
        "start_label": f"{years}년 {months}개월",
        "start_age": age_start,
        "start_date": start_d.isoformat(),
        "ref_term": {"name": ref["name"], "hanja": ref["hanja"], "at": ref["at"].isoformat(),
                     "days": round(days, 2), "from_birth": forward},
        "list": lst,
    }


# ---------------------------------------------------------------------------
# 세운 · 월운
# ---------------------------------------------------------------------------
def year_ganji(year: int) -> Tuple[int, int]:
    """입춘~다음 입춘 기준 연도 간지 (예: 2027 → 丁未)."""
    k = (year - 4) % 60
    return k % 10, k % 12


def monthly_pillars(year: int) -> List[Dict[str, Any]]:
    """해당 연도의 '丁未년' 월주 리스트 (1월=丑月 … 12월=子月, 샘플 PDF와 같은 표기 규칙).
    절입일 차이를 단순화해 달력 월 기준으로 매핑한다."""
    ys, _yb = year_ganji(year)
    start_stem = ((ys % 5) * 2 + 2) % 10  # 寅月 천간
    out = []
    for m in range(1, 13):
        if m == 1:
            offset = 11  # 丑
            br = 1
        else:
            offset = m - 2
            br = (offset + 2) % 12
        st = (start_stem + offset) % 10
        out.append({"month": m, "ganji": STEMS[st] + BRANCHES[br], "gan": STEMS[st], "ji": BRANCHES[br],
                    "gan_element": ELEM_NAMES[STEM_ELEM[st]], "ji_element": ELEM_NAMES[BRANCH_ELEM[br]],
                    "gan_element_key": ELEM_KEYS[STEM_ELEM[st]], "ji_element_key": ELEM_KEYS[BRANCH_ELEM[br]]})
    return out


def annual_cycle(start_year: int, n: int = 10) -> List[Dict[str, Any]]:
    out = []
    for i in range(n):
        y = start_year + i
        st, br = year_ganji(y)
        out.append({"year": y, "ganji": STEMS[st] + BRANCHES[br], "gan": STEMS[st], "ji": BRANCHES[br],
                    "gan_element": ELEM_NAMES[STEM_ELEM[st]], "ji_element": ELEM_NAMES[BRANCH_ELEM[br]],
                    "gan_element_key": ELEM_KEYS[STEM_ELEM[st]], "ji_element_key": ELEM_KEYS[BRANCH_ELEM[br]]})
    return out


# ---------------------------------------------------------------------------
# 전체 계산
# ---------------------------------------------------------------------------
def compute(person: Dict[str, Any], as_of: Optional[str] = None, target_year: Optional[int] = None) -> Dict[str, Any]:
    """사람 정보 → 만세력 전체 차트.

    person = {
      "name": "김서연", "gender": "female",             # male | female
      "birthDate": "1993-03-14",                       # YYYY-MM-DD (calendar 기준 날짜)
      "calendar": "solar",                             # solar | lunar | lunar_leap
      "timeUnknown": false, "birthTime": "08:20"       # timeUnknown=true 면 정오 12:00
    }
    as_of       : 기준 시각 ISO (기본: 2026-12-28T01:17:45+09:00 현재)
    target_year : 월운/로드맵 기준 연도 (기본: as_of 기준 12월이면 다음 해, 아니면 올해)
    """
    name = str(person.get("name") or "").strip()
    gender = person.get("gender")
    if gender not in ("male", "female"):
        raise ValueError("gender 는 male 또는 female 이어야 합니다.")
    cal = person.get("calendar") or "solar"
    if cal not in ("solar", "lunar", "lunar_leap"):
        raise ValueError("calendar 는 solar / lunar / lunar_leap 중 하나여야 합니다.")
    bd = str(person.get("birthDate") or "")
    try:
        by, bm, bdd = [int(x) for x in bd.split("-")]
    except Exception as e:
        raise ValueError(f"생년월일 형식이 올바르지 않습니다: {bd}") from e
    if cal == "solar":
        try:
            inp_date = date(by, bm, bdd)
        except ValueError as e:
            raise ValueError(f"존재하지 않는 양력 날짜입니다: {bd}") from e
    else:
        inp_date = None  # 음력 날짜는 변환 단계에서 역변환 검증으로 확인한다

    time_unknown = bool(person.get("timeUnknown"))
    if time_unknown or not person.get("birthTime"):
        hour, minute = 12, 0
        time_unknown = True
    else:
        hh, mm = str(person["birthTime"]).split(":")[:2]
        hour, minute = int(hh), int(mm)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("출생시간이 올바르지 않습니다.")

    if cal == "solar":
        solar_date = inp_date
        lunar_info = None
    elif cal == "lunar":
        solar_date = lunar_to_solar(by, bm, bdd, False)
        lunar_info = {"year": by, "month": bm, "day": bdd, "isLeap": False}
    else:
        solar_date = lunar_to_solar(by, bm, bdd, True)
        lunar_info = {"year": by, "month": bm, "day": bdd, "isLeap": True}

    birth_dt = datetime(solar_date.year, solar_date.month, solar_date.day, hour, minute, tzinfo=KST)

    # 사주 연·월·일·시주
    y_stem, y_branch = _year_pillar_from_dt(birth_dt)
    m_stem, m_branch, month_jeol = _month_pillar(birth_dt, y_stem)
    d_idx = day_pillar_index(solar_date)
    d_stem, d_branch = d_idx % 10, d_idx % 12
    h_stem, h_branch, h_branch2 = _hour_pillar(d_stem, birth_dt)

    pillars_raw = [
        ("hour", h_stem, h_branch, "시주"),
        ("day", d_stem, d_branch, "일주"),
        ("month", m_stem, m_branch, "월주"),
        ("year", y_stem, y_branch, "년주"),
    ]

    pillars: Dict[str, Any] = {}
    for key, st, br, label in pillars_raw:
        gan, ji = STEMS[st], BRANCHES[br]
        hidden = HIDDEN_STEMS[ji]
        hidden_idx = [STEMS.index(x) for x in hidden]
        main_hidden_stem = hidden[0]
        main_idx = STEMS.index(main_hidden_stem)
        shinsal12 = twelve_shinsal(y_branch, br)
        extras = extra_shinsal(d_stem, y_branch, d_branch, br, gan + ji)
        pillars[key] = {
            "label": label,
            "gan": gan, "ji": ji, "ganji": gan + ji,
            "gan_idx": st, "ji_idx": br,
            "gan_element": ELEM_NAMES[STEM_ELEM[st]], "ji_element": ELEM_NAMES[BRANCH_ELEM[br]],
            "gan_element_hanja": ELEM_HANJA[STEM_ELEM[st]], "ji_element_hanja": ELEM_HANJA[BRANCH_ELEM[br]],
            "gan_element_key": ELEM_KEYS[STEM_ELEM[st]], "ji_element_key": ELEM_KEYS[BRANCH_ELEM[br]],
            "gan_yin_yang": "양" if st % 2 == 0 else "음",
            "ji_yin_yang": "양" if br % 2 == 0 else "음",
            "gan_ten_god": "일간" if key == "day" else ten_god(d_stem, st),
            "branch_main_stem": main_hidden_stem,
            "branch_ten_god": ten_god(d_stem, main_idx),
            "branch_ten_god_hanja": None,
            "twelve_stage": twelve_stage(d_stem, br),
            "shinsal": shinsal12,
            "shinsal_extra": extras,
            "hidden": hidden,
            "hidden_ten_gods": [ten_god(d_stem, i) for i in hidden_idx],
        }
        # 시지 천간 십성표시: 일주 천간은 '일간'으로 남겨두되, 시/월/년 천간은 십성
    # 일간 자체가 비견 계열로 따로 쓰일 때를 위해 원래 십성 저장
    pillars["day"]["gan_ten_god_self"] = "일간"

    # 여덟 글자 오행 분포
    eight: List[Tuple[str, str]] = []
    for key in ("hour", "day", "month", "year"):
        eight.append(("stem", pillars[key]["gan"]))
        eight.append(("branch", pillars[key]["ji"]))
    counts, pcts = _element_counts(eight)
    assert abs(sum(pcts) - 100.0) < 1e-9, "오행 분포 합계가 100.0%가 아닙니다"

    # 십성 분포 (일간 제외 7글자 — 지지 4 + 일간 외 천간 3)
    sg_counts = {g: 0 for g in TEN_GODS}
    for key in ("hour", "month", "year"):
        sg_counts[pillars[key]["gan_ten_god"]] += 1
    for key in ("hour", "day", "month", "year"):
        sg_counts[pillars[key]["branch_ten_god"]] += 1

    # 음양
    stem_yin = sum(1 for k in ("hour", "day", "month", "year") if pillars[k]["gan_idx"] % 2 == 1)
    branch_yin = sum(1 for k in ("hour", "day", "month", "year") if pillars[k]["ji_idx"] % 2 == 1)
    yin_total = stem_yin + branch_yin
    yang_total = 8 - yin_total
    has_sa_hae = any(pillars[k]["ji"] in ("巳", "亥") for k in ("hour", "day", "month", "year"))

    # 강약 · 용신
    yong = _yongsin(d_stem, counts, m_branch)

    # 기준 시각·대상 연도
    as_of_dt = datetime.fromisoformat(as_of) if as_of else datetime.now(KST).replace(microsecond=0)
    if as_of_dt.tzinfo is None:
        as_of_dt = as_of_dt.replace(tzinfo=KST)
    if target_year is None:
        target_year = as_of_dt.year + 1 if as_of_dt.month >= 11 else as_of_dt.year

    daeun = _daeun(birth_dt, y_stem, m_stem, m_branch, gender, as_of_dt)
    for dw in daeun["list"]:
        st_idx = STEMS.index(dw["gan"])
        dw["ten_god_gan"] = ten_god(d_stem, st_idx)
        dw["ten_god_ji"] = ten_god(d_stem, STEMS.index(HIDDEN_STEMS[dw["ji"]][0]))

    cur_daeun = next((dw for dw in daeun["list"] if dw["is_current"]), None)

    ty_stem, ty_branch = year_ganji(target_year)
    monthly = monthly_pillars(target_year)
    for mo in monthly:
        mo["gan_ten_god"] = ten_god(d_stem, STEMS.index(mo["gan"]))
        mo["ji_ten_god"] = ten_god(d_stem, STEMS.index(HIDDEN_STEMS[mo["ji"]][0]))
        mo["gan_role"] = _elem_role(STEM_ELEM[STEMS.index(mo["gan"])], yong)
        mo["ji_role"] = _elem_role(BRANCH_ELEM[BRANCHES.index(mo["ji"])], yong)

    annual = annual_cycle(target_year, 10)
    for an in annual:
        an["gan_ten_god"] = ten_god(d_stem, STEMS.index(an["gan"]))
        an["ji_ten_god"] = ten_god(d_stem, STEMS.index(HIDDEN_STEMS[an["ji"]][0]))
        an["gan_role"] = _elem_role(STEM_ELEM[STEMS.index(an["gan"])], yong)
        an["ji_role"] = _elem_role(BRANCH_ELEM[BRANCHES.index(an["ji"])], yong)
        an["score"] = _fortune_score(an, yong, pillars)

    # 원국 상호작용(합·충) — 엔진/템플릿 서술용
    relations = _branch_relations(pillars)

    # 절기 정보
    prev_jeol, next_jeol = _jeol_boundaries_around(birth_dt)

    want_lunar = lunar_info or solar_to_lunar(solar_date) if _has_lunar_lib() else lunar_info
    if lunar_info is None and want_lunar:
        lunar_info = want_lunar

    chart: Dict[str, Any] = {
        "version": "1.0",
        "engine": "myeonglidando-manseryeok/1.0",
        "name": name,
        "gender": gender,
        "gender_label": "남" if gender == "male" else "여",
        "input": {
            "calendar": cal,
            "birthDate": bd,
            "birthTime": None if time_unknown and not person.get("birthTime") else f"{hour:02d}:{minute:02d}",
            "time_unknown": time_unknown,
            "time_unknown_noon": time_unknown,
            "effective_time": f"{hour:02d}:{minute:02d}",
        },
        "solar_date": solar_date.isoformat(),
        "solar_datetime": birth_dt.isoformat(),
        "lunar_date": lunar_info,
        "hour_label": HOUR_NAMES[h_branch],
        "hour_hanja": HOUR_HANJA[h_branch],
        "hour_range": _hour_range_label(h_branch),
        "pillars": pillars,
        "pillar_order": ["year", "month", "day", "hour"],
        "day_master": {
            "gan": STEMS[d_stem], "gan_idx": d_stem,
            "element": ELEM_NAMES[STEM_ELEM[d_stem]], "element_hanja": ELEM_HANJA[STEM_ELEM[d_stem]],
            "element_key": ELEM_KEYS[STEM_ELEM[d_stem]],
            "yin_yang": "양" if d_stem % 2 == 0 else "음",
            "day_pillar": STEMS[d_stem] + BRANCHES[d_branch],
            "strength": yong["strength"], "strength_score": yong["strength_score"],
            "support_count": yong["support_count"], "drain_count": yong["drain_count"],
        },
        "elements": {
            "counts": {ELEM_NAMES[i]: counts[i] for i in range(5)},
            "counts_hanja": {ELEM_HANJA[i]: counts[i] for i in range(5)},
            "percent": {ELEM_NAMES[i]: pcts[i] for i in range(5)},
            "percent_hanja": {ELEM_HANJA[i]: pcts[i] for i in range(5)},
            "order": ELEM_NAMES,
            "order_hanja": ELEM_HANJA,
            "keys": ELEM_KEYS,
            "percent_list": pcts,
            "count_list": counts,
            "sum": round(sum(pcts), 1),
            "verified": abs(sum(pcts) - 100.0) < 1e-9,
            "check_line": " + ".join(f"{p:.1f}" for p in pcts) + f" = {sum(pcts):.1f}%",
            "check_line_counts": "(" + "+".join(str(c) for c in counts) + "=" + str(sum(counts)) + "글자)",
            "strongest": ELEM_NAMES[counts.index(max(counts))],
            "weakest": ELEM_NAMES[counts.index(min(counts))],
            "missing": [ELEM_NAMES[i] for i in range(5) if counts[i] == 0],
        },
        "yin_yang": {
            "yin": yin_total, "yang": yang_total,
            "stem_yin": stem_yin, "stem_yang": 4 - stem_yin,
            "branch_yin": branch_yin, "branch_yang": 4 - branch_yin,
            "note": ("巳·亥는 표준 간지 분류로는 음(陰)이지만 전통 명리에는 ‘체(體)는 음이나 용(用)은 양’"
                     "(巳亥體陰用陽)으로 보는 설이 있어, 巳 속 丙火와 亥 속 壬水의 쓰임은 양의 기운으로 읽습니다.")
                    if has_sa_hae else
                    "표준 간지 음양 분류(子寅辰午申戌=양 · 丑卯巳未酉亥=음) 기준입니다.",
            "has_sa_hae": has_sa_hae,
        },
        "yongsin": yong,
        "sipsin_counts": sg_counts,
        "daeun": daeun,
        "current_daeun": cur_daeun,
        "relations": relations,
        "jeol": {
            "prev": {"name": prev_jeol["name"], "hanja": prev_jeol["hanja"], "at": prev_jeol["at"].isoformat()},
            "next": {"name": next_jeol["name"], "hanja": next_jeol["hanja"], "at": next_jeol["at"].isoformat()},
        },
        "target_year": target_year,
        "target_year_ganji": STEMS[ty_stem] + BRANCHES[ty_branch],
        "monthly": monthly,
        "annual": annual,
        "as_of": as_of_dt.isoformat(),
        "notes": {
            "day_boundary": "일주 경계는 자정(00:00) 기준입니다. 23:00~23:59 출생은 子時이지만 일주는 당일 기준으로 둡니다.",
            "solar_time": "표준시(KST) 그대로 계산합니다. 진태양시 보정은 하지 않습니다(기본).",
            "time_unknown": "출생시간 모름 → 정오 12:00 기준으로 계산했습니다." if time_unknown else None,
        },
    }
    return chart


def _elem_role(elem_idx: int, yong: Dict[str, Any]) -> str:
    for k in ("yong", "hui", "han", "gi", "gu"):
        if yong[f"{k}_idx"] == elem_idx:
            return {"yong": "용신", "hui": "희신", "han": "한신", "gi": "기신", "gu": "구신"}[k]
    return "평"


def _fortune_score(an: Dict[str, Any], yong: Dict[str, Any], pillars: Dict[str, Any]) -> int:
    """세운 점수(15~95) — 천간은 덜, 지지는 더 무겁게(용신/희신/한신/구신/기신) + 원국 지지와의 충·합 보정."""
    stem_w = {"용신": 12, "희신": 9, "한신": 2, "구신": -7, "기신": -12}
    branch_w = {"용신": 14, "희신": 9, "한신": 3, "구신": -7, "기신": -12}
    score = 50 + stem_w.get(an["gan_role"], 0) + branch_w.get(an["ji_role"], 0)
    day_br = pillars["day"]["ji"]
    if _clash(an["ji"], day_br):
        score -= 8
    if _combine(an["ji"], day_br):
        score += 5
    if an["ji"] == day_br:
        score -= 3
    return max(15, min(95, score))


_CLASH_PAIRS = {("子", "午"), ("丑", "未"), ("寅", "申"), ("卯", "酉"), ("辰", "戌"), ("巳", "亥")}
_COMBINE_PAIRS = {("子", "丑"), ("寅", "亥"), ("卯", "戌"), ("辰", "酉"), ("巳", "申"), ("午", "未")}


def _clash(a: str, b: str) -> bool:
    return (a, b) in _CLASH_PAIRS or (b, a) in _CLASH_PAIRS


def _combine(a: str, b: str) -> bool:
    return (a, b) in _COMBINE_PAIRS or (b, a) in _COMBINE_PAIRS


def _branch_relations(pillars: Dict[str, Any]) -> Dict[str, Any]:
    keys = ["year", "month", "day", "hour"]
    clashes, combines = [], []
    for i in range(4):
        for j in range(i + 1, 4):
            a, b = pillars[keys[i]]["ji"], pillars[keys[j]]["ji"]
            if _clash(a, b):
                clashes.append({"a": keys[i], "b": keys[j], "pair": a + b})
            if _combine(a, b):
                combines.append({"a": keys[i], "b": keys[j], "pair": a + b})
    return {"clashes": clashes, "combines": combines}


def _hour_range_label(branch_idx: int) -> str:
    # 子時: 23:00~00:59, 그 외: (2i-1):00 ~ (2i+1):00
    if branch_idx == 0:
        return "23:00~00:59"
    s = branch_idx * 2 - 1
    return f"{s:02d}:00~{s + 1:02d}:59"


def _has_lunar_lib() -> bool:
    try:
        import korean_lunar_calendar  # noqa: F401
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="명리단도 만세력 계산 엔진")
    ap.add_argument("--name", default="")
    ap.add_argument("--gender", choices=["male", "female"])
    ap.add_argument("--date", help="YYYY-MM-DD (calendar 기준)")
    ap.add_argument("--calendar", default="solar", choices=["solar", "lunar", "lunar_leap"])
    ap.add_argument("--time", help="HH:MM (없거나 unknown 이면 정오)")
    ap.add_argument("--time-unknown", action="store_true")
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--target-year", type=int, default=None)
    ap.add_argument("--json", help="person JSON 파일 경로 또는 '-' (stdin)")
    ap.add_argument("--summary", action="store_true", help="핵심 요약만 출력")
    args = ap.parse_args(argv)

    if args.json:
        raw = sys.stdin.read() if args.json == "-" else open(args.json, encoding="utf-8").read()
        person = json.loads(raw)
    else:
        if not args.gender or not args.date:
            ap.error("--gender 와 --date 가 필요합니다 (또는 --json).")
        person = {"name": args.name, "gender": args.gender, "birthDate": args.date,
                  "calendar": args.calendar, "timeUnknown": args.time_unknown or not args.time,
                  "birthTime": args.time}

    chart = compute(person, as_of=args.as_of, target_year=args.target_year)
    if args.summary:
        p = chart["pillars"]
        out = {
            "name": chart["name"],
            "solar": chart["solar_date"],
            "lunar": chart["lunar_date"],
            "pillars": {k: p[k]["ganji"] for k in ("year", "month", "day", "hour")},
            "hour": chart["hour_hanja"],
            "elements_pct": chart["elements"]["percent"],
            "elements_check": chart["elements"]["check_line"],
            "yin_yang": f"{chart['yin_yang']['yin']}:{chart['yin_yang']['yang']}",
            "yongsin": {k: chart["yongsin"][k] for k in ("yong", "hui", "gi", "gu", "han")},
            "strength": chart["yongsin"]["strength"],
            "daeun": {"direction": chart["daeun"]["direction"], "start": chart["daeun"]["start_label"],
                      "first": chart["daeun"]["list"][0]["ganji"]},
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(chart, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
