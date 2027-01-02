#!/usr/bin/env python3
"""
명리단도 斷道 — 동적 A5 분석서 PDF 렌더러
==========================================

sample-pdf/build.py 의 검증된 A5 에디토리얼 디자인(한지 #FAF7F2 · 잉크 #1C1A17 ·
황동 #B69354 · 주칠 인장 #9E3A2F · keep-all · 4 요약 칩 · 합계 100.0% 수학 검증)을
**임의의 고객 JSON(chart + AI chapters)** 으로 일반화한 렌더러.

지원 패키지:
  · basic   (9,900)  — 요약 에디션 (표지 · 원국표 · 오행 · 핵심 요약 · 판권)
  · premium (29,800) — 정식 10 PART 에디션 (23쪽)
  · duo     (55,000) — 제1권 + 궁합 + 제2권 (합본 1 PDF, 약 49쪽)

사용:
  from render_pdf import render_document
  res = render_document(order, chart, chapters, duo={"chart": cb, "chapters": chb},
                        out_pdf="downloads/....pdf")
CLI:
  python3 engine/render_pdf.py --order orders/kim_seoyeon_premium.json --dry-run \
      --out downloads/myeonglidando-engine-test/김서연_테스트분석서.pdf --png-out downloads/myeonglidando-engine-test
"""
from __future__ import annotations

import argparse
import gc
import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ENGINE_DIR = Path(__file__).resolve().parent
BASE = ENGINE_DIR.parent                       # work/myeonglidando
SAMPLE_DIR = BASE / "sample-pdf"
FONTS_DIR = SAMPLE_DIR / "fonts"
HERO_IMG = SAMPLE_DIR / "assets" / "master-hero.jpg"
SAMPLE_CSS = SAMPLE_DIR / "sample.css"

sys.path.insert(0, str(ENGINE_DIR))
import manseryeok as M      # noqa: E402
import ai_generator as AI   # noqa: E402

ELEM_KEYS = {"목": "mok", "화": "hwa", "토": "to", "금": "geum", "수": "su"}
ELEM_HANJA = {"목": "木", "화": "火", "토": "土", "금": "金", "수": "水"}
ELEM_INFO = AI.ELEM_INFO
DAY_MASTER_TRAIT = AI.DAY_MASTER_TRAIT
GROUP_DESC = AI.GROUP_DESC
TEN_GOD_GROUP = AI.TEN_GOD_GROUP
TEN_GOD_HANJA = {"비견": "比肩", "겁재": "劫財", "식신": "食神", "상관": "傷官", "편재": "偏財",
                 "정재": "正財", "편관": "偏官", "정관": "正官", "편인": "偏印", "정인": "正印"}
GROUP_TITLE = {"비겁": "주도권이 곧 자존심", "식상": "표현이 곧 무기", "재성": "현실 감각이 곧 재산",
               "관살": "책임과 명예의 자리", "인성": "배움이 곧 무장"}
TAG_LABEL = {"up": "상승", "calm": "평온", "warn": "주의"}
STAGE_HANJA = ["一", "二", "三", "四", "五"]
FOCUS_CHIP = {3: "이직·직장", 4: "재물·사업", 5: "연애·결혼", 6: "건강", 7: "인간관계", 8: "개운", 9: "월별 흐름", 10: "10년 로드맵"}

WONGUK_MINI_GLOSS = {
    "비견": "나와 같은 기운·자존심", "겁재": "경쟁·뺏고 뺏기기", "식신": "표현·꾸준한 결과", "상관": "말·틀을 깨는 재주",
    "편재": "들고 나는 돈", "정재": "월급·저축", "편관": "압박·책임·승부", "정관": "직장·자격·규율",
    "편인": "독학·직관·깊이 파기", "정인": "배움·자격·보호",
    "장생": "새로 태어남", "목욕": "물러나 충전", "관대": "자리 잡기 시작", "임관": "직책을 맡음", "제왕": "기운 최고조",
    "쇠": "꺾이기 시작", "병": "기운이 약해짐", "사": "꺾여 멈춤", "묘": "기운을 갈무리", "절": "기운이 끊김", "태": "새 배아", "양": "다시 자람",
    "겁살": "갑자기 뺏김 주의", "재살": "걸려드는 일 주의", "천살": "큰 시험", "지살": "자리·뿌리 이동", "년살": "인기·구설",
    "월살": "고개 숙이고 버팀", "망신살": "소문 주의", "장성살": "리더 자리", "반안살": "편한 자리", "역마살": "이동·이직 잦음",
    "육해살": "작은 사고 주의", "화개살": "혼자 파는 재주", "도화살": "인기·끌림", "천을귀인": "막힐 때 도와줄 귀인",
    "문창성": "글·말 재주", "양인살": "승부욕·고집", "괴강살": "카리스마·고집", "지장간": "지지 속에 숨은 천간",
}


def _wonguk_legend(chart: Dict[str, Any]) -> str:
    """원국표에 실제로 찍힌 십성·12단계·신살만 골라 한 줄 풀이를 만든다."""
    p = chart["pillars"]
    seen: List[str] = []
    for k in ("hour", "day", "month", "year"):
        pl = p[k]
        cand = [pl["branch_ten_god"], pl["twelve_stage"], pl["shinsal"]] + list(pl.get("shinsal_extra") or [])
        if not (k == "day"):
            cand.append(pl["gan_ten_god"])
        for t in cand:
            if t in WONGUK_MINI_GLOSS and t not in seen:
                seen.append(t)
    return " · ".join(f"{t}={WONGUK_MINI_GLOSS[t]}" for t in seen)


DOC_CSS_EXTRA = """
/* ---- dynamic report additions ---- */
.chip-strip { margin-top: 2.4mm; }
.chip-strip .between { margin-bottom: 1.1mm; }
.sec-block + .sec-block { margin-top: 2.7mm; }
.sec-block .txt { font-size: 8.1pt; line-height: 1.72; color: var(--ink-2); word-break: keep-all; }
.section-gap { gap: 2.7mm; }
.wg-cell small { max-width: 100%; }
.cmpg { display: grid; grid-template-columns: 1fr 1fr; gap: 2.4mm; }
.cmpg .eight { gap: 1mm; }
.cmpg .eight-col .ec-ch.a, .cmpg .eight-col .ec-ch.b { font-size: 11pt; }
.score-bar { position: relative; height: 3.2mm; border-radius: 99mm; background: #E4DAC8; overflow: hidden; }
.score-bar i { position: absolute; left: 0; top: 0; height: 100%; border-radius: 99mm; background: linear-gradient(90deg, #B69354 0%, #3A6B52 100%); }
.mini-note { font-family: var(--sans); font-size: 5.9pt; color: var(--ink-3); }
/* ---- v3 p.2 질문 직답 + 핵심 요약 ---- */
.snap-top { position: relative; background: linear-gradient(155deg, #241E17 0%, #17140F 100%); color: #EFE6D6; border-radius: 2.4mm; padding: 3.2mm 4mm 3.2mm; border: 0.45pt solid #3B3020; }
.snap-top::before { content: ''; position: absolute; inset: 1.3mm; border: 0.35pt solid rgba(182,147,84,.32); border-radius: 1.8mm; pointer-events: none; }
.snap-top-h { position: relative; font-family: var(--sans); font-size: 6.4pt; font-weight: 700; letter-spacing: .14em; color: #E0BE7C; }
.snap-q { position: relative; margin-top: 1.7mm; padding-left: 3mm; border-left: 0.7mm solid var(--seal); font-family: var(--serif); font-size: 8.5pt; line-height: 1.52; color: #F4EBDD; }
.snap-q cite { display: block; margin-top: 0.6mm; font-family: var(--sans); font-style: normal; font-size: 5.5pt; letter-spacing: .08em; color: #9C8A69; }
.snap-rule { height: 0; border-top: 0.4pt solid rgba(182,147,84,.32); margin: 2.1mm 0 1.7mm; }
.snap-verdict { position: relative; font-family: var(--serif); font-size: 12.6pt; font-weight: 700; line-height: 1.28; color: #F2D391; letter-spacing: -0.01em; }
.snap-answer { position: relative; margin-top: 1.4mm; font-size: 8.1pt; line-height: 1.64; color: #E3D8C5; word-break: keep-all; }
.snap-action { position: relative; margin-top: 2.2mm; display: flex; align-items: baseline; gap: 2mm; padding: 1.3mm 2.4mm; border-radius: 1.4mm; background: rgba(182,147,84,.14); border: 0.35pt solid rgba(182,147,84,.3); }
.snap-action b { flex: none; font-family: var(--sans); font-size: 5.9pt; font-weight: 700; letter-spacing: .08em; color: #E7C987; white-space: nowrap; }
.snap-action span { font-family: var(--serif); font-size: 7.7pt; line-height: 1.45; color: #F4EBDD; }
.snap-checks { position: relative; margin-top: 1.8mm; display: flex; flex-direction: column; gap: 1.5mm; }
.snap-check { display: flex; gap: 2mm; align-items: flex-start; }
.snap-check > i { flex: none; display: inline-grid; place-items: center; width: 4.8mm; height: 4.8mm; border-radius: 50%; background: var(--brass); color: #1F1B16; font-family: var(--hanja); font-style: normal; font-size: 6.6pt; font-weight: 700; margin-top: 0.3mm; }
.snap-check b { display: block; font-family: var(--serif); font-size: 8.8pt; font-weight: 700; color: #F4EBDD; line-height: 1.35; }
.snap-check span { display: block; font-size: 7.6pt; line-height: 1.5; color: #D6CCBB; }
.snap-sec { display: flex; align-items: baseline; justify-content: space-between; margin: 3mm 0 1.4mm; }
.snap-sec b { font-family: var(--serif); font-size: 10.4pt; font-weight: 700; color: var(--ink); }
.snap-sec span { font-family: var(--sans); font-size: 5.8pt; font-weight: 700; letter-spacing: .1em; color: var(--brass-3); }
.snap-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 2mm; }
.snap-card { border-radius: 2.2mm; padding: 2.2mm 2.7mm 2.3mm; border: 0.45pt solid var(--line); background: var(--card); min-width: 0; display: flex; flex-direction: column; }
.snap-card > small { display: block; font-family: var(--sans); font-size: 5.9pt; font-weight: 700; letter-spacing: .08em; color: var(--brass-3); }
.snap-card.sb-brass { background: #F8F2E6; border-color: #E2D2B1; }
.snap-card.sb-green { background: #F1F5F0; border-color: #C9D8CD; }
.snap-card.sb-red { background: #FBF1EC; border-color: #E9C9BE; }
.snap-def { margin-top: 1.1mm; font-family: var(--serif); font-size: 10.2pt; font-weight: 700; line-height: 1.42; color: var(--ink); letter-spacing: -0.01em; }
.snap-score { margin-top: 0.8mm; display: flex; align-items: baseline; gap: 0.8mm; }
.snap-score b { font-family: var(--serif); font-size: 19pt; font-weight: 700; line-height: 1; color: var(--ink); }
.snap-score i { font-family: var(--serif); font-style: normal; font-size: 8.4pt; font-weight: 700; color: var(--ink-2); }
.snap-score em { font-family: var(--sans); font-style: normal; font-size: 6.4pt; font-weight: 600; color: var(--ink-3); margin-left: 0.6mm; }
.snap-card .score-bar { margin-top: 1.3mm; }
.snap-kws { margin-top: 1.6mm; display: flex; flex-wrap: wrap; gap: 1mm; }
.snap-kw { display: inline-block; font-family: var(--serif); font-size: 7.2pt; font-weight: 700; color: var(--ink); background: #F1E8D6; border: 0.35pt solid var(--line-2); border-radius: 99mm; padding: 0.5mm 2mm; line-height: 1.4; }
.snap-mo { display: flex; gap: 1.8mm; align-items: flex-start; margin-top: 1.5mm; }
.snap-mo b { flex: none; display: inline-grid; place-items: center; min-width: 10.5mm; height: 6.4mm; padding: 0 1.2mm; border-radius: 1.2mm; font-family: var(--serif); font-size: 9.2pt; font-weight: 700; line-height: 1; }
.snap-mo b.up { background: #2F4C3D; color: #E6F0E4; }
.snap-mo b.warn { background: #8E3328; color: #FBEDE3; }
.snap-mo b.cut { background: #B5503A; color: #FFF3EA; font-size: 7pt; }
.snap-mo b.keep { background: #3A6B52; color: #EFF6EE; font-size: 7pt; }
.snap-mo em { display: block; font-family: var(--sans); font-style: normal; font-size: 5.4pt; font-weight: 700; letter-spacing: .06em; color: var(--ink-3); line-height: 1.3; }
.snap-mo span { display: block; font-size: 7.1pt; line-height: 1.42; color: var(--ink); }
.snap-bridge { margin-top: 2.2mm; padding-top: 1.6mm; border-top: 0.45pt solid var(--line-2); font-family: var(--serif); font-size: 7.9pt; line-height: 1.5; color: var(--ink-2); text-align: center; }
"""

MEASURE_JS = r"""
() => {
  const mm = 96 / 25.4;
  const out = [];
  document.querySelectorAll('.page').forEach((pg, i) => {
    const r = pg.getBoundingClientRect();
    let maxBottom = 0, maxRight = 0;
    const offenders = [];
    const isCover = pg.classList.contains('cover');
    pg.querySelectorAll('.pg *').forEach(el => {
      const cs = getComputedStyle(el);
      if (cs.position === 'fixed') return;
      const b = el.getBoundingClientRect();
      if (b.width < 0.5 || b.height < 0.5) return;
      const pgBox = pg.querySelector('.pg').getBoundingClientRect();
      if (b.bottom > pgBox.bottom + 2.0 || b.right > pgBox.right + 2.0) {
        if (offenders.length < 5) offenders.push({tag: el.tagName, cls: (el.className || '').toString().slice(0, 30)});
      }
      maxBottom = Math.max(maxBottom, b.bottom - r.top);
      maxRight = Math.max(maxRight, b.right - r.left);
    });
    const pgBody = pg.querySelector('.pg');
    let clipped = 0;
    if (pgBody) {
      pgBody.querySelectorAll('*').forEach(el => {
        const cs = getComputedStyle(el);
        if (cs.overflow === 'visible') return;
        if (el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2) clipped++;
      });
    }
    out.push({
      page: i + 1,
      id: pg.id,
      bodyScrollOver: pgBody ? (pgBody.scrollHeight - pgBody.clientHeight) : 0,
      offenders, clipped,
      hmm: Math.round(r.height / mm * 10) / 10,
    });
  });
  return out;
}
"""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def E(x: Any) -> str:
    return html.escape(str(x if x is not None else ""), quote=False)


def josa(word: str, pair: str) -> str:
    return AI.josa(word, pair)


def fmt_dot(iso_date: str) -> str:
    """1995-07-27 → 1995. 07. 27"""
    try:
        y, m, d = iso_date.split("-")
        return f"{y}. {m}. {d}"
    except Exception:
        return iso_date


def fmt_dt(iso: str) -> str:
    """1995-07-07T23:03:31+09:00 → 1995.07.07 23:03"""
    try:
        d, t = iso.split("T")
        return f"{d.replace('-', '.')} {t[:5]}"
    except Exception:
        return iso


