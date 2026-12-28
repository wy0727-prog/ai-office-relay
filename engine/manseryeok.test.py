#!/usr/bin/env python3
"""
명리단도 斷道 — 만세력 엔진 단위 테스트

실행:
  cd work/myeonglidando
  python3 engine/manseryeok.test.py        # 표준 출력으로 결과 요약
  pytest engine/manseryeok.test.py -q      # pytest 호환
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import manseryeok as M  # noqa: E402

AS_OF = "2026-12-28T01:17:45+09:00"
TARGET_YEAR = 2027

SHIN = {"name": "신원용", "gender": "male", "birthDate": "1995-07-27", "calendar": "solar",
        "timeUnknown": False, "birthTime": "09:31"}
KIM = {"name": "김서연", "gender": "female", "birthDate": "1993-03-14", "calendar": "solar",
       "timeUnknown": False, "birthTime": "08:20"}


def _chart(person, **kw):
    return M.compute(person, as_of=kw.pop("as_of", AS_OF), target_year=kw.pop("target_year", TARGET_YEAR), **kw)


# ---------------------------------------------------------------------------
# 1. 신원용 님 — 브리프 고정 검증값
# ---------------------------------------------------------------------------
def test_shin_pillars():
    c = _chart(SHIN)
    p = c["pillars"]
    assert (p["year"]["ganji"], p["month"]["ganji"], p["day"]["ganji"], p["hour"]["ganji"]) == (
        "乙亥", "癸未", "己未", "己巳"), [p[k]["ganji"] for k in ("year", "month", "day", "hour")]
    assert c["hour_hanja"] == "巳時"
    assert c["solar_date"] == "1995-07-27"
    assert c["lunar_date"] == {"year": 1995, "month": 6, "day": 30, "isLeap": False}
    assert c["day_master"]["day_pillar"] == "己未"
    assert c["day_master"]["gan"] == "己" and c["day_master"]["element"] == "토"


def test_shin_elements_exactly_100():
    c = _chart(SHIN)
    e = c["elements"]
    assert e["percent"] == {"목": 12.5, "화": 12.5, "토": 50.0, "금": 0.0, "수": 25.0}, e["percent"]
    assert e["counts"] == {"목": 1, "화": 1, "토": 4, "금": 0, "수": 2}, e["counts"]
    assert e["sum"] == 100.0 and e["verified"] is True
    assert e["check_line"] == "12.5 + 12.5 + 50.0 + 0.0 + 25.0 = 100.0%"
    assert e["missing"] == ["금"]


def test_shin_yongsin_five():
    c = _chart(SHIN)
    y = c["yongsin"]
    assert (y["yong"], y["hui"], y["gi"], y["gu"], y["han"]) == ("목", "수", "금", "토", "화"), y
    assert y["strength"] == "신강"


def test_shin_sipsin_stages_shinsal_janggan():
    c = _chart(SHIN)
    p = c["pillars"]
    # 십성 (천간 / 지지 본기)
    assert p["year"]["gan_ten_god"] == "편관" and p["year"]["branch_ten_god"] == "정재"
    assert p["month"]["gan_ten_god"] == "편재" and p["month"]["branch_ten_god"] == "비견"
    assert p["day"]["gan_ten_god"] == "일간" and p["day"]["branch_ten_god"] == "비견"
    assert p["hour"]["gan_ten_god"] == "비견" and p["hour"]["branch_ten_god"] == "정인"
    # 십이운성 (시→일→월→년)
    assert [p[k]["twelve_stage"] for k in ("hour", "day", "month", "year")] == ["제왕", "관대", "관대", "태"]
    # 십이신살 (년지 亥 기준)
    assert [p[k]["shinsal"] for k in ("hour", "day", "month", "year")] == ["역마살", "화개살", "화개살", "지살"]
    # 지장간 (본기 우선)
    assert p["hour"]["hidden"] == ["丙", "戊", "庚"]
    assert p["day"]["hidden"] == ["己", "丁", "乙"]
    assert p["month"]["hidden"] == ["己", "丁", "乙"]
    assert p["year"]["hidden"] == ["壬", "甲"]
    # 십성 분포 (일간 제외 7글자)
    sc = c["sipsin_counts"]
    assert sc["비견"] == 3 and sc["편재"] == 1 and sc["정재"] == 1 and sc["편관"] == 1 and sc["정인"] == 1
    assert sum(sc.values()) == 7


def test_shin_yinyang_and_sahae_note():
    c = _chart(SHIN)
    yy = c["yin_yang"]
    assert yy["yin"] == 8 and yy["yang"] == 0
    assert yy["stem_yin"] == 4 and yy["branch_yin"] == 4
    assert yy["has_sa_hae"] is True
    assert "巳亥體陰用陽" in yy["note"]


def test_shin_daeun():
    c = _chart(SHIN)
    d = c["daeun"]
    assert d["direction"] == "역행"
    assert d["start_age_years"] == 6 and d["start_age_months"] == 5
    assert d["start_label"] == "6년 5개월"
    assert d["ref_term"]["name"] == "소서"
    # 소서 1995-07-07 23:04 → 출생까지 약 19.4일
    assert abs(d["ref_term"]["days"] - 19.44) < 0.05
    ganjis = [x["ganji"] for x in d["list"]]
    assert ganjis[:6] == ["壬午", "辛巳", "庚辰", "己卯", "戊寅", "丁丑"], ganjis
    cur = c["current_daeun"]
    assert cur is not None and cur["ganji"] == "庚辰"
    assert sum(1 for x in d["list"] if x["is_current"]) == 1


# ---------------------------------------------------------------------------
# 2. 두 번째 인물 — 김서연 (1993-03-14 08:20 여, 양력)
# ---------------------------------------------------------------------------
def test_kim_seoyeon_chart():
    c = _chart(KIM)
    p = c["pillars"]
    assert (p["year"]["ganji"], p["month"]["ganji"], p["day"]["ganji"], p["hour"]["ganji"]) == (
        "癸酉", "乙卯", "甲午", "戊辰"), [p[k]["ganji"] for k in ("year", "month", "day", "hour")]
    assert c["hour_hanja"] == "辰時"
    e = c["elements"]
    assert e["counts"] == {"목": 3, "화": 1, "토": 2, "금": 1, "수": 1}, e["counts"]
    assert e["percent"] == {"목": 37.5, "화": 12.5, "토": 25.0, "금": 12.5, "수": 12.5}, e["percent"]
    assert e["sum"] == 100.0 and e["verified"] is True
    assert e["check_line"] == "37.5 + 12.5 + 25.0 + 12.5 + 12.5 = 100.0%"
    yy = c["yin_yang"]
    assert yy["yin"] == 4 and yy["yang"] == 4
    assert yy["has_sa_hae"] is False
    # 일간 甲木 · 신강 · 용신 金
    assert c["day_master"]["day_pillar"] == "甲午"
    assert c["day_master"]["strength"] == "신강"
    y = c["yongsin"]
    assert (y["yong"], y["hui"], y["gi"], y["gu"], y["han"]) == ("금", "토", "화", "목", "수"), y
    # 대운: 癸(음) 여 → 순행, 월주 乙卯 다음 丙辰
    d = c["daeun"]
    assert d["direction"] == "순행"
    assert d["list"][0]["ganji"] == "丙辰"
    # 십성: 癸 정인 / 酉 정관 / 乙 겁재 / 卯 겁재 / 甲 일간 / 午 상관 / 戊 편재 / 辰 편재
    assert p["year"]["gan_ten_god"] == "정인" and p["year"]["branch_ten_god"] == "정관"
    assert p["month"]["gan_ten_god"] == "겁재" and p["month"]["branch_ten_god"] == "겁재"
    assert p["day"]["branch_ten_god"] == "상관"
    assert p["hour"]["gan_ten_god"] == "편재" and p["hour"]["branch_ten_god"] == "편재"
    # 12운성 甲: 酉 태 · 卯 제왕 · 午 사 · 辰 쇠
    assert [p[k]["twelve_stage"] for k in ("hour", "day", "month", "year")] == ["쇠", "사", "제왕", "태"]
    # 십이신살 (년지 酉 → 巳酉丑 그룹): 辰 천살 · 午 년살 · 卯 재살 · 酉 장성살
    assert [p[k]["shinsal"] for k in ("hour", "day", "month", "year")] == ["천살", "년살", "재살", "장성살"]


def test_kim_is_not_shin():
    a, b = _chart(SHIN), _chart(KIM)
    assert a["pillars"]["day"]["ganji"] != b["pillars"]["day"]["ganji"]
    assert a["elements"]["percent"] != b["elements"]["percent"]
    assert a["name"] != b["name"]


# ---------------------------------------------------------------------------
# 3. 음력 · 윤달 변환
# ---------------------------------------------------------------------------
def test_lunar_1995_06_30_equals_solar_1995_07_27():
    assert M.lunar_to_solar(1995, 6, 30, False) == date(1995, 7, 27)
    lunar_person = dict(SHIN, birthDate="1995-06-30", calendar="lunar")
    c_lunar = _chart(lunar_person)
    c_solar = _chart(SHIN)
    assert c_lunar["solar_date"] == "1995-07-27"
    for k in ("year", "month", "day", "hour"):
        assert c_lunar["pillars"][k]["ganji"] == c_solar["pillars"][k]["ganji"]
    assert c_lunar["elements"]["percent"] == c_solar["elements"]["percent"]
    assert c_lunar["lunar_date"] == {"year": 1995, "month": 6, "day": 30, "isLeap": False}


def test_lunar_leap_2020_04_01():
    sol = M.lunar_to_solar(2020, 4, 1, True)
    assert sol == date(2020, 5, 23), sol
    c = _chart({"name": "윤달테스트", "gender": "female", "birthDate": "2020-04-01",
                "calendar": "lunar_leap", "timeUnknown": False, "birthTime": "06:00"})
    assert c["solar_date"] == "2020-05-23"
    assert c["lunar_date"] == {"year": 2020, "month": 4, "day": 1, "isLeap": True}
    assert c["pillars"]["year"]["ganji"] == "庚子"
    assert c["pillars"]["month"]["ganji"] == "辛巳"
    assert c["pillars"]["hour"]["ganji"] == "辛卯"  # 06:00 卯時


def test_invalid_lunar_rejected():
    for bd, cal in [("1995-02-31", "lunar"), ("2021-04-01", "lunar_leap"), ("1995-13-01", "lunar")]:
        try:
            _chart({"name": "X", "gender": "male", "birthDate": bd, "calendar": cal, "timeUnknown": True})
        except ValueError:
            continue
        raise AssertionError(f"존재하지 않는 음력/윤달 날짜가 통과됨: {bd} {cal}")
    try:
        _chart({"name": "X", "gender": "male", "birthDate": "1995-02-30", "calendar": "solar", "timeUnknown": True})
        raise AssertionError("존재하지 않는 양력 날짜가 통과됨")
    except ValueError:
        pass


# ---------------------------------------------------------------------------
# 4. 출생시간 모름(정오 12:00) · 절기 경계
# ---------------------------------------------------------------------------
def test_time_unknown_uses_noon():
    p = dict(SHIN, timeUnknown=True, birthTime=None)
    c = _chart(p)
    assert c["input"]["time_unknown_noon"] is True
    assert c["input"]["effective_time"] == "12:00"
    assert c["hour_hanja"] == "午時"
    assert c["pillars"]["hour"]["ganji"] == "庚午"  # 己 day → 午時 = 庚午
    assert c["elements"]["verified"] is True
    assert c["elements"]["sum"] == 100.0


def test_ipchun_boundary_1995():
    # 1995 입춘 = 1995-02-04 16:18 KST → 12:00 은 甲戌년 丁丑월, 17:00 은 乙亥년 戊寅월
    before = _chart(dict(SHIN, birthDate="1995-02-04", birthTime="12:00"))
    after = _chart(dict(SHIN, birthDate="1995-02-04", birthTime="17:00"))
    assert before["pillars"]["year"]["ganji"] == "甲戌"
    assert before["pillars"]["month"]["ganji"] == "丁丑"
    assert after["pillars"]["year"]["ganji"] == "乙亥"
    assert after["pillars"]["month"]["ganji"] == "戊寅"
    assert before["pillars"]["day"]["ganji"] == after["pillars"]["day"]["ganji"] == "丙寅"


def test_known_day_pillars():
    # 2000-01-01 = 戊午 (index 54) — 널리 쓰이는 기준일
    assert M.day_pillar_index(date(2000, 1, 1)) == 54
    c = _chart({"name": "기준일", "gender": "male", "birthDate": "2000-01-01",
                "calendar": "solar", "timeUnknown": True})
    p = c["pillars"]
    assert p["day"]["ganji"] == "戊午"
    assert p["year"]["ganji"] == "己卯" and p["month"]["ganji"] == "丙子"
    assert p["hour"]["ganji"] == "戊午"  # 戊 day 정오 午時 → 戊午
    # 2026-12-28 (오늘) = 丙子日
    idx = M.day_pillar_index(date(2026, 12, 28))
    assert M.ganji_of_60(idx) == "丙子"


def test_solar_terms_accuracy():
    # 1995 소서: 7월 7일 23:04 KST (샘플 검증값)
    so = M.solar_term_kst(1995, 105, 7, 7)
    assert so.strftime("%Y-%m-%d %H:%M") == "1995-07-07 23:03" or so.strftime("%Y-%m-%d %H:%M") == "1995-07-07 23:04"
    # 2027 입춘: 2월 4일 10:31 전후
    ip = M.solar_term_kst(2027, 315, 2, 4)
    assert ip.strftime("%Y-%m-%d") == "2027-02-04" and abs(ip.hour - 10) <= 0
    # 2026 동지: 12월 22일 05:38 전후
    dj = M.solar_term_kst(2026, 270, 12, 22)
    assert dj.strftime("%Y-%m-%d") == "2026-12-22" and dj.hour == 5
    # 1995 입춘: 2월 4일 16:18 전후
    ip95 = M.solar_term_kst(1995, 315, 2, 4)
    assert ip95.strftime("%Y-%m-%d") == "1995-02-04" and ip95.hour == 16


def test_2027_monthly_pillars_match_sample():
    c = _chart(SHIN)
    assert c["target_year"] == 2027 and c["target_year_ganji"] == "丁未"
    got = [(m["month"], m["ganji"]) for m in c["monthly"]]
    want = [(1, "癸丑"), (2, "壬寅"), (3, "癸卯"), (4, "甲辰"), (5, "乙巳"), (6, "丙午"),
            (7, "丁未"), (8, "戊申"), (9, "己酉"), (10, "庚戌"), (11, "辛亥"), (12, "壬子")]
    assert got == want, got


# ---------------------------------------------------------------------------
# 5. 불변식 — 임의의 100개 날짜에서 오행 합계 100.0% · 간지 유효성
# ---------------------------------------------------------------------------
def test_invariants_across_100_dates():
    start = date(1950, 1, 1)
    ok = 0
    for i in range(100):
        d = start + timedelta(days=i * 287)  # 1950~2028 사이 다양한 계절
        person = {"name": f"T{i}", "gender": "male" if i % 2 == 0 else "female",
                  "birthDate": d.isoformat(), "calendar": "solar",
                  "timeUnknown": (i % 4 == 0), "birthTime": None if i % 4 == 0 else f"{(i * 3) % 24:02d}:{(i * 7) % 60:02d}"}
        c = _chart(person)
        e = c["elements"]
        assert e["verified"] is True
        assert abs(sum(e["percent_list"]) - 100.0) < 1e-9
        assert sum(e["count_list"]) == 8
        for k in ("year", "month", "day", "hour"):
            p = c["pillars"][k]
            assert len(p["ganji"]) == 2 and p["gan"] in M.STEMS and p["ji"] in M.BRANCHES
            assert p["gan_ten_god"] in M.TEN_GODS or p["gan_ten_god"] == "일간"
            assert p["branch_ten_god"] in M.TEN_GODS
            assert p["twelve_stage"] in M.TWELVE_STAGES
            assert p["shinsal"] in M.SHINSAL_12
        assert c["daeun"]["direction"] in ("순행", "역행")
        assert len(c["daeun"]["list"]) == 8 and all(len(x["ganji"]) == 2 for x in c["daeun"]["list"])
        assert c["yin_yang"]["yin"] + c["yin_yang"]["yang"] == 8
        assert len(c["monthly"]) == 12 and len(c["annual"]) == 10
        ok += 1
    assert ok == 100


def test_ten_god_and_stage_tables():
    # 십성 교차 검증: 일간 甲(0) 기준 10천간
    assert [M.ten_god(0, i) for i in range(10)] == ["비견", "겁재", "식신", "상관", "편재", "정재", "편관", "정관", "편인", "정인"]
    # 12운성: 甲 亥 장생 / 卯 제왕, 己 酉 장생 / 巳 제왕, 癸 卯 장생
    assert M.twelve_stage(0, 11) == "장생" and M.twelve_stage(0, 3) == "제왕"
    assert M.twelve_stage(5, 9) == "장생" and M.twelve_stage(5, 5) == "제왕"
    assert M.twelve_stage(9, 3) == "장생"


# ---------------------------------------------------------------------------
# CLI runner
# ---------------------------------------------------------------------------
def _run_all():
    fns = [(name, fn) for name, fn in sorted(globals().items()) if name.startswith("test_") and callable(fn)]
    passed = 0
    for name, fn in fns:
        try:
            fn()
            print(f"  PASS  {name}")
            passed += 1
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{passed}/{len(fns)} tests passed")
    return 0 if passed == len(fns) else 1


if __name__ == "__main__":
    raise SystemExit(_run_all())