def elems_of_god(god: str, day_elem_idx: int) -> str:
    """십성 → 오행 key (CSS bg-* 클래스용)."""
    grp = TEN_GOD_GROUP.get(god)
    off = {"비겁": 0, "식상": 1, "재성": 2, "관살": 3, "인성": 4}[grp]
    return M.ELEM_KEYS[(day_elem_idx + off) % 5]


def birth_summary(chart: Dict[str, Any]) -> str:
    cal = chart["input"]["calendar"]
    lunar = chart.get("lunar_date")
    parts = []
    if cal == "solar" and lunar:
        parts.append(f"양력 {fmt_dot(chart['solar_date'])}")
        leap = " 윤달" if lunar.get("isLeap") else " 평달"
        parts.append(f"음력 {lunar['year']}. {lunar['month']:02d}. {lunar['day']:02d}{leap}")
    elif lunar:
        leap = " 윤달" if lunar.get("isLeap") else " 평달"
        parts.append(f"음력 {lunar['year']}. {lunar['month']:02d}. {lunar['day']:02d}{leap}")
        parts.append(f"양력 {fmt_dot(chart['solar_date'])}")
    else:
        parts.append(f"양력 {fmt_dot(chart['solar_date'])}")
    parts.append(chart["gender_label"])
    return " · ".join(parts)


def _split_item(s: str) -> Tuple[str, str]:
    """'제목: 설명' / '제목 · 설명' 형태를 (head, desc)로 나눈다. 없으면 한 줄 전체가 head."""
    t = str(s or "").strip()
    for sep in (" — ", " | ", ": ", " · "):
        if sep in t and t.index(sep) < 30:
            a, b = t.split(sep, 1)
            if a.strip() and b.strip():
                return a.strip(), b.strip()
    if len(t) > 28:
        cut = t[:22].rsplit(" ", 1)[0]
        if len(cut) >= 10:
            return cut, t[len(cut):].strip(" ,.")
    return t, ""


def ch_head(kicker: str, title: str, lead: str = "", chip: str = "", num: str = "") -> str:
    chip_html = f'<span class="chip-opt">{E(chip)}</span>' if chip else ""
    num_html = f'<span class="ch-num">{E(num)}</span>' if num else ""
    lead_html = f'<p class="ch-lead">{lead}</p>' if lead else ""
    return (
        '<div class="ch-head">'
        '<div class="ch-top"><div class="ch-top-l">'
        f'<span class="kicker">{E(kicker)}</span>{chip_html}</div>{num_html}</div>'
        f'<h2 class="ch-title">{E(title)}</h2>{lead_html}</div>'
    )


def ch_head_min(kicker: str, title: str, chip: str = "") -> str:
    chip_html = f'<span class="chip-opt">{E(chip)}</span>' if chip else ""
    return (
        '<div class="ch-head" style="padding-bottom:2.4mm;margin-bottom:3.2mm;">'
        '<div class="ch-top" style="margin-bottom:1mm;"><div class="ch-top-l">'
        f'<span class="kicker">{E(kicker)}</span>{chip_html}</div></div>'
        f'<h2 class="ch-title" style="font-size:14.6pt;">{E(title)}</h2></div>'
    )


def sum_chips_html(chips: List[Dict[str, str]]) -> str:
    out = []
    for c in chips[:4]:
        out.append(f'<div class="sum-chip"><b>{E(c.get("label", ""))}</b><span>{E(c.get("text", ""))}</span></div>')
    return '<div class="sum-grid">' + "".join(out) + "</div>"


# ---------------------------------------------------------------------------
# PAGE BUILDERS — 한 사람분
# ---------------------------------------------------------------------------
def page_cover(chart: Dict[str, Any], ch: Dict[str, Any], pkg_name: str, pkg_tier: str, book_note: str = "") -> Dict[str, Any]:
    name = E(chart["name"])
    target_year = chart["target_year"]
    cal = chart["input"]["calendar"]
    if cal == "solar":
        date_txt = f"양력 {fmt_dot(chart['solar_date'])}"
    elif cal == "lunar":
        date_txt = f"음력 {fmt_dot(chart['input']['birthDate'])}"
    else:
        date_txt = f"음력 윤달 {fmt_dot(chart['input']['birthDate'])}"
    hour_txt = "정오 기준" if chart["input"]["time_unknown_noon"] else chart["hour_hanja"]
    edition = {"basic": "요약 에디션", "premium": "정식 에디션", "duo": "2인 정식 에디션"}.get(pkg_tier, "정식 에디션")
    tag = f"{pkg_name}" + (f" · {book_note}" if book_note else "") + f" · {edition}"
    body = f'''<section class="page cover" id="cover-{E(chart['name'])}">
  <div class="cv-bg"></div>
  <div class="cv-pattern"></div>
  <div class="cv-border"></div>
  <div class="cv-border2"></div>
  <div class="cv-inner">
    <div class="cv-head">
      <span class="cv-seal-v">斷道</span>
      <div class="cv-brand">명리단도</div>
      <div class="cv-brand-sub">MYEONG-LI DAN-DO · 斷道</div>
    </div>
    <figure class="cv-photo">
      <img src="{HERO_IMG.as_uri()}" alt="명리단도">
      <span class="cv-stamp">斷</span>
    </figure>
    <div class="cv-foot">
      <p class="cv-kicker">SAJU PRIVATE ANALYSIS · {target_year}</p>
      <h1 class="cv-title">사주 프라이빗 분석서</h1>
      <div class="cv-rule"><i></i></div>
      <p class="cv-name">{name} 님 <span>·</span> {E(date_txt)} <span>·</span> {E(hour_txt)}</p>
      <p class="cv-tag">{E(tag)}</p>
      <p class="cv-motto">안 될 자리는 끊고, 갈 길만 남깁니다.</p>
    </div>
  </div>
</section>'''
    return {"key": "cover", "raw": True, "body": body}


def page_preface(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    name = E(chart["name"])
    paras = ch.get("preface") or []
    p_html = ""
    for i, para in enumerate(paras[:5]):
        cls = ' class="first"' if i == 0 else ""
        p_html += f"<p{cls}>{E(para)}</p>\n"
    target_year = chart["target_year"]
    body = f'''
<div class="pf-wrap">
  <p class="kicker" style="margin-top:1mm;">序文 · PREFACE</p>
  <h2 class="pf-title">{name}님께</h2>
  <div class="pf-body">
{p_html}
  </div>
  <div class="pf-quote">“사주는 미래를 맞히는 점이 아닙니다.<br>어디서 끊어야 할지 가리키는 지도에 가깝습니다.”</div>
  <p class="txt-sm muted" style="margin-top:2.4mm;">이 분석서에 담긴 것: 사주원국표 · 오행 100.0% 분포 · 열 개의 장(10 PART) · {target_year}년 월별 흐름 · {target_year}~{target_year + 9} 10년 로드맵</p>
  <div class="pf-sign">
    <div class="pf-sign-l">2026년 겨울<br>명리단도</div>
    <div class="pf-sign-r">
      <span class="sig">명리단도 斷道</span>
      <span class="stamp pf-stamp">斷道</span>
    </div>
  </div>
</div>'''
    return {"key": "preface", "label": f"序文 · {chart['name']}님께", "body": body}


def page_toc(chart: Dict[str, Any], ch: Dict[str, Any], parts: List[Dict[str, str]], extra_rows: List[Dict[str, str]] = None) -> Dict[str, Any]:
    rows = ""
    for pt in parts:
        rows += (
            f'<div class="toc-row"><div class="t-no">{E(pt["no"])}{"<small>PART</small>" if pt["no"].isdigit() else ""}</div>'
            f'<div class="t-main"><b>{E(pt["title"])}</b><span>{E(pt["desc"])}</span></div>'
            f'<div class="t-pg">{{{{PG:{pt["key"]}}}}}</div></div>'
        )
    extra = ""
    for er in (extra_rows or []):
        extra += (
            f'<div class="toc-row"><div class="t-no">{E(er["no"])}</div>'
            f'<div class="t-main"><b>{E(er["title"])}</b><span>{E(er["desc"])}</span></div>'
            f'<div class="t-pg">{er["page"]}</div></div>'
        )
    body = f'''
<p class="kicker" style="margin-top:1mm;">目次 · CONTENTS</p>
<h2 class="toc-title">목차</h2>
<div class="rule" style="margin:3mm 0 0;"></div>
<div class="toc-list">{rows}</div>
{extra}
<div class="note toc-note">
  <span class="nk">읽는 법</span>
  <span>한 장씩 순서대로 읽어도 좋고 궁금한 PART부터 펼쳐도 좋습니다. 판정은 칼같이 내렸고 근거는 원국 그대로 적었습니다. 시간이 없으면 각 장 끝의 <b>한 줄 판정</b>만 훑어도 결론은 잡힙니다.</span>
</div>'''
    return {"key": "toc", "label": "目次 · 목차", "body": body}


def page_wonguk(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    p = chart["pillars"]
    dm = chart["day_master"]
    e = chart["elements"]
    y = chart["yongsin"]
    order = ["hour", "day", "month", "year"]
    cols = {"hour": "시주 <i>時</i>", "day": "일주 <i>日</i>", "month": "월주 <i>月</i>", "year": "년주 <i>年</i>"}

    def cell(key: str, which: str) -> str:
        pl = p[key]
        ch_char = pl["gan"] if which == "gan" else pl["ji"]
        el_key = pl["gan_element_key"] if which == "gan" else pl["ji_element_key"]
        god = pl["gan_ten_god"] if which == "gan" else pl["branch_ten_god"]
        if key == "day" and which == "gan":
            small = "일간(나)"
        else:
            small = god
        cls = f"wg-cell e-{el_key}" + (" is-day" if key == "day" else "")
        return f'<span class="{cls}"><b>{E(ch_char)}</b><small>{E(small)}</small></span>'

    lead = (f"<strong>{E(chart['name'])} 님</strong> · {E(birth_summary(chart))} · {E(chart['hour_hanja'] if not chart['input']['time_unknown_noon'] else '정오 기준')}. "
            f"여덟 글자와 십성(나를 기준으로 여덟 글자의 관계를 이름 붙인 것), 십이운성(기운의 세기를 12단계로 나눈 것), 신살(사주에 붙는 특별한 표식)을 한 장에 정리했습니다.")
    prev = chart["jeol"]["prev"]
    foot = (f"시(時) → 일(日) → 월(月) → 년(年) 순. 십성(관계 지도)과 십이운성(기운의 12단계)은 일간(나를 나타내는 글자) {dm['gan']}{ELEM_HANJA[dm['element']]} 기준. "
            f"절기: {E(prev['name'])}({fmt_dt(prev['at'])}) 이후 출생으로 월주 {p['month']['ganji']}.")
    if chart["input"]["time_unknown_noon"]:
        foot += " 출생시간 모름 → 정오 12:00(午時) 기준으로 계산."

    def oh_count(name: str, key: str, n: int) -> str:
        zero = " zero" if n == 0 else ""
        return f'<span class="oh-count{zero}"><i class="dot d-{key}"></i>{ELEM_HANJA[name]} <b>{n}</b></span>'

    counts = e["counts"]
    wg_rows = ""
    for row_label, which in (("천간", "gan"), ("지지", "ji")):
        wg_rows += f'<div class="wg-row"><span class="wg-label">{row_label}</span>' + "".join(cell(k, which) for k in order) + "</div>"
    wg_rows += '<div class="wg-row"><span class="wg-label">12운성</span>' + "".join(
        f'<span class="wg-val">{E(p[k]["twelve_stage"])}</span>' for k in order) + "</div>"
    wg_rows += '<div class="wg-row"><span class="wg-label">신살</span>' + "".join(
        f'<span class="wg-val">{E(p[k]["shinsal"])}</span>' for k in order) + "</div>"
    wg_rows += '<div class="wg-row"><span class="wg-label">지장간</span>' + "".join(
        f'<span class="wg-val hanja">{E(" ".join(p[k]["hidden"]))}</span>' for k in order) + "</div>"

    yong_cards = "".join([
        f'<div class="sin yong"><small>용신 用神</small><b class="e-{y["yong_key"]}">{ELEM_HANJA[y["yong"]]}</b><span>길을 여는 기운</span></div>',
        f'<div class="sin hui"><small>희신 喜神</small><b class="e-{y["hui_key"]}">{ELEM_HANJA[y["hui"]]}</b><span>용신을 돕는 기운</span></div>',
        f'<div class="sin"><small>기신 忌神</small><b class="e-{y["gi_key"]}">{ELEM_HANJA[y["gi"]]}</b><span>흐름을 막는 기운</span></div>',
        f'<div class="sin"><small>구신 仇神</small><b class="e-{y["gu_key"]}">{ELEM_HANJA[y["gu"]]}</b><span>덜어낼 기운</span></div>',
        f'<div class="sin"><small>한신 閑神</small><b class="e-{y["han_key"]}">{ELEM_HANJA[y["han"]]}</b><span>한 발 물러설 기운</span></div>',
    ])

    missing = e["missing"]
    strongest, weakest = e["strongest"], e["weakest"]
    if missing:
        weak_sentence = f"<b>{E(ELEM_HANJA[missing[0]])} {e['percent'][missing[0]]:.1f}%는 아예 비어 있습니다.</b> {E(ELEM_INFO[missing[0]]['work'])} 기능은 타고난 게 없으니 루틴과 문서로 억지로 메워야 합니다."
    else:
        weak_sentence = (f"가장 얇은 <b>{E(ELEM_HANJA[weakest])} {e['percent'][weakest]:.1f}%</b>는 "
                         f"{E(ELEM_INFO[weakest]['shadow'])}{josa(ELEM_INFO[weakest]['shadow'], '으로')} 흐르지 않게만 관리하면 됩니다.")
    hour_hidden = p["hour"]["hidden"]
    hidden_tail = ""
    if missing:
        # 비어 있는 오행이나 용신에 해당하는 지장간을 찾아 언급
        need = set(missing) | {y["yong"], y["hui"]}
        found = None
        for k in ("hour", "day", "month", "year"):
            for hs, hgod in zip(p[k]["hidden"], p[k]["hidden_ten_gods"]):
                if M.ELEM_NAMES[M.STEM_ELEM[M.STEMS.index(hs)]] in need:
                    found = (k, hs)
                    break
            if found:
                break
        if found:
            hidden_tail = f" {p[found[0]]['label']} {p[found[0]]['ji']} 속 {E(found[1])}{josa(found[1], '이')} 숨어 있는 것 말고는 믿을 게 없습니다."
        else:
            hidden_tail = f" 지장간은 {E(' / '.join(' '.join(p[k]['hidden']) for k in ('hour', 'day', 'month', 'year')))}로, 겉으로 드러난 여덟 글자만 보이게 합니다."
    note = (f"<span class=\"nk\">일주 {p['day']['ganji']}</span><span>{E(DAY_MASTER_TRAIT[dm['gan']])} "
            f"여덟 글자 중 <b>{E(ELEM_HANJA[strongest])} {e['percent'][strongest]:.1f}%({counts[strongest]}개)</b>가 가장 두껍습니다. "
            f"{weak_sentence}{hidden_tail}</span>")

    body = f'''
{ch_head("四柱原局表 · 原局", "사주원국표", lead, chip="기본 정보", num="元")}

<div class="wg">
  <div class="wg-row wg-head">
    <span class="wg-label" style="background:#F3ECDF;">구분</span>
    <span class="wg-col">{cols["hour"]}</span>
    <span class="wg-col">{cols["day"]}</span>
    <span class="wg-col">{cols["month"]}</span>
    <span class="wg-col">{cols["year"]}</span>
  </div>
  {wg_rows}
</div>
<p class="footnote" style="margin-top:1.4mm; padding-top:0;">{foot}</p>
<p class="footnote" style="margin-top:0.7mm; padding-top:0;"><b style="color:var(--brass-3);">용어 한 줄 풀이</b> · {E(_wonguk_legend(chart))}</p>

<div class="mt-3 oh-counts">
  {oh_count("목", "mok", counts["목"])}{oh_count("화", "hwa", counts["화"])}{oh_count("토", "to", counts["토"])}{oh_count("금", "geum", counts["금"])}{oh_count("수", "su", counts["수"])}
</div>

<div class="mt-3">
  <div class="sec-h"><span class="n">用</span><h3>용신 · 희신 · 기신 · 구신 · 한신</h3><em>일간 {dm['gan']}{ELEM_HANJA[dm['element']]} · {y['strength']}</em></div>
  <div class="sins">{yong_cards}</div>
</div>

<div class="mt-3 note">
  {note}
</div>'''
    return {"key": "wonguk", "label": "四柱原局表 · 사주원국표", "body": body}


def page_elements(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    e = chart["elements"]
    p = chart["pillars"]
    y = chart["yongsin"]
    yy = chart["yin_yang"]
    order = ["hour", "day", "month", "year"]
    top_labels = {"hour": "시주 時", "day": "일주 日", "month": "월주 月", "year": "년주 年"}

    eight_cols = ""
    for k in order:
        pl = p[k]
        eight_cols += (
            f'<div class="eight-col"><div class="ec-top">{top_labels[k]}</div>'
            f'<div class="ec-ch a e-{pl["gan_element_key"]}">{E(pl["gan"])}</div>'
            f'<div class="ec-ch b e-{pl["ji_element_key"]}">{E(pl["ji"])}</div>'
            f'<div class="ec-el">{E(ELEM_HANJA[pl["gan_element"]])} · {E(ELEM_HANJA[pl["ji_element"]])}</div></div>'
        )

    stack = ""
    for name, key, pct in zip(e["order"], e["keys"], e["percent_list"]):
        if pct <= 0:
            continue
        stack += f'<span class="oh-seg bg-{key}" style="width:{pct}%"><b>{ELEM_HANJA[name]}</b><span>{pct:.1f}%</span></span>'

    legend = ""
    for name, key, pct in zip(e["order"], e["keys"], e["percent_list"]):
        op = ' style="opacity:.5"' if pct <= 0 else ""
        legend += f'<span><i class="dot d-{key}"{op}></i>{ELEM_HANJA[name]} {pct:.1f}%</span>'

    rows = ""
    for name, key, hanja, cnt, pct in zip(e["order"], e["keys"], e["order_hanja"], e["count_list"], e["percent_list"]):
        zero = " zero" if cnt == 0 else ""
        rows += (
            f'<div class="oh-row{zero}"><span class="oh-name"><b class="e-{key}">{hanja}</b>{name}'
            f'<span class="cnt">· {cnt}개</span></span>'
            f'<span class="oh-track"><i class="oh-fill bg-{key}" style="width:{pct}%"></i>'
            f'<i class="gridline" style="left:25%"></i><i class="gridline" style="left:50%"></i><i class="gridline" style="left:75%"></i></span>'
            f'<span class="oh-val"><small>{hanja}</small>{pct:.1f}%</span></div>'
        )

    strongest, weakest = e["strongest"], e["weakest"]
    missing = e["missing"]
    if missing:
        lead = f"<strong>{E(ELEM_HANJA[strongest])} {e['percent'][strongest]:.1f}%</strong>가 중심이고 <strong>{E(ELEM_HANJA[missing[0]])} 0.0%</strong>는 비어 있습니다. 오행 합계는 언제나 100.0%입니다."
        struct = (f"<b>가장 강한 기운은 {E(ELEM_HANJA[strongest])} {e['percent'][strongest]:.1f}%({e['counts'][strongest]}개)</b>입니다. "
                  f"중심은 크지만 같은 자리를 오래 지키다 흐름을 놓치기 쉽습니다. "
                  f"<b>비어 있는 {E(ELEM_HANJA[missing[0]])} 0.0%(0개)</b>는 {E(ELEM_INFO[missing[0]]['work'])} 기능이 없다는 뜻입니다. 루틴과 문서로 억지로 채워야 합니다.")
    else:
        lead = f"<strong>{E(ELEM_HANJA[strongest])} {e['percent'][strongest]:.1f}%</strong>가 중심이고 <strong>{E(ELEM_HANJA[weakest])} {e['percent'][weakest]:.1f}%</strong>가 가장 얇습니다. 오행 합계는 언제나 100.0%입니다."
        struct = (f"<b>가장 강한 기운은 {E(ELEM_HANJA[strongest])} {e['percent'][strongest]:.1f}%({e['counts'][strongest]}개)</b>입니다. "
                  f"장점은 {E(ELEM_INFO[strongest]['work'])} 쪽에서 나오고, 과해지면 {E(ELEM_INFO[strongest]['shadow'])}{josa(ELEM_INFO[strongest]['shadow'], '으로')} 흐릅니다. "
                  f"가장 얇은 {E(ELEM_HANJA[weakest])} {e['percent'][weakest]:.1f}%({e['counts'][weakest]}개)는 무너뜨리지 않게만 막으면 됩니다.")

    yin = yy["yin"]
    yang = yy["yang"]
    if yin == 8:
        yy_title = "음양 해설 · 여덟 글자가 전부 음(陰)"
        yy_text = (f"겉으로 드러내기보다 속으로 삭이는 시간이 길다는 뜻입니다. 음이 100%라고 약한 사주는 아닙니다. "
                   f"<b>{E(ELEM_HANJA[strongest])}가 받쳐 주는 뚝심</b>이 그만큼 두껍습니다.")
    elif yang == 8:
        yy_title = "음양 해설 · 여덟 글자가 전부 양(陽)"
        yy_text = (f"생각을 밖으로 꺼내고 먼저 움직이는 힘이 강합니다. 양이 100%라고 무조건 좋은 사주는 아닙니다. "
                   f"<b>{E(ELEM_HANJA[weakest])}의 자리를 의식적으로 채워야</b> 균형이 잡힙니다.")
    else:
        yy_title = f"음양 해설 · 음(陰) {yin} : 양(陽) {yang}"
        yy_text = (f"안으로 삭이는 힘과 밖으로 밀어붙이는 힘이 {yin}대{yang}로 맞물립니다. "
                   f"기울어진 쪽을 의식적으로 보완하면 {E(ELEM_INFO[y['yong']]['trait'])}인 용신 {y['yong']}이 살아납니다.")
    yin_pct = yin / 8.0 * 100.0
    # 巳·亥 음양 메모는 한자어 풀이를 걷어내 쉬운 말로 바꿔 싣는다
    sa_hae_note = (("巳·亥는 표준 간지 분류로는 음(陰)이지만, 전통 명리에서는 '겉은 음, 쓰임은 양'으로 보아 "
                    "巳 속 丙火와 亥 속 壬水의 쓰임은 양의 기운으로 읽습니다.") if yy.get("has_sa_hae") else yy["note"])
    stems_txt = "·".join(p[k]["gan"] for k in order)
    branches_txt = "·".join(p[k]["ji"] for k in order)

    body = f'''
{ch_head("五行分布 · 陰陽", "오행 분포와 음양", lead, chip="합계 100.0% 검증", num="行")}

<div class="eight">{eight_cols}</div>

<div class="mt-2 oh-stack" role="img" aria-label="오행 분포: {E(e['check_line'])}">{stack}</div>
<div class="oh-legend">{legend}<span class="lg-note">여덟 글자 기준 · 분모 8</span></div>

<div class="mt-2 oh-rows">{rows}</div>

<div class="mt-2" style="display:grid;grid-template-columns:1.55fr 1fr;gap:2mm;align-items:stretch;">
  <div class="oh-check"><i class="ck">✓</i>합계 검증 &nbsp;{E(e['check_line'].split(' = ')[0])} = <b>{E(e['check_line'].split(' = ')[1])}</b>&nbsp;<span class="muted" style="font-weight:500;font-size:5.9pt;">{E(e['check_line_counts'])}</span></div>
  <div class="card dark" style="padding:1.5mm 2.4mm;display:flex;align-items:center;justify-content:space-between;gap:1mm;">
    <span style="font-family:var(--sans);font-size:5.8pt;font-weight:700;letter-spacing:.08em;color:#E7C987;">용신 · 희신</span>
    <span style="font-family:var(--serif);font-size:8pt;">용신 <b class="e-{y['yong_key']}" style="font-family:var(--hanja);font-size:10.5pt;">{ELEM_HANJA[y['yong']]}</b> · 희신 <b class="e-{y['hui_key']}" style="font-family:var(--hanja);font-size:10.5pt;">{ELEM_HANJA[y['hui']]}</b></span>
  </div>
</div>

<div class="mt-2 note" style="padding:1.9mm 2.8mm;">
  <span class="nk">구조</span>
  <span>{struct}</span>
</div>

<div class="mt-2">
  <div class="sec-h"><span class="n">陰</span><h3>{E(yy_title)}</h3><em>표준 간지 분류</em></div>
  <div class="card yy-card" style="padding:1.9mm 2.8mm;">
    <div class="yy-row" style="grid-template-columns:44mm 1fr 36mm;"><span>천간 {E(stems_txt)} · 지지 {E(branches_txt)}</span><span class="yy-bar" style="margin:0;"><span style="width:{yin_pct:.1f}%;background:#1C1A17;display:block;height:100%"></span></span><span class="yy-total">음(陰) {yin} : 양(陽) {yang}</span></div>
    <p class="txt-sm" style="margin-top:1.2mm;">{yy_text}</p>
  </div>
</div>

<p class="footnote">※ {E(sa_hae_note)}</p>'''
    return {"key": "elements", "label": "五行分布 · 오행 분포와 음양", "body": body}


def _sec_blocks(sections: List[Dict[str, str]]) -> str:
    out = ""
    for i, s in enumerate(sections[:3]):
        out += (
            '<div class="sec-block">'
            f'<div class="sec-h"><span class="n">{STAGE_HANJA[i]}</span><h3>{E(s.get("heading", ""))}</h3></div>'
            f'<p class="txt">{E(s.get("body", ""))}</p></div>'
        )
    return out


def page_self_a(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    c1 = ch["chapters"][0]
    dm = chart["day_master"]
    e = chart["elements"]
    y = chart["yongsin"]
    p = chart["pillars"]
    dm_idx = M.ELEM_KEYS.index(dm["element_key"])
    sc = chart["sipsin_counts"]
    grouped = {}
    for g, n in sc.items():
        if n > 0:
            grouped.setdefault(TEN_GOD_GROUP[g], []).append((g, n))
    # 상위 십성 5개 + 기타
    top = sorted([(g, n) for g, n in sc.items() if n > 0], key=lambda kv: (-kv[1], M.TEN_GODS.index(kv[0])))[:5]
    maxn = max([n for _, n in top] + [1])
    bars = ""
    for g, n in top:
        w = round(n / maxn * 100)
        bars += (f'<div class="bar-line"><span>{g} {TEN_GOD_HANJA[g]}</span><span class="bt"><i class="bf bg-{elems_of_god(g, dm_idx)}" style="display:block;width:{w}%"></i></span>'
                 f'<span class="bv">{n}</span></div>')
    zero_gods = [g for g in ("식신", "상관", "정관", "정재", "편인") if sc.get(g, 0) == 0][:2]
    if zero_gods:
        bars += (f'<div class="bar-line"><span>{" · ".join(f"{g} {TEN_GOD_HANJA[g]}" for g in zero_gods)}</span><span class="bt"><i class="bf" style="display:block;width:0%"></i></span><span class="bv">0</span></div>')

    top_god, top_n = max(sc.items(), key=lambda kv: (kv[1], -M.TEN_GODS.index(kv[0])))
    top_group = TEN_GOD_GROUP[top_god]
    strongest, weakest = e["strongest"], e["weakest"]
    missing = e["missing"]

    def card4(no: str, head: str, txt: str, tint: str = "") -> str:
        cls = f"card {tint}".strip()
        return (f'<div class="{cls}"><b class="h-xs">{no} {E(head)}</b>'
                f'<p class="txt-sm mt-1">{txt}</p></div>')

    c_a = card4("①", f"{top_group} {top_n} · {GROUP_TITLE[top_group]}",
                f"{E(GROUP_DESC[top_group])}{josa(GROUP_DESC[top_group], '이')} 원국의 중심입니다. 강점으로 쓸 때는 판을 벌리는 힘이 되고, 지나치면 같은 자리에서 반복하게 됩니다.", "tint-brass")
    if missing:
        c_b = card4("②", f"{ELEM_HANJA[strongest]} {e['percent'][strongest]:.1f}% · {ELEM_INFO[strongest]['trait']}",
                    f"가장 두꺼운 기운입니다. 장점은 {E(ELEM_INFO[strongest]['work'])} 쪽에서 나오고, 과해지면 {E(ELEM_INFO[strongest]['shadow'])}{josa(ELEM_INFO[strongest]['shadow'], '으로')} 흐릅니다.", "tint-brass")
        c_c = card4("③", f"비어 있는 {ELEM_HANJA[missing[0]]} 0.0% · {ELEM_INFO[missing[0]]['trait']}",
                    f"{E(ELEM_INFO[missing[0]]['work'])} 기능이 원국에 없습니다. 루틴과 문서로 그 자리를 메워야 결과가 남습니다.")
    else:
        c_b = card4("②", f"{ELEM_HANJA[strongest]} {e['percent'][strongest]:.1f}% · {ELEM_INFO[strongest]['trait']}",
                    f"가장 두꺼운 기운입니다. 장점은 {E(ELEM_INFO[strongest]['work'])} 쪽에서 나오고, 과해지면 {E(ELEM_INFO[strongest]['shadow'])}{josa(ELEM_INFO[strongest]['shadow'], '으로')} 흐릅니다.", "tint-brass")
        c_c = card4("③", f"{ELEM_HANJA[weakest]} {e['percent'][weakest]:.1f}% · {ELEM_INFO[weakest]['trait']}",
                    f"가장 얇은 기운입니다. {E(ELEM_INFO[weakest]['work'])}{josa(ELEM_INFO[weakest]['work'], '을')} 일부러 일정에 넣어 {E(ELEM_INFO[weakest]['shadow'])}{josa(ELEM_INFO[weakest]['shadow'], '으로')} 흐르지 않게 관리합니다.")
    c_d = card4("④", f"{p['year']['gan']}{p['year']['gan_ten_god']} + {p['month']['gan']}{p['month']['gan_ten_god']} · 사회성과 현실감",
                f"년주 {p['year']['ganji']}의 {p['year']['gan_ten_god']}{josa(p['year']['gan_ten_god'], '과')} 월주 {p['month']['ganji']}의 {p['month']['gan_ten_god']}{josa(p['month']['gan_ten_god'], '이')} 한 사람 안에 함께 있습니다. "
                f"규율과 현실 감각 사이에서 어느 쪽도 포기하지 못하는 것이 이 원국의 결입니다.")

    quote_cut = (c1.get("cut") or ["안 될 자리에서 버티기"])[0]
    quote_cut = _split_item(quote_cut)[0]

    body = f'''
{ch_head(c1["kicker"], c1["title"], E(c1["lead"]), chip="사주팔자", num="01")}

<div class="split">
  <div class="card">
    <div class="between" style="margin-bottom:1.4mm;"><b class="h-xs">{y['strength']}(身{y['strength'][1]}) · 일간 {dm['gan']}{ELEM_HANJA[dm['element']]}</b><span class="tag ink">{y['strength']} {y['strength_score']}%</span></div>
    <div class="gauge">
      <div class="gauge-bar"><span class="gauge-pin" style="left:{y['strength_score']}%"></span></div>
      <div class="gauge-labels"><span>신약 身弱</span><span>중화</span><span>신강 身强</span></div>
    </div>
    <p class="txt-sm mt-2">여덟 글자 중 {y['support_count']}개가 일간을 돕고 {y['drain_count']}개가 덜어냅니다(生助 {y['support_count']} : 消耗 {y['drain_count']}). <b>{E(y['basis'])}.</b></p>
  </div>
  <div class="card">
    <div class="between" style="margin-bottom:1.4mm;"><b class="h-xs">십성 분포 · 여덟 글자</b><span class="tag calm">{top_god} 중심</span></div>
    <div class="stack-s">{bars}</div>
  </div>
</div>

<div class="mt-3 sec-h"><span class="n">四</span><h3>원국의 네 가지 결</h3><em>이 네 가지가 이 사람의 전부를 설명합니다</em></div>
<div class="split">
  {c_a}
  {c_b}
  {c_c}
  {c_d}
</div>

<div class="mt-3 quote">“이 사주의 가장 큰 적은 경쟁자가 아닙니다. <b>‘{E(quote_cut)}’</b>는 나 자신입니다.”<cite>명리단도 斷道 · PART 01</cite></div>'''
    return {"key": "self-a", "label": "PART 01 · 나의 사주팔자 상세분석", "body": body}


def page_self_b(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    c1 = ch["chapters"][0]
    cut = c1.get("cut") or []
    keep = c1.get("keep") or []

    def item(n: int, s: str, kind: str) -> str:
        head, desc = _split_item(s)
        cls = "ol-num red" if kind == "cut" else "ol-num green"
        desc_html = f'<span style="display:block;font-family:var(--sans);font-size:6.9pt;line-height:1.52;color:var(--ink-2);margin-top:0.4mm;">{E(desc)}</span>' if desc else ""
        return (f'<div class="{cls}" style="gap:2mm;"><i>{n}</i><div>'
                f'<b style="display:block;font-family:var(--serif);font-size:8.5pt;line-height:1.35;color:var(--ink);">{E(head)}</b>'
                f'{desc_html}</div></div>')

    cut_html = "".join(item(i + 1, s, "cut") for i, s in enumerate(cut[:5]))
    keep_html = "".join(item(i + 1, s, "keep") for i, s in enumerate(keep[:5]))
    body = f'''
{ch_head_min(c1["kicker"] + " · 나의 사주팔자 상세분석", "끊을 버릇과, 밀어붙일 강점", chip="사주팔자")}
<p class="txt-sm" style="margin-bottom:3mm;">같은 기운도 어디에 쓰느냐에 따라 강점이 되고 독이 됩니다. 왼쪽은 끊을 습관, 오른쪽은 그대로 밀어붙일 강점입니다.</p>

<div class="split" style="flex:1;min-height:0;">
  <div class="card tint-red" style="display:flex;flex-direction:column;">
    <div class="between" style="margin-bottom:2mm;">
      <b class="h-sm" style="color:#7E2E24;">끊을 버릇</b>
      <span class="tag warn">안 될 자리 · {len(cut[:5])}</span>
    </div>
    <div class="stack-s" style="gap:2.1mm;flex:1;justify-content:space-between;">{cut_html}</div>
  </div>
  <div class="card tint-green" style="display:flex;flex-direction:column;">
    <div class="between" style="margin-bottom:2mm;">
      <b class="h-sm" style="color:#284C38;">밀어붙일 강점</b>
      <span class="tag up">갈 길 · {len(keep[:5])}</span>
    </div>
    <div class="stack-s" style="gap:2.1mm;flex:1;justify-content:space-between;">{keep_html}</div>
  </div>
</div>

<div class="mt-3 note">
  <span class="nk">한 줄 판정</span>
  <span>{E(c1.get("verdict", ""))}</span>
</div>'''
    return {"key": "self-b", "label": "PART 01 · 나의 사주팔자 상세분석", "body": body}


def page_golden_a(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    c2 = ch["chapters"][1]
    y = chart["yongsin"]
    p = chart["pillars"]
    dws = chart["daeun"]["list"]
    notes = ch.get("daeun_notes") or []
    cur = chart.get("current_daeun") or dws[0]
    as_of_y = int(chart["as_of"][:4])
    as_of_m = int(chart["as_of"][5:7])
    car = max(1, as_of_y - int(cur["start_year"]) + 1)
    remain = max(0, int(cur["end_year"]) - as_of_y)

    items = ""
    for i, dw in enumerate(dws[:6]):
        roles = [AI._elem_role(chart, dw["gan_element"]), AI._elem_role(chart, dw["ji_element"])]
        cls = "now" if dw["index"] == cur["index"] else ("gold" if ("용신" in roles or "희신" in roles) and dw["index"] > cur["index"] else "")
        flag = '<span class="nowflag">지금</span>' if cls == "now" else ""
        memo = notes[i] if i < len(notes) else ""
        memo_short = memo.split("·")[-1].strip() if "·" in memo else memo
        items += (
            f'<div class="dw-item {cls}">{flag}'
            f'<span class="age">{dw["age_start"]}–{dw["age_end"]}세</span>'
            f'<span class="pill">{E(dw["ganji"])}</span>'
            f'<span class="yr">{dw["start_year"]}–{dw["end_year"]}</span>'
            f'<span class="el e-{dw["gan_element_key"]}">{ELEM_HANJA[dw["gan_element"]]} · {ELEM_HANJA[dw["ji_element"]]}</span>'
            f'<span class="memo">{E(memo_short)}</span></div>'
        )

    fav = next((d for d in dws if d["index"] > cur["index"] and any(
        AI._elem_role(chart, d[k]) in ("용신", "희신") for k in ("gan_element", "ji_element"))), None)
    fav_txt = f"{fav['start_year']}년 {fav['ganji']}" if fav else "다음 대운"

    sec_now = c2["sections"][0]["body"] if c2.get("sections") else ""
    sec_next = c2["sections"][1]["body"] if len(c2.get("sections", [])) > 1 else ""
    sec_how = c2["sections"][2]["body"] if len(c2.get("sections", [])) > 2 else ""
    year_yn = "양년" if p["year"]["gan_idx"] % 2 == 0 else "음년"
    gender = chart["gender_label"]

    body = f'''
{ch_head(c2["kicker"], c2["title"], E(c2["lead"]), chip="황금기", num="02")}

<div class="between" style="margin-bottom:1.4mm;">
  <b class="h-xs">대운 타임라인 · 10년 단위</b>
  <span style="font-family:var(--sans);font-size:6pt;color:var(--ink-3);">대운수 {E(chart['daeun']['start_label'])} ({E(chart['daeun']['ref_term']['name'])} {fmt_dt(chart['daeun']['ref_term']['at'])} → 출생 {chart['daeun']['ref_term']['days']}일) · {E(chart['daeun']['direction'])}</span>
</div>
<div class="dw">{items}</div>
<div class="dw-arrow"><span>← 年柱 {p['year']['ganji']} ({year_yn} · {gender}) · {chart['daeun']['direction']}으로 월주 {p['month']['ganji']}에서 {'거꾸로' if chart['daeun']['direction'] == '역행' else '차례로'}</span><span>기준: 일간 {chart['day_master']['gan']}{ELEM_HANJA[chart['day_master']['element']]} · 용신 {ELEM_HANJA[y['yong']]} · 희신 {ELEM_HANJA[y['hui']]} →</span></div>

<div class="mt-3 split-3">
  <div class="card dark" style="padding:2.4mm 2.8mm;">
    <small style="font-family:var(--sans);font-size:5.9pt;font-weight:700;letter-spacing:.08em;color:#E7C987;">지금 위치</small>
    <div style="font-family:var(--serif);font-size:12pt;font-weight:700;margin-top:0.6mm;">{E(cur['ganji'])} 대운 {car}년 차</div>
    <p style="font-family:var(--sans);font-size:6.4pt;color:#CFC4B0;margin-top:0.4mm;">{as_of_y}년 {as_of_m}월 기준 · {cur['start_year']}~{cur['end_year']}</p>
  </div>
  <div class="card" style="padding:2.4mm 2.8mm;">
    <small class="h-xs">남은 구간</small>
    <div style="font-family:var(--serif);font-size:12pt;font-weight:700;margin-top:0.6mm;">약 {remain}년</div>
    <p class="txt-sm">{E(sec_now)}</p>
  </div>
  <div class="card tint-brass" style="padding:2.4mm 2.8mm;">
    <small class="h-xs">다음 문</small>
    <div style="font-family:var(--serif);font-size:12pt;font-weight:700;margin-top:0.6mm;color:var(--mok);">{E(fav_txt)}</div>
    <p class="txt-sm">{E(sec_next)}</p>
  </div>
</div>

<div class="mt-3">
  <div class="sec-h"><span class="n">運</span><h3>대운을 읽는 법</h3><em>환경은 10년, 한 해는 세운</em></div>
  <p class="txt">{E(sec_how)}</p>
</div>

<div class="mt-3 note">
  <span class="nk">한 줄 판정</span>
  <span>{E(c2.get("verdict", ""))}</span>
</div>'''
    return {"key": "golden-a", "label": "PART 02 · 내 인생의 황금기", "body": body}


def _month_tag(chart: Dict[str, Any], month: Dict[str, Any]) -> str:
    """챕터 JSON의 월별 tag (없으면 계산)."""
    return month.get("tag") if month.get("tag") in ("up", "calm", "warn") else "calm"


def page_golden_b(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    c2 = ch["chapters"][1]
    annual = chart["annual"]
    top_years = sorted(annual, key=lambda a: -a["score"])[:2]
    low_years = sorted(annual, key=lambda a: a["score"])[:2]
    roadmap = ch.get("roadmap") or []

    def yr_line(a: Dict[str, Any]) -> str:
        return f"{a['year']} {a['ganji']} ({a['score']}점 · {a['gan_element']}·{a['ji_element']})"

    hi_months = [str(m["month"]) for m in ch["monthly"] if m.get("tag") == "up"][:5]
    warn_months = [str(m["month"]) for m in ch["monthly"] if m.get("tag") == "warn"][:5]

    mini_rows = ""
    for r in roadmap[:10]:
        sc = r["score"]
        if sc >= 65:
            badge, bcls = "밀어붙임", "act"
        elif sc >= 52:
            badge, bcls = "해볼 만", "go"
        elif sc >= 40:
            badge, bcls = "버팀", "hold"
        else:
            badge, bcls = "경계", "cut"
        mini_rows += (f'<div class="mini-row"><b>{r["year"]}</b><i>{E(r["ganji"])}</i>'
                      f'<span>{E(r["keyword"])} · {E(r["action"])}</span><span class="verdict {bcls}">{badge}</span></div>')

    body = f'''
{ch_head_min("PART 02 · 내 인생의 황금기", "막히는 시기, 열리는 시기", chip="황금기")}
<div class="split">
  <div class="card tint-red" style="padding:2.6mm 3mm;">
    <div class="between" style="margin-bottom:1.2mm;"><b class="h-xs" style="color:#8E3328;">막히는 시기</b><span class="tag warn">기신 · 구신</span></div>
    <p class="txt-sm">{" / ".join(yr_line(a) for a in low_years)}. 노력 대비 결과가 늦게 도착하고 같은 문제가 반복됩니다.</p>
    <p class="txt-sm mt-1">주의할 달: {", ".join(warn_months) if warn_months else "뚜렷하지 않음"}월</p>
    <p class="txt-sm mt-1" style="color:#8E3328;font-weight:700;">→ 버티지 말고 갈아탈 준비를 하세요</p>
  </div>
  <div class="card tint-green" style="padding:2.6mm 3mm;">
    <div class="between" style="margin-bottom:1.2mm;"><b class="h-xs" style="color:#284C38;">열리는 시기</b><span class="tag up">용신 · 희신</span></div>
    <p class="txt-sm">{" / ".join(yr_line(a) for a in top_years)}. 용신·희신이 들어와 같은 노력에도 결과가 크게 남습니다.</p>
    <p class="txt-sm mt-1">열리는 달: {", ".join(hi_months) if hi_months else "뚜렷하지 않음"}월</p>
    <p class="txt-sm mt-1" style="color:#284C38;font-weight:700;">→ 미리 몸을 옮겨 두세요</p>
  </div>
</div>

<div class="mt-3">
  <div class="sec-h"><span class="n">十</span><h3>열 해의 온도 한눈에</h3><em>연도별 키워드 · 행동 판정</em></div>
  <div class="mini-list">{mini_rows}</div>
</div>

<div class="mt-3 note">
  <span class="nk">한 줄 판정</span>
  <span>{E(c2.get("verdict", ""))}</span>
</div>'''
    return {"key": "golden-b", "label": "PART 02 · 내 인생의 황금기", "body": body}


def page_chapter_generic(chart: Dict[str, Any], ch: Dict[str, Any], idx: int) -> Dict[str, Any]:
    c = ch["chapters"][idx]
    chips_html = sum_chips_html(c.get("chips") or [])
    body = f'''
{ch_head(c["kicker"], c["title"], E(c["lead"]), chip=FOCUS_CHIP.get(c["no"], ""), num=f"{c['no']:02d}")}
<div class="stack section-gap">{_sec_blocks(c.get("sections") or [])}</div>
<div class="mt-3 chip-strip">
  <div class="between"><b class="h-xs">한눈에 보는 네 가지</b><span class="mini-note">집중 분야 4</span></div>
  {chips_html}
</div>
<div class="mt-auto note" style="padding:2.2mm 3mm;">
  <span class="nk">한 줄 판정</span>
  <span>{E(c.get("verdict", ""))}</span>
</div>'''
    return {"key": f"ch-{c['no']}", "label": f"PART {c['no']:02d} · {c['title']}", "body": body}


def key_months(ch: Dict[str, Any]) -> List[int]:
    months = ch["monthly"]
    ups = [m["month"] for m in months if m.get("tag") == "up"]
    warns = [m["month"] for m in months if m.get("tag") == "warn"]
    chosen = (ups[:2] + warns[:2])
    for m in months:
        if len(chosen) >= 4:
            break
        if m["month"] not in chosen:
            chosen.append(m["month"])
    return sorted(chosen[:4])


def page_year_a(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    c9 = ch["chapters"][8]
    ty, ty_gz = chart["target_year"], chart["target_year_ganji"]
    kms = key_months(ch)
    rail = ""
    for m in ch["monthly"]:
        tag = _month_tag(chart, m)
        peak = " peak" if m["month"] in kms else ""
        rail += f'<div class="rail-cell {tag}{peak}"><i></i>{m["month"]}</div>'
    rows = ""
    for m in ch["monthly"]:
        rows += (f'<tr><td style="font-family:var(--serif);font-weight:700;width:9mm;">{m["month"]}월</td>'
                 f'<td style="font-family:var(--hanja);font-weight:700;width:12mm;color:var(--brass-3);">{E(m["ganji"])}</td>'
                 f'<td>{E(m["summary"])}</td>'
                 f'<td style="width:13mm;text-align:right;"><span class="tag {_month_tag(chart, m)}">{TAG_LABEL[_month_tag(chart, m)]}</span></td></tr>')
    body = f'''
{ch_head(c9["kicker"], c9["title"], E(c9["lead"]), chip=f"{ty} {ty_gz}년", num="09")}

<div class="rail">{rail}</div>
<div class="rail-legend">
  <span><i class="d d-mok"></i>상승</span>
  <span><i class="d d-hwa"></i>주의</span>
  <span><i class="d d-to"></i>평온</span>
  <span style="margin-left:auto;color:var(--ink-3);">검은 칸 = 핵심 4개월 ({' · '.join(str(x) for x in kms)}월)</span>
</div>

<div class="mt-2">
  <table class="tbl compact">
    <thead><tr><th>월</th><th>간지</th><th>한 줄 흐름</th><th style="text-align:right;">기조</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
</div>

<div class="mt-3">
  <div class="between" style="margin-bottom:1.2mm;"><b class="h-xs">한눈에 보는 {ty}년의 네 가지</b><span class="mini-note">집중 분야 4</span></div>
  <div class="sum-grid">{sum_chips_html(ch.get("year_chips") or [])[len('<div class="sum-grid">'):-len('</div>')]}</div>
</div>

<div class="mt-2 note" style="padding:2.2mm 3mm;">
  <span class="nk">총평</span>
  <span>{E(c9.get("verdict", ""))}</span>
</div>'''
    return {"key": "year-a", "label": f"PART 09 · {ty}년 월별 상세 흐름", "body": body}


def _month_card(chart: Dict[str, Any], m: Dict[str, Any], tag: str) -> str:
    chips = "".join(f'<div class="mc-chip"><b>{E(c["label"])}</b><span>{E(c["text"])}</span></div>' for c in (m.get("chips") or [])[:4])
    todos = "".join(f"<span>{E(t)}</span>" for t in (m.get("todos") or [])[:3])
    return (
        '<div class="mc">'
        f'<div class="mc-head"><span class="mc-no">{m["month"]}월</span><span class="mc-gz">{E(m["ganji"])}</span>'
        f'<span class="tag ink">{E(m.get("theme", ""))}</span><span class="spacer"></span><span class="tag {tag}">{TAG_LABEL[tag]}</span></div>'
        f'<div class="mc-body"><p class="mc-title">{E(m.get("summary", ""))}</p><p class="mc-text">{E(m.get("text", ""))}</p>'
        f'<div class="mc-todo">{todos}</div>'
        f'<div class="mc-notes"><div><b>왜 이 달인가</b><span>{E(m.get("why", ""))}</span></div>'
        f'<div><b>피할 것</b><span>{E(m.get("avoid", ""))}</span></div></div>'
        f'<div class="mc-tip"><b>이 달의 처방</b><span>{E(m.get("tip", ""))}</span></div></div>'
        f'<div class="mc-chips">{chips}</div></div>'
    )


def page_year_keymonths(chart: Dict[str, Any], ch: Dict[str, Any], part: int, kms: List[int]) -> Dict[str, Any]:
    ty = chart["target_year"]
    ms = [ch["monthly"][m - 1] for m in kms]
    cards = "".join(_month_card(chart, m, _month_tag(chart, m)) for m in ms)
    half = "상반기" if max(kms) <= 6 else ("하반기" if min(kms) >= 7 else "상·하반기")
    title = f"핵심 4개월 {'①②'[part]} · {half} ({' · '.join(str(m) + '월' for m in kms)})"
    body = f'''
{ch_head_min(f"PART 09 · {ty}년 월별 상세 흐름", title, chip=f"{ty} {chart['target_year_ganji']}년")}
<div class="stack grow" style="gap:2.6mm;">
{cards}
</div>'''
    return {"key": f"year-{part + 1}", "label": f"PART 09 · {ty}년 월별 상세 흐름", "body": body}


def page_year_quarters(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    ty, ty_gz = chart["target_year"], chart["target_year_ganji"]
    months = ch["monthly"]
    qnames = ["1Q", "2Q", "3Q", "4Q"]
    cards = ""
    for q in range(4):
        ms = months[q * 3: q * 3 + 3]
        gzs = " ".join(m["ganji"] for m in ms)
        tags = [_month_tag(chart, m) for m in ms]
        ups, warns = tags.count("up"), tags.count("warn")
        if ups >= 2:
            qtitle = "문이 열리는 분기, 움직일 일을 몰아넣으세요"
        elif warns >= 2:
            qtitle = "막는 분기, 지출과 감정을 줄이세요"
        elif ups >= 1:
            qtitle = "고르는 분기, 한 걸음만 옮기세요"
        else:
            qtitle = "다지는 분기, 루틴을 지키세요"
        qtext = " ".join(f"{m['month']}월에는 {str(m['summary']).rstrip('.')}." for m in ms)
        # 대표 월: up > calm > warn
        prio = {"up": 3, "calm": 2, "warn": 1}
        rep = max(ms, key=lambda m: prio[_month_tag(chart, m)])
        chips = "".join(f'<div class="qc-chip"><b>{E(c["label"])}</b><span>{E(c["text"])}</span></div>' for c in (rep.get("chips") or [])[:4])
        cards += (
            f'<div class="qc"><div class="qc-top"><span class="qc-q">{qnames[q]}</span><span class="qc-gz">{q * 3 + 1}~{q * 3 + 3}월 · {E(gzs)}</span></div>'
            f'<p class="qc-title">{E(qtitle)}</p><p class="qc-text">{E(qtext)}</p>'
            f'<div class="qc-chips">{chips}</div></div>'
        )
    c9 = ch["chapters"][8]
    body = f'''
{ch_head_min(f"PART 09 · {ty}년 월별 상세 흐름", f"{ty}년 분기 흐름 · 네 개의 계절", chip=f"{ty} {ty_gz}년")}
<div class="split" style="flex:1;min-height:0;gap:2.4mm;">{cards}</div>
<div class="mt-3 note">
  <span class="nk">분기 한 줄</span>
  <span>{E(c9.get("verdict", ""))}</span>
</div>'''
    return {"key": "year-5", "label": f"PART 09 · {ty}년 월별 상세 흐름", "body": body}


def page_roadmap_a(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    c10 = ch["chapters"][9]
    ty = chart["target_year"]
    roadmap = ch.get("roadmap") or []
    bars = ""
    for r in roadmap[:10]:
        sc = r["score"]
        cls = "hi" if sc >= 65 else ("lo" if sc < 40 else "")
        h = round(sc * 0.185, 1)
        bars += (f'<div class="temp-col {cls}"><span class="val">{sc}</span>'
                 f'<span class="bar" style="height:{h}mm"></span>'
                 f'<span class="lbl">{r["year"]}</span><span class="gz">{E(r["ganji"])}</span></div>')
    top3 = sorted(roadmap, key=lambda r: -r["score"])[:3]
    win_cards = ""
    for i, r in enumerate(top3):
        win_cards += (
            f'<div class="card tint-brass" style="padding:2.6mm 2.8mm;">'
            f'<div class="between"><span class="tag brass">창 {"①②③"[i]}</span><span style="font-family:var(--sans);font-size:6pt;color:var(--ink-3);">{r["year"]} · {r["score"]}점</span></div>'
            f'<b style="display:block;font-family:var(--serif);font-size:10.4pt;margin-top:1.2mm;">{E(r["keyword"])}</b>'
            f'<p class="txt-sm mt-1">{E(r["text"])}</p>'
            f'<p class="txt-sm" style="margin-top:1mm;color:var(--brass-3);font-weight:700;">→ {E(r["action"])}</p></div>'
        )
    body = f'''
{ch_head(c10["kicker"], c10["title"], E(c10["lead"]), chip=f"{ty}~{ty + 9}", num="10")}

<div class="card" style="padding:2.4mm 3.2mm 2.2mm;">
  <div class="between" style="margin-bottom:0.6mm;">
    <b class="h-xs">운의 온도 · {ty}~{ty + 9}</b>
    <span class="mini-note">절대 예언이 아닙니다. 같은 노력에도 결과가 더 크게 나오는 구간의 높낮이입니다.</span>
  </div>
  <div class="temp" style="height:30mm;">{bars}</div>
</div>

<div class="mt-3">
  <div class="sec-h"><span class="n">三</span><h3>세 번의 창 · 무엇을 하는가</h3><em>{ty}~{ty + 9}</em></div>
  <div class="split-3">{win_cards}</div>
</div>

<div class="mt-3 note">
  <span class="nk">한 줄 판정</span>
  <span>{E(c10.get("verdict", ""))}</span>
</div>'''
    return {"key": "roadmap-a", "label": f"PART 10 · 향후 10년 로드맵 {ty}~{ty + 9}", "body": body}


def _year_card(chart: Dict[str, Any], r: Dict[str, Any], cls: str) -> str:
    sc = r["score"]
    if sc >= 65:
        badge, bcls = "밀어붙임", "act"
    elif sc >= 52:
        badge, bcls = "해볼 만", "go"
    elif sc >= 40:
        badge, bcls = "버팀", "hold"
    else:
        badge, bcls = "경계", "cut"
    return (
        f'<div class="yc {cls}"><div class="yc-l"><div class="yc-yr">{r["year"]}</div><div class="yc-gz">{E(r["ganji"])} · {sc}점</div></div>'
        f'<div><div class="yc-kw">{E(r["keyword"])}</div><div class="yc-txt">{E(r["text"])}</div><div class="yc-act">→ {E(r["action"])}</div></div>'
        f'<div><span class="verdict {bcls}">{badge}</span></div></div>'
    )


def page_roadmap_cards(chart: Dict[str, Any], ch: Dict[str, Any], part: int) -> Dict[str, Any]:
    ty = chart["target_year"]
    roadmap = ch.get("roadmap") or []
    rows = roadmap[part * 5: part * 5 + 5]
    as_of_y = int(chart["as_of"][:4])
    cards = ""
    for r in rows:
        cls = "now" if r["year"] == as_of_y else ("gold" if r["score"] >= 65 else "")
        cards += _year_card(chart, r, cls)
    y0, y1 = rows[0]["year"], rows[-1]["year"]
    if part == 0:
        line = " → ".join(f"{r['keyword']}" for r in rows)
        bottom = f'<div class="mt-2 note" style="padding:2.2mm 3mm;"><span class="nk">5년 한 줄</span><span>{E(line)}</span></div>'
    else:
        top = max(roadmap, key=lambda r: r["score"])
        bottom = (f'<div class="mt-2 card dark" style="padding:2.6mm 3.2mm;display:flex;align-items:center;justify-content:space-between;gap:3mm;">'
                  f'<div><small style="font-family:var(--sans);font-size:5.9pt;font-weight:700;letter-spacing:.1em;color:#E7C987;">지금 해야 할 단 하나</small>'
                  f'<p style="font-family:var(--serif);font-size:10pt;line-height:1.5;margin-top:0.6mm;"><b>{top["year"]}년 {E(top["keyword"])}.</b> {E(top["action"])}</p></div>'
                  f'<span class="stamp" style="width:11mm;height:11mm;font-size:9.6pt;writing-mode:vertical-rl;text-orientation:upright;transform:rotate(-3deg);flex:none;">斷道</span></div>')
    body = f'''
{ch_head_min(f"PART 10 · 향후 10년 로드맵 {ty}~{ty + 9}", f"연도별 카드 {'①②'[part]} · {y0}~{y1}", chip=f"{ty}~{ty + 9}")}
<div class="stack spread grow" style="gap:2.2mm;">
{cards}
</div>
{bottom}'''
    return {"key": f"roadmap-{part + 1}", "label": f"PART 10 · 향후 10년 로드맵 {ty}~{ty + 9}", "body": body}


# ---------------------------------------------------------------------------
# 기본 분석(9,900원) 전용 페이지 — 6~8쪽 구성
#   표지 → 사주원국표 → 오행 분포·음양 → 핵심 기질과 용신 →
#   2027 세운과 핵심 흐름 → 고민 질문 심층 풀이 → 실천 조언과 마무리 → 판권
# ---------------------------------------------------------------------------
def _basic_cards3(items: List[Tuple[str, str, str, str]]) -> str:
    """(kind, small, big, text) 3장 요약 카드 — kind: dark | brass | green | red | plain"""
    out = ""
    for kind, small, big, text in items:
        if kind == "dark":
            out += ('<div class="card dark" style="padding:2.4mm 2.8mm;">'
                    f'<small style="font-family:var(--sans);font-size:5.9pt;font-weight:700;letter-spacing:.08em;color:#E7C987;">{small}</small>'
                    f'<div style="font-family:var(--serif);font-size:11.6pt;font-weight:700;margin-top:0.6mm;">{big}</div>'
                    f'<p style="font-family:var(--sans);font-size:6.4pt;line-height:1.55;color:#CFC4B0;margin-top:0.5mm;">{text}</p></div>')
        else:
            cls = {"brass": "card tint-brass", "green": "card tint-green", "red": "card tint-red"}.get(kind, "card")
            big_col = {"green": "color:#284C38;", "red": "color:#7E2E24;"}.get(kind, "")
            out += (f'<div class="{cls}" style="padding:2.4mm 2.8mm;">'
                    f'<small class="h-xs">{small}</small>'
                    f'<div style="font-family:var(--serif);font-size:11.6pt;font-weight:700;margin-top:0.6mm;{big_col}">{big}</div>'
                    f'<p class="txt-sm" style="margin-top:0.5mm;">{text}</p></div>')
    return f'<div class="split-3">{out}</div>'


def page_basic_core(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    """기본 분석 · 페이지 4 — 타고난 기질과 용신."""
    c1 = ch["chapters"][0]
    dm = chart["day_master"]
    y = chart["yongsin"]
    e = chart["elements"]
    strongest, weakest = e["strongest"], e["weakest"]
    missing = e["missing"]
    pct_s = f"{e['percent'][strongest]:.1f}%"
    weak_txt = (f"{E(ELEM_HANJA[missing[0]])} {e['percent'][missing[0]]:.1f}%{josa(missing[0], '이')} 아예 비어 있습니다. "
                f"{E(ELEM_INFO[missing[0]]['work'])} 기능은 타고난 게 없으니 루틴과 문서로 억지로 메워야 합니다." if missing else
                f"{E(ELEM_HANJA[weakest])} {e['percent'][weakest]:.1f}%가 가장 얇습니다. {E(ELEM_INFO[weakest]['shadow'])}{josa(ELEM_INFO[weakest]['shadow'], '으로')} 흐르지 않게만 막으면 됩니다.")
    cards = _basic_cards3([
        ("dark", "일간(나) · 강약", f"{E(dm['gan'])}{E(ELEM_HANJA[dm['element']])} · {E(y['strength'])}",
         f"{E(y['strength'])}({E(AI.TERM_GLOSS.get(y['strength'], ''))}) · 강약 점수 {y['strength_score']}% · 돕는 글자 {y['support_count']}개, 덜어내는 {y['drain_count']}개"),
        ("brass", "용신 · 희신", f"용신 {E(ELEM_HANJA[y['yong']])} · 희신 {E(ELEM_HANJA[y['hui']])}",
         f"용신({E(AI.TERM_GLOSS['용신'])})은 {E(ELEM_INFO[y['yong']]['trait'])}인 {E(y['yong'])}, 희신({E(AI.TERM_GLOSS['희신'])})은 {E(y['hui'])}입니다."),
        ("plain", f"중심 오행 · {E(ELEM_HANJA[strongest])} {pct_s}", f"{E(ELEM_HANJA[strongest])} {pct_s} 중심",
         f"{E(ELEM_INFO[strongest]['trait'])}, 장점은 {E(ELEM_INFO[strongest]['work'])}, 과해지면 {E(ELEM_INFO[strongest]['shadow'])}{josa(ELEM_INFO[strongest]['shadow'], '으로')} 흐릅니다. {weak_txt}"),
    ])
    body = f'''
{ch_head("핵심 기질 · CORE", "타고난 기질과 용신", E(c1.get("lead", "")), chip="기본 분석", num="質")}
{cards}
<div class="mt-3 stack section-gap">{_sec_blocks(c1.get("sections") or [])}</div>
<div class="mt-2 note" style="padding:2.2mm 3mm;">
  <span class="nk">한 줄 판정</span>
  <span>{E(c1.get("verdict", ""))}</span>
</div>'''
    return {"key": "basic-core", "label": "핵심 기질 · CORE", "body": body}


def page_basic_year(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    """기본 분석 · 페이지 5 — 2027 세운과 핵심 흐름."""
    c9 = ch["chapters"][8]
    ty, ty_gz = chart["target_year"], chart["target_year_ganji"]
    months = ch["monthly"]
    up = [str(m["month"]) for m in months if _month_tag(chart, m) == "up"]
    warn = [str(m["month"]) for m in months if _month_tag(chart, m) == "warn"]
    an = next((a for a in chart["annual"] if a["year"] == ty), chart["annual"][0])
    score = int(an.get("score", 0))
    tag = "up" if score >= 58 else ("warn" if score < 42 else "calm")
    role_g = f"{E(an['gan_role'])}({E(AI.TERM_GLOSS.get(an['gan_role'], ''))})" if an['gan_role'] in AI.TERM_GLOSS else E(an['gan_role'])
    role_j = f"{E(an['ji_role'])}({E(AI.TERM_GLOSS.get(an['ji_role'], ''))})" if an['ji_role'] in AI.TERM_GLOSS else E(an['ji_role'])
    cards = _basic_cards3([
        ("dark", "세운 · 운의 온도", f"{ty} {E(ty_gz)}년 · {score}점",
         f"천간(위 글자) {E(an['gan'])} {E(an['gan_element'])}·{role_g} · 지지(아래 글자) {E(an['ji'])} {E(an['ji_element'])}·{role_j}"),
        ("green", "열리는 달 · 상승", (", ".join(up[:5]) + "월") if up else "뚜렷하지 않음",
         "면접·제안·협상, 미뤄 둔 일은 이 달에 꺼내세요. 밀어야 할 달입니다."),
        ("red", "주의할 달", (", ".join(warn[:5]) + "월") if warn else "뚜렷하지 않음",
         "큰 지출·감정 계약·말로만 하는 약속은 이 달에 끊으세요."),
    ])
    rows = ""
    for m in months:
        t = _month_tag(chart, m)
        rows += (f'<tr><td style="font-family:var(--serif);font-weight:700;width:9mm;">{m["month"]}월</td>'
                 f'<td style="font-family:var(--hanja);font-weight:700;width:12mm;color:var(--brass-3);">{E(m["ganji"])}</td>'
                 f'<td>{E(m["summary"])}</td>'
                 f'<td style="width:13mm;text-align:right;"><span class="tag {t}">{TAG_LABEL[t]}</span></td></tr>')
    body = f'''
{ch_head(c9.get("kicker") or f"PART 09 · {ty}년 세운", f"{ty} {ty_gz}년 · 세운과 핵심 흐름", E(c9.get("lead", "")), chip="기본 분석", num="歲")}
{cards}
<div class="mt-3">
  <table class="tbl compact">
    <thead><tr><th>월</th><th>간지</th><th>한 줄 흐름</th><th style="text-align:right;">기조</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
</div>
<div class="mt-3">
  <div class="between" style="margin-bottom:1mm;"><b class="h-xs">한눈에 보는 {ty}년의 네 가지</b><span class="mini-note">집중 분야 4</span></div>
  {sum_chips_html(ch.get("year_chips") or [])}
</div>
<div class="mt-2 note" style="padding:2.2mm 3mm;">
  <span class="nk">총평</span>
  <span>{E(c9.get("verdict", ""))}</span>
</div>'''
    return {"key": "basic-year", "label": f"{ty}년 세운 · 핵심 흐름", "body": body}


def page_basic_consult(chart: Dict[str, Any], ch: Dict[str, Any], consult: Dict[str, Any]) -> Dict[str, Any]:
    """기본 분석 · 고객 맞춤 고민 질문 전용 심층 풀이."""
    q = str(consult.get("question") or "").strip()
    focus = consult.get("focus") or []
    secs = consult.get("sections") or []
    q_html = ""
    if q:
        q_html = (f'<div class="mt-2 quote">“{E(q)}”'
                  f'<cite>신청서에 남겨 주신 질문{(" · " + E(" · ".join(focus))) if focus else ""}</cite></div>')
    elif focus:
        q_html = f'<p class="txt-sm mt-2">집중 분야 · <b>{E(" · ".join(focus))}</b></p>'
    body = f'''
{ch_head("고민 질문 · PRIVATE CONSULT", consult.get("title") or "고민 질문 풀이", E(consult.get("lead", "")), chip="질문 맞춤 풀이", num="問")}
{q_html}
<div class="mt-3 stack section-gap">{_sec_blocks(secs)}</div>
<div class="mt-3 note" style="padding:2.2mm 3mm;">
  <span class="nk">한 줄 판정</span>
  <span>{E(consult.get("verdict", ""))}</span>
</div>'''
    return {"key": "basic-consult", "label": "고민 질문 · PRIVATE CONSULT", "body": body}


def page_basic_action(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    """기본 분석 · 페이지 6 — 실천 조언과 마무리."""
    c8 = ch["chapters"][7]
    y = chart["yongsin"]
    roadmap = ch.get("roadmap") or []
    top3 = sorted(roadmap, key=lambda r: -r["score"])[:3]
    low1 = sorted(roadmap, key=lambda r: r["score"])[:1]
    cards = _basic_cards3([
        ("green", "용신 · 매일 채울 것", f"{E(y['yong'])} · {E(ELEM_INFO[y['yong']]['color'])}",
         f"{E(ELEM_INFO[y['yong']]['habit'])}. 동선은 {E(ELEM_INFO[y['yong']]['direction'])}부터 바꾸세요."),
        ("brass", "희신 · 곁에 둘 것", f"{E(y['hui'])} · {E(ELEM_INFO[y['hui']]['color'])}",
         f"{E(ELEM_INFO[y['hui']]['habit'])}. {E(ELEM_INFO[y['hui']]['direction'])} 방향 모임·자리를 하나 늘리세요."),
        ("red", "기신 · 줄일 것", f"{E(y['gi'])} · {E(ELEM_INFO[y['gi']]['color'])}",
         f"{E(ELEM_INFO[y['gi']]['color'])}{josa(ELEM_INFO[y['gi']]['color'], '은')} 소품만 남기고, {E(ELEM_INFO[y['gi']]['season'])} 큰 결정은 하루 묵히세요. 그 사람·그 자리도 같이 줄이세요."),
    ])
    win_txt = ", ".join(f"{r['year']} {E(r['ganji'])}({r['score']}점)" for r in top3) if top3 else ""
    low_txt = f"{low1[0]['year']} {E(low1[0]['ganji'])}({low1[0]['score']}점)" if low1 else ""
    roadmap_html = ""
    if win_txt:
        roadmap_html = (f'<p class="txt-sm mt-2"><b>10년의 창</b> · {win_txt}'
                        + (f" / 가장 다지는 해 {low_txt}" if low_txt else "") + "</p>")
    body = f'''
{ch_head("마무리 · ACTION", "실천 조언과 마무리", E(c8.get("lead", "")), chip="기본 분석", num="行")}
{cards}
<div class="mt-3 stack section-gap">{_sec_blocks(c8.get("sections") or [])}</div>
{roadmap_html}
<div class="mt-2 note" style="padding:2.2mm 3mm;">
  <span class="nk">한 줄 판정</span>
  <span>{E(c8.get("verdict", ""))}</span>
</div>'''
    return {"key": "basic-action", "label": "마무리 · ACTION", "body": body}


def page_summary_compact(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    """basic 패키지용 1장 핵심 요약 — 10 PART 한 줄 판정 + 4 요약 칩."""
    items = ""
    for c in ch["chapters"]:
        items += (f'<div class="mini-row" style="grid-template-columns:20mm 1fr;"><b style="font-family:var(--sans);font-size:6.2pt;color:var(--brass-3);">PART {c["no"]:02d}</b>'
                  f'<span style="white-space:normal;font-family:var(--serif);font-size:7.4pt;color:var(--ink);line-height:1.45;">{E(c.get("verdict", ""))}</span></div>')
    body = f'''
{ch_head("핵심 요약 · SUMMARY", "열 개의 장, 한눈에", f"{E(chart['name'])} 님의 원국에서 뽑은 한 줄 판정입니다. 자세한 풀이는 고급 종합(29,800원)에서 열 개의 장으로 이어집니다.", chip="기본 분석", num="要")}
<div class="stack-s" style="gap:1.3mm;">{items}</div>
<div class="mt-3 chip-strip">
  <div class="between"><b class="h-xs">한눈에 보는 네 가지</b><span class="mini-note">{chart['target_year']}년 기준</span></div>
  {sum_chips_html(ch.get("year_chips") or [])}
</div>'''
    return {"key": "summary", "label": "핵심 요약 · SUMMARY", "body": body}


def page_snapshot(chart: Dict[str, Any], ch: Dict[str, Any]) -> Dict[str, Any]:
    """v3 — 표지 바로 다음 p.2 '질문 직답 + 핵심 요약' (basic·premium·duo 공통 · 1쪽).

    상단: 신청서 질문 원문 + 결론부터 두괄식 직답(질문이 없으면 '올해 가장 먼저 확인해야 할 핵심 3가지')
    중단: 한눈에 보는 핵심 요약 4칸(한 줄 정의 · 2027 키워드 3개&총점 · BEST/조심 달 · 끊을 것/잡을 것)
    하단: 본문 브리지 1줄
    """
    snap = ch.get("snapshot") if isinstance(ch.get("snapshot"), dict) else {}
    q = str(ch.get("question") or "").strip()
    ty = chart["target_year"]
    ty_gz = chart["target_year_ganji"]
    an = next((a for a in chart["annual"] if int(a.get("year", 0)) == int(ty)), chart["annual"][0])
    score = max(0, min(100, int(an.get("score", 0))))
    verdict = E(snap.get("verdict", ""))
    answer = E(snap.get("answer", ""))
    action = E(snap.get("action", ""))
    one_liner = E(snap.get("one_liner", ""))
    best_m = int(snap.get("best_month", 0) or 0)
    warn_m = int(snap.get("warn_month", 0) or 0)
    best_reason = E(snap.get("best_reason", ""))
    warn_reason = E(snap.get("warn_reason", ""))
    cut_one = E(snap.get("cut_one", ""))
    keep_one = E(snap.get("keep_one", ""))
    kws = [E(k) for k in (snap.get("keywords") or [])][:3]

    if q:
        q_html = "<br>".join(E(line) for line in q.splitlines() if line.strip())
        top_title = "당신의 질문에 대한 핵심 답"
        top_body = f'''  <div class="snap-q">“{q_html}”<cite>신청서에 남겨 주신 질문 원문</cite></div>
  <div class="snap-rule"></div>
  <div class="snap-verdict">{verdict}</div>
  <p class="snap-answer">{answer}</p>
  <div class="snap-action"><b>지금 당장 할 행동 1가지</b><span>{action}</span></div>'''
        chip = "질문 직답"
    else:
        chk_html = ""
        for i, c in enumerate((snap.get("checks") or [])[:3]):
            if isinstance(c, dict):
                chk_html += (f'<div class="snap-check"><i>{STAGE_HANJA[i]}</i><div>'
                             f'<b>{E(c.get("title", ""))}</b><span>{E(c.get("text", ""))}</span></div></div>')
        top_title = f"{ty}년, 가장 먼저 확인해야 할 핵심 3가지"
        top_body = f'''  <div class="snap-verdict">{verdict}</div>
  <div class="snap-checks">{chk_html}</div>
  <div class="snap-action"><b>지금 당장 할 행동 1가지</b><span>{action}</span></div>'''
        chip = f"{ty}년 핵심"
    kw_html = "".join(f'<span class="snap-kw">{k}</span>' for k in kws)
    body = f'''
{ch_head_min("먼저 보는 답 · THE ANSWER", "질문 직답 · 핵심 요약", chip=chip)}
<section class="snap-top">
  <div class="snap-top-h">{E(top_title)}</div>
  {top_body}
</section>
<div class="snap-sec"><b>한눈에 보는 핵심 요약</b><span>AT A GLANCE · {ty} {E(ty_gz)}</span></div>
<div class="snap-grid">
  <div class="snap-card sb-brass">
    <small>당신의 한 줄 정의</small>
    <div class="snap-def">{one_liner}</div>
  </div>
  <div class="snap-card sb-plain">
    <small>{ty}년 키워드 3개 &amp; 총점</small>
    <div class="snap-score"><b>{score}</b><i>점</i><em>/ 100점</em></div>
    <div class="score-bar"><i style="width:{score}%"></i></div>
    <div class="snap-kws">{kw_html}</div>
  </div>
  <div class="snap-card sb-green">
    <small>BEST 달 · 조심할 달</small>
    <div class="snap-mo"><b class="up">{best_m}월</b><div><em>BEST · 기회</em><span>{best_reason}</span></div></div>
    <div class="snap-mo"><b class="warn">{warn_m}월</b><div><em>조심 · 주의</em><span>{warn_reason}</span></div></div>
  </div>
  <div class="snap-card sb-red">
    <small>당장 끊을 것 1개 / 잡을 것 1개</small>
    <div class="snap-mo"><b class="cut">끊기</b><div><em>당장 끊을 것</em><span>{cut_one}</span></div></div>
    <div class="snap-mo"><b class="keep">잡기</b><div><em>당장 잡을 것</em><span>{keep_one}</span></div></div>
  </div>
</div>
<p class="snap-bridge">이 결론이 왜 나왔는지, 아래 본문에서 원국 근거와 월별 실행법까지 하나씩 풀어 드립니다.</p>'''
    return {"key": "snapshot", "label": "질문 직답 · 핵심 요약", "body": body}


def page_colophon(chart: Dict[str, Any], ch: Dict[str, Any], total_for_text: str, edition: str) -> Dict[str, Any]:
    p = chart["pillars"]
    y = chart["yongsin"]
    lunar = chart.get("lunar_date")
    lunar_txt = ""
    if lunar:
        leap = " 윤달" if lunar.get("isLeap") else " 평달"
        lunar_txt = f" · 음력 {lunar['year']}. {lunar['month']:02d}. {lunar['day']:02d}{leap}"
    time_txt = "정오 12:00 기준(모름)" if chart["input"]["time_unknown_noon"] else chart["input"]["effective_time"]
    body = f'''
<div class="colo">
  <span class="stamp colo-seal">斷道</span>
  <div class="colo-brand">명리단도</div>
  <p class="colo-sub">안 될 자리는 끊고, 갈 길만 남깁니다.</p>

  <div class="colo-meta" style="margin-top:8mm;">
    <div><span style="font-family:var(--sans);font-size:6.2pt;font-weight:700;letter-spacing:.06em;color:var(--brass-3);padding-top:.4mm;">제목</span><span>명리단도 사주 프라이빗 분석서 · {E(chart['name'])} 님</span></div>
    <div><span style="font-family:var(--sans);font-size:6.2pt;font-weight:700;letter-spacing:.06em;color:var(--brass-3);padding-top:.4mm;">기준</span><span>양력 {fmt_dot(chart['solar_date'])} {time_txt}{lunar_txt} · {chart['hour_hanja']} ({chart['gender_label']})</span></div>
    <div><span style="font-family:var(--sans);font-size:6.2pt;font-weight:700;letter-spacing:.06em;color:var(--brass-3);padding-top:.4mm;">원국</span><span>{p['day']['ganji']} 일주 · 시 {p['hour']['ganji']} · 월 {p['month']['ganji']} · 년 {p['year']['ganji']} · 용신 {ELEM_HANJA[y['yong']]} / 희신 {ELEM_HANJA[y['hui']]}</span></div>
    <div><span style="font-family:var(--sans);font-size:6.2pt;font-weight:700;letter-spacing:.06em;color:var(--brass-3);padding-top:.4mm;">판형</span><span>A5 148 × 210mm · {E(total_for_text)} · 2026년 12월 · {E(edition)}</span></div>
    <div><span style="font-family:var(--sans);font-size:6.2pt;font-weight:700;letter-spacing:.06em;color:var(--brass-3);padding-top:.4mm;">발행</span><span>명리단도 斷道 · 사주 프라이빗 분석</span></div>
  </div>

  <p class="txt-sm muted" style="margin-top:4mm;text-align:center;line-height:1.7;">이 문서는 명리적 관점의 참고 자료이며<br>의학적 진단·법률·투자 판단을 대신하지 않습니다.</p>

  <div class="colo-end">MYEONGLI DAN-DO · 斷道 · © 2027 · PRIVATE EDITION</div>
</div>'''
    return {"key": "colophon", "label": "판권 · COLOPHON", "body": body}


# ---------------------------------------------------------------------------
# 궁합 페이지 (duo)
# ---------------------------------------------------------------------------
def compat_pages(chart_a: Dict[str, Any], chart_b: Dict[str, Any], compt: Dict[str, Any]) -> List[Dict[str, Any]]:
    a, b = chart_a, chart_b

    def eight_mini(pl_chart: Dict[str, Any]) -> str:
        out = ""
        labels = {"hour": "시", "day": "일", "month": "월", "year": "년"}
        for k in ("hour", "day", "month", "year"):
            pl = pl_chart["pillars"][k]
            out += (f'<div class="eight-col"><div class="ec-top">{labels[k]}</div>'
                    f'<div class="ec-ch a e-{pl["gan_element_key"]}">{E(pl["gan"])}</div>'
                    f'<div class="ec-ch b e-{pl["ji_element_key"]}">{E(pl["ji"])}</div></div>')
        return f'<div class="eight">{out}</div>'

    def person_card(c: Dict[str, Any]) -> str:
        dm = c["day_master"]
        y = c["yongsin"]
        return (f'<div class="card"><div class="between"><b class="h-xs">{E(c["name"])} 님 · {E(c["gender_label"])}</b>'
                f'<span class="tag ink">{dm["day_pillar"]} 일주</span></div>'
                f'{eight_mini(c)}'
                f'<p class="txt-sm mt-2">일간 {dm["gan"]}{ELEM_HANJA[dm["element"]]} · {y["strength"]} · 용신 {ELEM_HANJA[y["yong"]]} · 희신 {ELEM_HANJA[y["hui"]]}</p>'
                f'<p class="txt-sm">{" · ".join(f"{k} {v:.1f}%" for k, v in zip(c["elements"]["order_hanja"], c["elements"]["percent_list"]))}</p></div>')

    score = int(compt.get("score", 50))
    secs = compt.get("sections") or []
    chips = sum_chips_html(compt.get("chips") or [])

    page1 = f'''
{ch_head("궁합 · COMPATIBILITY", compt.get("title", "궁합 분석"), E(compt.get("lead", "")), chip="궁합 분석", num="緣")}
<div class="cmpg">
  {person_card(a)}
  {person_card(b)}
</div>
<div class="mt-3 card" style="padding:2.4mm 3mm;">
  <div class="between" style="margin-bottom:1.2mm;"><b class="h-xs">궁합 점수</b><span style="font-family:var(--serif);font-size:12pt;font-weight:700;">{score}<small style="font-family:var(--sans);font-size:6.4pt;color:var(--ink-3);"> / 100</small></span></div>
  <div class="score-bar"><i style="width:{score}%"></i></div>
  <p class="txt-sm mt-2">{E(secs[0]["body"] if secs else "")}</p>
</div>
<div class="mt-3">
  <div class="between" style="margin-bottom:1.2mm;"><b class="h-xs">두 사람에게 남는 네 가지</b><span class="mini-note">집중 분야 4</span></div>
  {chips}
</div>'''

    page2_secs = ""
    for i, s in enumerate(secs[1:3]):
        page2_secs += (f'<div class="sec-block"><div class="sec-h"><span class="n">{STAGE_HANJA[i + 1]}</span><h3>{E(s["heading"])}</h3></div>'
                       f'<p class="txt">{E(s["body"])}</p></div>')
    strengths = "".join(f'<div class="ol-num green" style="gap:2mm;"><i>{i + 1}</i><div><span style="display:block;font-family:var(--serif);font-size:7.8pt;line-height:1.5;color:var(--ink);">{E(x)}</span></div></div>' for i, x in enumerate(compt.get("strengths") or []))
    cautions = "".join(f'<div class="ol-num red" style="gap:2mm;"><i>{i + 1}</i><div><span style="display:block;font-family:var(--serif);font-size:7.8pt;line-height:1.5;color:var(--ink);">{E(x)}</span></div></div>' for i, x in enumerate(compt.get("cautions") or []))
    page2 = f'''
{ch_head_min("궁합 · COMPATIBILITY", f"{a['name']} × {b['name']} · 오래 가는 조건", chip="궁합 분석")}
<div class="stack section-gap">{page2_secs}</div>
<div class="split mt-3" style="flex:1;min-height:0;">
  <div class="card tint-green" style="display:flex;flex-direction:column;">
    <div class="between" style="margin-bottom:2mm;"><b class="h-sm" style="color:#284C38;">서로에게 좋은 점</b><span class="tag up">강점 · 3</span></div>
    <div class="stack-s" style="gap:2mm;">{strengths}</div>
  </div>
  <div class="card tint-red" style="display:flex;flex-direction:column;">
    <div class="between" style="margin-bottom:2mm;"><b class="h-sm" style="color:#7E2E24;">조심할 점</b><span class="tag warn">주의 · 3</span></div>
    <div class="stack-s" style="gap:2mm;">{cautions}</div>
  </div>
</div>
<div class="mt-2 note" style="padding:2.2mm 3mm;">
  <span class="nk">한 줄 판정</span>
  <span>{E(compt.get("verdict", ""))}</span>
</div>'''
    return [
        {"key": "compat-a", "label": "궁합 · COMPATIBILITY", "body": page1},
        {"key": "compat-b", "label": "궁합 · COMPATIBILITY", "body": page2},
    ]


# ---------------------------------------------------------------------------
# 책 조립
# ---------------------------------------------------------------------------
def build_book(bk: str, chart: Dict[str, Any], ch: Dict[str, Any], tier: str, pkg_name: str,
               book_note: str = "", compat: Optional[Dict[str, Any]] = None,
               compat_charts: Optional[Tuple[Dict[str, Any], Dict[str, Any]]] = None,
               with_snapshot: bool = True) -> List[Dict[str, Any]]:
    """한 사람분 페이지 목록에 key prefix `bk` 를 붙여 반환."""
    pages: List[Dict[str, Any]] = []

    def add(p: Dict[str, Any]) -> None:
        p["key"] = f"{bk}-{p['key']}"
        pages.append(p)

    add(page_cover(chart, ch, pkg_name, tier, book_note))
    # v3 — 표지 바로 다음 p.2: 질문 직답 + 핵심 요약(전 상품 공통). duo 는 합본 맨 앞(제1권)에만 1장.
    if with_snapshot:
        add(page_snapshot(chart, ch))

    if tier == "basic":
        # 기본 분석(9,900원) — 최소 5~6쪽. 질문·집중 분야가 있으면 전용 심층 풀이 1쪽을 더한다(보통 8쪽).
        add(page_wonguk(chart, ch))
        add(page_elements(chart, ch))
        add(page_basic_core(chart, ch))
        add(page_basic_year(chart, ch))
        consult = ch.get("consult") if isinstance(ch.get("consult"), dict) else None
        if consult and consult.get("sections"):
            add(page_basic_consult(chart, ch, consult))
        add(page_basic_action(chart, ch))
        add(page_colophon(chart, ch, "{{TOTAL}}쪽", "기본 분석"))
        for p in pages:
            if isinstance(p.get("body"), str) and "{{TOTAL}}" in p["body"]:
                p["body"] = p["body"].replace("{{TOTAL}}", str(len(pages)))
        return pages

    add(page_preface(chart, ch))
    # TOC는 앞 페이지 키들을 미리 알고 있어야 하므로, 나머지 페이지를 먼저 만든 뒤 첫 자리에 끼워 넣는다.
    tail: List[Dict[str, Any]] = []
    tail.append(page_wonguk(chart, ch))
    tail.append(page_elements(chart, ch))
    tail.append(page_self_a(chart, ch))
    tail.append(page_self_b(chart, ch))
    tail.append(page_golden_a(chart, ch))
    tail.append(page_golden_b(chart, ch))
    for idx in (2, 3, 4, 5, 6, 7):
        tail.append(page_chapter_generic(chart, ch, idx))
    tail.append(page_year_a(chart, ch))
    kms = key_months(ch)
    tail.append(page_year_keymonths(chart, ch, 0, kms[:2]))
    tail.append(page_year_keymonths(chart, ch, 1, kms[2:]))
    tail.append(page_year_quarters(chart, ch))
    tail.append(page_roadmap_a(chart, ch))
    tail.append(page_roadmap_cards(chart, ch, 0))
    tail.append(page_roadmap_cards(chart, ch, 1))
    tail.append(page_colophon(chart, ch, "23쪽", "정식 에디션"))
    for p in tail:
        p["key"] = f"{bk}-{p['key']}"

    # TOC parts (제목은 chapters JSON 에서)
    parts: List[Dict[str, str]] = []
    if with_snapshot:
        parts.append({"no": "먼저", "title": "질문 직답 · 한눈에 보는 핵심 요약", "desc": "질문에 대한 결론 · BEST/조심 달 · 끊고 잡을 것", "key": f"{bk}-snapshot"})
    parts.append(
        {"no": "도입", "title": "사주원국표 · 오행 분포와 음양", "desc": "여덟 글자 · 십성 · 십이운성 · 신살 · 합계 100.0% 검증", "key": f"{bk}-wonguk"},
    )
    for c in ch["chapters"]:
        key = f"{bk}-ch-{c['no']}" if 3 <= c["no"] <= 8 else (
            f"{bk}-self-a" if c["no"] == 1 else f"{bk}-golden-a" if c["no"] == 2
            else f"{bk}-year-a" if c["no"] == 9 else f"{bk}-roadmap-a")
        parts.append({"no": f"{c['no']:02d}", "title": c["title"], "desc": AI.clip(c.get("lead", ""), 40), "key": key})
    parts.append({"no": "마무리", "title": "판권 · 개인별 맞춤본 안내", "desc": "원국 기준 · 판형 안내", "key": f"{bk}-colophon"})

    toc = page_toc(chart, ch, parts)
    toc["key"] = f"{bk}-toc"
    pages.append(toc)
    pages.extend(tail)
    return pages


def build_document(order: Dict[str, Any], chart: Dict[str, Any], chapters: Dict[str, Any],
                   duo: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    tier = order.get("pkg", "premium")
    pkg_name = order.get("pkgName") or {"basic": "기본 분석", "premium": "고급 종합", "duo": "2인 고급 + 궁합 무료"}.get(tier, "고급 종합")
    pages: List[Dict[str, Any]] = []
    if tier == "duo" and duo:
        pages.extend(build_book("b1", chart, chapters, "duo", pkg_name, "제1권", compat=chapters.get("compatibility")))
        compt = chapters.get("compatibility") or {}
        pages.extend(compat_pages(chart, duo["chart"], compt))
        pages.extend(build_book("b2", duo["chart"], duo["chapters"], "duo", pkg_name, "제2권", with_snapshot=False))
    elif tier == "basic":
        pages.extend(build_book("b1", chart, chapters, "basic", pkg_name))
    else:
        pages.extend(build_book("b1", chart, chapters, "premium", pkg_name))

    # TOC 페이지 번호 치환
    pos = {p["key"]: i + 1 for i, p in enumerate(pages)}
    for p in pages:
        if "{{PG:" in p["body"]:
            def repl(m: re.Match) -> str:
                k = m.group(1)
                return str(pos.get(k, ""))
            p["body"] = re.sub(r"\{\{PG:([^}]+)\}\}", repl, p["body"])
    # 본문에 남은 {{...}} 없음 확인
    return pages


def _css_uri_path(p: Path) -> str:
    return p.resolve().as_uri()


def section_html(idx: int, total: int, p: Dict[str, Any], footer_name: str) -> str:
    no = f"{idx:02d}"
    return (
        f'<section class="page {p.get("cls", "")}" id="p{idx:02d}">\n'
        '  <div class="frame"></div>\n'
        '  <header class="rh"><span class="rh-l"><i class="seal-xs">斷</i><b>명리단도</b><span class="dot"></span>'
        f'<em>{E(p.get("label", ""))}</em></span>'
        f'<span class="rh-r">{no}<small>/ {total}</small></span></header>\n'
        f'  <div class="pg">\n{p["body"]}\n  </div>\n'
        f'  <footer class="rf"><span>명리단도 斷道 · {E(footer_name)}</span>'
        '<span>© 2027 명리단도 · PRIVATE EDITION</span></footer>\n'
        '</section>'
    )


def assemble_html(pages: List[Dict[str, Any]], footer_name: str) -> str:
    total = len(pages)
    out = [f'''<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>명리단도 斷道 · {E(footer_name)}</title>
<link rel="stylesheet" href="report.css">
</head>
<body>
''']
    for i, p in enumerate(pages, 1):
        if p.get("raw"):
            out.append(p["body"])
        else:
            out.append(section_html(i, total, p, footer_name))
    out.append("\n</body>\n</html>\n")
    return "\n".join(out)


def write_css(build_dir: Path) -> Path:
    css = SAMPLE_CSS.read_text(encoding="utf-8")
    # 대용량 CJK 폰트(35MB/21MB) 중복 선언 제거 (같은 Regular 파일을 400/700으로 두 번 로드하던 메모리 낭비 방지)
    css = re.sub(
        r"@font-face\s*\{\s*font-family:\s*'Noto Serif KR';\s*src:\s*url\('fonts/NotoSerifCJKkr-Regular\.ttf'\)[^}]*font-weight:\s*700;[^}]*\}\s*",
        "",
        css,
    )
    css = re.sub(
        r"@font-face\s*\{\s*font-family:\s*'Noto Sans KR';\s*src:\s*url\('fonts/NotoSansCJKkr-Regular\.ttf'\)[^}]*font-weight:\s*700;[^}]*\}\s*",
        "",
        css,
    )
    # 폰트 경로를 절대 file:// URI 로 치환 (build 디렉터리가 어디든 동일하게 동작)
    css = css.replace("url('fonts/", f"url('{_css_uri_path(FONTS_DIR)}/")
    css += DOC_CSS_EXTRA
    out = build_dir / "report.css"
    out.write_text(css, encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# 렌더링 (Playwright → PDF → PyMuPDF 검증/PNG)
# ---------------------------------------------------------------------------
# 512MB 인스턴스 보호: Playwright/Chromium + CJK 폰트 + PyMuPDF 는 부모(파이프라인) 프로세스에서
# 돌리지 않고, subprocess.run 으로 이 파일을 `--pdf-worker` 모드로 한 번만 띄워 처리한다.
# 워커가 렌더를 마치고 종료하면 OS 가 Chromium·폰트·파이썬 작업 메모리를 즉시 100% 회수하므로
# 요청이 끝난 뒤 부모 프로세스에 잔여 메모리가 쌓이지 않는다.
LOW_MEM_ARGS = [
    "--force-color-profile=srgb",
    "--font-render-hinting=none",
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-software-rasterizer",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-default-apps",
    "--mute-audio",
    "--no-first-run",
    "--renderer-process-limit=1",
    "--js-flags=--max-old-space-size=128",
]

# 동시 렌더 방지(Chromium 워커는 한 번에 1개만) — server.py 전역 LOCK 과 별도의 안전장치
_RENDER_LOCK = threading.Lock()
PDF_WORKER_TIMEOUT_DEFAULT = 300.0


def _pdf_worker_timeout() -> float:
    try:
        v = float(os.environ.get("PDF_RENDER_TIMEOUT", "") or 0)
        if v > 0:
            return v
    except ValueError:
        pass
    return PDF_WORKER_TIMEOUT_DEFAULT


def _cleanup_worker_tmp(out_pdf: Path) -> None:
    for f in out_pdf.parent.glob(out_pdf.name + ".worker-*.tmp"):
        try:
            f.unlink()
        except OSError:
            pass


def _cleanup_worker_files(out_pdf: Path, job_path: Optional[Path] = None,
                          result_path: Optional[Path] = None) -> None:
    _cleanup_worker_tmp(out_pdf)
    for f in (job_path, result_path):
        if f is None:
            continue
        try:
            f.unlink()
        except OSError:
            pass


def _run_pdf_worker(job_path: str) -> int:
    """단발 워커: build_dir/document.html → (측정·자동축소) → out_pdf → PyMuPDF 검증/PNG.

    결과는 job["result_path"] JSON 으로 남긴다. 이 프로세스가 끝나면 메모리 전체가 OS 로 회수된다.
    """
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    build_dir = Path(job["build_dir"])
    out_pdf = Path(job["out_pdf"])
    png_dir = Path(job["png_dir"]) if job.get("png_dir") else None
    png_pages: List[int] = [int(x) for x in (job.get("png_pages") or [])]
    png_dpi = int(job.get("png_dpi") or 144)
    result_path = Path(job["result_path"])
    total_pages = int(job.get("total_pages") or 0)
    tmp_pdf = out_pdf.with_name(out_pdf.name + f".worker-{os.getpid()}.tmp")

    try:
        from playwright.sync_api import sync_playwright

        adjusted: Dict[str, Any] = {}
        report: List[Dict[str, Any]] = []
        report_final: List[Dict[str, Any]] = []
        fonts: List[str] = []
        measure_rounds = 0
        gc.collect()
        with sync_playwright() as p:
            browser = p.chromium.launch(args=LOW_MEM_ARGS)
            try:
                page = browser.new_page(viewport={"width": 640, "height": 900})
                page.goto((build_dir / "document.html").as_uri(), wait_until="load")
                page.evaluate("document.fonts.ready")
                page.wait_for_timeout(700)
                fonts = page.evaluate("() => [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family + ' ' + f.weight)")
                for rnd in range(4):
                    measure_rounds = rnd + 1
                    report = page.evaluate(MEASURE_JS)
                    bad = []
                    for i, r in enumerate(report):
                        if r["bodyScrollOver"] > 1 or r["offenders"] or r["clipped"] > 0:
                            bad.append(i)
                    if not bad:
                        break
                    applied = page.evaluate(
                        """(idxs) => { const res = []; document.querySelectorAll('.page').forEach((pg, i) => {
                            if (!idxs.includes(i)) return;
                            const el = pg.querySelector('.pg'); if (!el) return;
                            const cur = parseFloat(el.dataset.zoom || '1');
                            const nz = Math.max(0.70, +(cur - 0.06).toFixed(2));
                            el.dataset.zoom = nz; el.style.zoom = nz; res.push([i + 1, nz]);
                        }); return res; }""", bad)
                    for pno, z in applied:
                        adjusted[f"p{pno:02d}"] = z
                    page.wait_for_timeout(200)

                # 최종 측정(잔여 이슈 확인용)
                report_final = page.evaluate(MEASURE_JS)
                page.pdf(path=str(tmp_pdf), width="148mm", height="210mm",
                         margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
                         print_background=True, prefer_css_page_size=True)
            finally:
                browser.close()
        gc.collect()

        if not tmp_pdf.exists() or tmp_pdf.stat().st_size <= 0:
            raise RuntimeError("Chromium 이 PDF 파일을 만들지 못했습니다.")
        os.replace(tmp_pdf, out_pdf)

        # PDF 검증 + PNG (PyMuPDF) — 워커 안에서 처리해 부모 프로세스는 PDF 메모리도 잡지 않는다
        import fitz  # PyMuPDF
        doc = fitz.open(str(out_pdf))
        dims = sorted({(round(pg.rect.width, 1), round(pg.rect.height, 1)) for pg in doc})
        text_chars = sum(len(pg.get_text()) for pg in doc)
        png_paths: List[str] = []
        if png_dir:
            png_dir.mkdir(parents=True, exist_ok=True)
            targets = png_pages if png_pages else ([1, 5] if total_pages >= 5 else [1])
            for pno in targets:
                if 1 <= pno <= doc.page_count:
                    pix = doc[pno - 1].get_pixmap(dpi=png_dpi)
                    fp = png_dir / f"page_{pno:02d}.png"
                    pix.save(str(fp))
                    png_paths.append(str(fp))
        doc.close()

        issues = [r for r in report_final if r["bodyScrollOver"] > 1 or r["offenders"] or r["clipped"] > 0]
        payload = {
            "ok": True,
            "pdf": str(out_pdf),
            "size_kb": round(out_pdf.stat().st_size / 1024, 1),
            "page_dims_pt": [list(d) for d in dims],
            "text_chars": text_chars,
            "fonts_loaded": sorted(set(fonts)),
            "adjusted": adjusted,
            "measure_rounds": measure_rounds,
            "remaining_issues": [{"page": r["page"], "over": r["bodyScrollOver"], "offenders": r["offenders"], "clipped": r["clipped"]} for r in issues],
            "pngs": png_paths,
        }
        result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return 0
    except Exception as e:  # noqa: BLE001
        try:
            tmp_pdf.unlink()
        except OSError:
            pass
        try:
            result_path.write_text(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}",
                                               "trace": traceback.format_exc()}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        sys.stderr.write(traceback.format_exc())
        return 1


def render_document(order: Dict[str, Any], chart: Dict[str, Any], chapters: Dict[str, Any],
                    duo: Optional[Dict[str, Any]] = None, *, out_pdf: str | Path,
                    build_dir: Optional[str | Path] = None, png_dir: Optional[str | Path] = None,
                    png_pages: Optional[List[int]] = None, png_dpi: int = 144,
                    keep_html: bool = True) -> Dict[str, Any]:
    """동적 분석서를 A5 PDF로 렌더. 반환: {ok, pdf, pages, size_kb, measure, adjusted, pngs}

    HTML/CSS 조립까지는 이 프로세스에서 하고, Playwright/Chromium 렌더·PyMuPDF 검증은
    `--pdf-worker` 단발 서브프로세스(subprocess.run)에서 끝낸 뒤 결과 JSON만 받아온다.
    """
    out_pdf = Path(out_pdf)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    order_id = str(order.get("id") or "order").replace("/", "_")
    build_dir = Path(build_dir) if build_dir else (ENGINE_DIR / "build" / f"{order_id}_{chart['name']}")
    build_dir.mkdir(parents=True, exist_ok=True)

    pages = build_document(order, chart, chapters, duo=duo)
    footer_name = f"{chart['name']} 님 분석서" if not duo else f"{chart['name']} · {duo['chart']['name']} 님 합본"
    html_str = assemble_html(pages, footer_name)
    (build_dir / "document.html").write_text(html_str, encoding="utf-8")
    write_css(build_dir)

    job_path = build_dir / f"_pdf_worker_job_{os.getpid()}.json"
    result_path = build_dir / f"_pdf_worker_result_{os.getpid()}.json"
    job = {
        "build_dir": str(build_dir),
        "out_pdf": str(out_pdf),
        "png_dir": str(png_dir) if png_dir else None,
        "png_pages": list(png_pages) if png_pages else None,
        "png_dpi": png_dpi,
        "total_pages": len(pages),
        "result_path": str(result_path),
    }
    try:
        result_path.unlink()
    except OSError:
        pass
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    timeout_s = _pdf_worker_timeout()
    gc.collect()
    proc = None
    try:
        with _RENDER_LOCK:
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--pdf-worker", str(job_path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                timeout=timeout_s, cwd=str(ENGINE_DIR),
            )
    except subprocess.TimeoutExpired as e:
        _cleanup_worker_files(out_pdf, job_path, result_path)
        stderr_tail = (e.stderr or "")[-1200:] if isinstance(e.stderr, str) else ""
        raise RuntimeError(f"PDF 렌더 워커 타임아웃({timeout_s:g}s){': ' + stderr_tail if stderr_tail else ''}") from e
    finally:
        gc.collect()

    worker_res: Optional[Dict[str, Any]] = None
    try:
        if result_path.exists():
            worker_res = json.loads(result_path.read_text(encoding="utf-8"))
    except Exception:
        worker_res = None

    if proc.returncode != 0 or not worker_res or not worker_res.get("ok"):
        err = (worker_res or {}).get("error") or (proc.stderr or "")[-1200:] or f"exit {proc.returncode}"
        trace = (worker_res or {}).get("trace") or proc.stderr or ""
        try:
            (build_dir / "pdf_worker_error.log").write_text(trace, encoding="utf-8")
        except OSError:
            pass
        _cleanup_worker_files(out_pdf, job_path, result_path)
        raise RuntimeError(f"PDF 렌더 워커 실패(exit={proc.returncode}): {err}")

    for tmp in (job_path, result_path):
        try:
            tmp.unlink()
        except OSError:
            pass

    issues = worker_res["remaining_issues"]
    res = {
        "ok": len(issues) == 0,
        "pdf": worker_res["pdf"],
        "pages": len(pages),
        "size_kb": worker_res["size_kb"],
        "page_dims_pt": [tuple(d) for d in worker_res["page_dims_pt"]],
        "text_chars": worker_res["text_chars"],
        "fonts_loaded": worker_res["fonts_loaded"],
        "adjusted": worker_res["adjusted"],
        "measure_rounds": worker_res["measure_rounds"],
        "remaining_issues": issues,
        "html": str(build_dir / "document.html"),
        "pngs": worker_res["pngs"],
        "footer_name": footer_name,
        "elements_check": chart["elements"]["check_line"],
        "elements_verified": chart["elements"]["verified"],
    }
    (build_dir / "render_report.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    if not keep_html:
        for fn in ("document.html", "report.css"):
            try:
                (build_dir / fn).unlink()
            except OSError:
                pass
    gc.collect()
    return res

# ---------------------------------------------------------------------------
# CLI (단독 실행: order + dry-run 으로 PDF까지)
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="명리단도 동적 A5 PDF 렌더러")
    ap.add_argument("--order", default=None, help="order JSON 경로")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None, help="출력 PDF 경로")
    ap.add_argument("--png-out", default=None)
    ap.add_argument("--png-pages", default="1,5")
    ap.add_argument("--build-dir", default=None)
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--target-year", type=int, default=None)
    ap.add_argument("--pdf-worker", default=None, help="내부용: 단발 PDF 렌더 워커(job JSON 경로)")
    args = ap.parse_args(argv)

    if args.pdf_worker:
        return _run_pdf_worker(args.pdf_worker)
    if not args.order or not args.out:
        ap.error("--order 와 --out 이 필요합니다.")

    order = json.loads(Path(args.order).read_text(encoding="utf-8"))
    cust = order.get("customer") or order
    chart = M.compute(cust, as_of=args.as_of, target_year=args.target_year or order.get("targetYear"))
    duo_chart = None
    if order.get("partner"):
        duo_chart = M.compute(order["partner"], as_of=args.as_of, target_year=args.target_year or order.get("targetYear"))
    chapters = AI.generate_chapters(order, chart, duo_chart, dry_run=args.dry_run)
    duo_obj = None
    if duo_chart:
        porder = dict(order, customer=order["partner"], partner=None)
        pch = AI.generate_chapters(porder, duo_chart, None, dry_run=args.dry_run)
        duo_obj = {"chart": duo_chart, "chapters": pch}
    png_pages = [int(x) for x in args.png_pages.split(",") if x.strip()]
    res = render_document(order, chart, chapters, duo_obj, out_pdf=args.out, build_dir=args.build_dir,
                          png_dir=args.png_out, png_pages=png_pages)
    print(json.dumps({k: res[k] for k in ("ok", "pdf", "pages", "size_kb", "page_dims_pt", "text_chars", "adjusted", "remaining_issues", "pngs")}, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
