#!/usr/bin/env python3
"""
명리단도 斷道 — 메일 발송기 (Resend + dry-run .eml)
==================================================

  · 실발송: RESEND_API_KEY + MAIL_FROM 이 있으면 Resend API(`POST https://api.resend.com/emails`)로
            PDF 첨부 메일을 보낸다. 429/5xx 는 지수 백오프로 최대 3회 재시도.
  · dry-run: `dry_run=True` 또는 키가 없으면 실제 발송 없이
            로컬에 `.eml`(MIME, PDF 첨부 포함) + `email_preview.html` + `email_meta.json` 을 쓴다.

환경 변수:
  RESEND_API_KEY     Resend API 키 (선택 · 설정 시 Resend 우선)
  GAS_MAIL_URL       Google Apps Script 웹앱 URL (HTTPS 443 · Render 무료 플랜 호환)
  GAS_MAIL_TOKEN     (선택) Apps Script 공유 시크릿 토큰
  SMTP_USER          Gmail/SMTP 발신 계정 (예: wonyong1376@gmail.com)
  GMAIL_APP_PASSWORD Gmail 앱 비밀번호 (16자리, 공백 자동 제거 · SMTP_APP_PASSWORD 별칭 지원)
  SMTP_HOST          (선택) 기본 smtp.gmail.com
  SMTP_PORT          (선택) 기본 465 (SSL)
  MAIL_FROM          발신 주소 (예: "명리단도 斷道 <wonyong1376@gmail.com>")
  REPLY_TO           (선택) 회신 주소 (기본 help@myeonglidando.com)
  OWNER_EMAIL        (선택) 관리자 참조(Bcc)로 새 발송 사본 수신
  SITE_URL           (선택) 메일 하단 사이트 링크 (기본 https://myeonglidando.com)

CLI:
  python3 engine/mailer.py --order orders/kim_seoyeon_premium.json --pdf <pdf경로> --dry-run --out-dir <dir>
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import smtplib
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any, Dict, List, Optional

ENGINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE_DIR))
import manseryeok as M  # noqa: E402

KST = timezone(timedelta(hours=9))
ELEM_HANJA = {"목": "木", "화": "火", "토": "土", "금": "金", "수": "水"}
PKG_LABEL = {"basic": "기본 분석", "premium": "고급 종합", "duo": "2인 고급 + 궁합 무료"}

DEFAULT_FROM = "斷道 · 명리단도 <wonyong1376@gmail.com>"
SITE_URL_DEFAULT = "https://myeonglidando.com"
CONTACT_EMAIL = "help@myeonglidando.com"


def _esc(x: Any) -> str:
    import html
    return html.escape(str(x if x is not None else ""), quote=True)


def _fmt_dot(iso: str) -> str:
    try:
        y, m, d = iso.split("-")
        return f"{y}. {m}. {d}"
    except Exception:
        return iso


def build_subject(order: Dict[str, Any], chart: Dict[str, Any]) -> str:
    name = chart.get("name") or order.get("customer", {}).get("name", "고객")
    return f"[명리단도] {name} 님의 사주 해석집이 도착했습니다 ({order.get('id', '')})".strip()


def build_email_html(order: Dict[str, Any], chart: Dict[str, Any], chapters: Dict[str, Any],
                     pdf_files: List[str], *, download_url: Optional[str] = None,
                     site_url: Optional[str] = None) -> str:
    name = _esc(chart["name"])
    p = chart["pillars"]
    e = chart["elements"]
    y = chart["yongsin"]
    pkg = _esc(order.get("pkgName") or PKG_LABEL.get(order.get("pkg", "premium"), "고급 종합"))
    duo_txt = ""
    partner = order.get("partner")
    if order.get("pkg") == "duo" and partner:
        duo_txt = f"{_esc(partner.get('name', ''))} 님과의 궁합 분석이 함께 들어 있습니다."
    chips = chapters.get("year_chips") or []
    chip_cells = ""
    for c in chips[:4]:
        chip_cells += (
            '<td style="width:25%;padding:6px 4px;vertical-align:top;">'
            f'<div style="font-family:Arial,sans-serif;font-size:10px;font-weight:700;color:#8A6D3B;letter-spacing:.04em;">{_esc(c.get("label"))}</div>'
            f'<div style="font-family:Georgia,\'Nanum Myeongjo\',serif;font-size:12px;color:#F1E7D4;line-height:1.45;margin-top:3px;">{_esc(c.get("text"))}</div></td>'
        )
    verdicts = ""
    is_basic = order.get("pkg") == "basic"
    _chs = chapters.get("chapters") or []
    if is_basic:
        # 기본 분석은 self(1) · year(9) · luck(8) 세 장의 한 줄만 싣는다.
        _by_no = {c.get("no"): c for c in _chs}
        _pick = [_by_no.get(n) for n in (1, 9, 8)]
    else:
        _pick = _chs[:3]
    for c in [x for x in _pick if x]:
        verdicts += (
            '<tr><td style="padding:9px 0;border-bottom:1px solid #E7DDCB;vertical-align:top;width:74px;">'
            f'<span style="font-family:Arial,sans-serif;font-size:10px;font-weight:700;letter-spacing:.08em;color:#9A7A3E;">PART {int(c.get("no", 0)):02d}</span></td>'
            f'<td style="padding:9px 0;border-bottom:1px solid #E7DDCB;font-family:Georgia,\'Nanum Myeongjo\',serif;font-size:13px;line-height:1.7;color:#2A2622;">{_esc(c.get("verdict", ""))}</td></tr>'
        )
    if is_basic:
        consult = chapters.get("consult") or {}
        if consult.get("verdict"):
            verdicts += (
                '<tr><td style="padding:9px 0;border-bottom:1px solid #E7DDCB;vertical-align:top;width:74px;">'
                '<span style="font-family:Arial,sans-serif;font-size:10px;font-weight:700;letter-spacing:.08em;color:#9A7A3E;">질문</span></td>'
                f'<td style="padding:9px 0;border-bottom:1px solid #E7DDCB;font-family:Georgia,\'Nanum Myeongjo\',serif;font-size:13px;line-height:1.7;color:#2A2622;">{_esc(consult.get("verdict", ""))}</td></tr>'
            )
    if is_basic:
        contents_txt = (f"첨부된 <b>A5 PDF</b>에 사주원국표, 오행 100.0% 분포, 타고난 기질과 용신, {chart['target_year']}년 세운과 핵심 흐름, "
                        "고민 질문 심층 풀이, 실천 조언을 담았습니다.")
    else:
        contents_txt = (f"첨부된 <b>A5 PDF</b>에 사주원국표, 오행 100.0% 분포, 열 개의 장(10 PART), {chart['target_year']}년 월별 흐름, 향후 10년 로드맵을 담았습니다. {duo_txt}")
    link_block = ""
    if download_url:
        link_block = (
            f'<p style="margin:18px 0 0;font-family:Arial,sans-serif;font-size:12px;color:#6B6357;">'
            f'메일 첨부가 열리지 않으면 아래 링크에서 내려받으세요.<br>'
            f'<a href="{_esc(download_url)}" style="color:#9E3A2F;font-weight:700;text-decoration:underline;">{_esc(download_url)}</a></p>'
        )
    att_note = " · ".join(Path(f).name for f in pdf_files)
    site = site_url or os.environ.get("SITE_URL") or SITE_URL_DEFAULT

    return f'''<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{build_subject(order, chart)}</title></head>
<body style="margin:0;padding:0;background-color:#F3EEE4;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#F3EEE4;padding:24px 12px;">
<tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;width:100%;background-color:#FAF7F2;border:1px solid #E3D9C8;border-radius:4px;">
  <tr><td style="padding:26px 30px 18px;border-bottom:2px solid #B69354;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
      <td><span style="display:inline-block;background-color:#9E3A2F;color:#FBF1E2;font-family:Georgia,serif;font-weight:700;font-size:14px;padding:4px 8px;border-radius:3px;">斷</span>
          <span style="font-family:Georgia,'Nanum Myeongjo',serif;font-size:19px;font-weight:700;letter-spacing:.28em;color:#1C1A17;margin-left:10px;">명리단도</span></td>
      <td align="right" style="font-family:Arial,sans-serif;font-size:10px;letter-spacing:.14em;color:#8C8272;">SAJU PRIVATE ANALYSIS</td>
    </tr></table>
    <p style="margin:12px 0 0;font-family:Georgia,'Nanum Myeongjo',serif;font-size:12px;color:#6B6357;">안 될 자리는 끊고, 갈 길만 남깁니다.</p>
  </td></tr>
  <tr><td style="padding:26px 30px 6px;">
    <p style="margin:0 0 14px;font-family:Georgia,'Nanum Myeongjo',serif;font-size:16px;color:#1C1A17;"><b>{name} 님</b>, 의뢰하신 사주 분석서가 완성되었습니다.</p>
    <p style="margin:0 0 10px;font-family:'Malgun Gothic','Apple SD Gothic Neo',sans-serif;font-size:13px;line-height:1.8;color:#46413A;">
      {contents_txt}
    </p>
    <p style="margin:0 0 18px;font-family:'Malgun Gothic','Apple SD Gothic Neo',sans-serif;font-size:12px;line-height:1.7;color:#7B7264;">상품: {pkg} · 주문번호 {_esc(order.get('id', ''))} · 첨부 {_esc(att_note)}</p>
  </td></tr>
  <tr><td style="padding:0 30px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#FFFDF8;border:1px solid #E3D9C8;border-radius:6px;">
      <tr><td style="padding:16px 18px 6px;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
          <td style="font-family:Arial,sans-serif;font-size:10px;font-weight:700;letter-spacing:.1em;color:#9A7A3E;">사주원국</td>
          <td align="right" style="font-family:Arial,sans-serif;font-size:10px;font-weight:700;letter-spacing:.1em;color:#9A7A3E;">오행 분포</td>
        </tr><tr>
          <td valign="top" style="padding-top:6px;">
            <div style="font-family:Georgia,'Nanum Myeongjo',serif;font-size:20px;font-weight:700;color:#1C1A17;letter-spacing:.06em;">{p['year']['ganji']} · {p['month']['ganji']} · {p['day']['ganji']} · {p['hour']['ganji']}</div>
            <div style="font-family:'Malgun Gothic',sans-serif;font-size:11px;color:#7B7264;margin-top:4px;">{_esc(chart['day_master']['day_pillar'])} 일주 · {_esc(chart['gender_label'])} · 양력 {_fmt_dot(chart['solar_date'])} · {_esc(chart['hour_hanja'])}</div>
            <div style="font-family:'Malgun Gothic',sans-serif;font-size:11px;color:#46413A;margin-top:6px;">용신 <b>{ELEM_HANJA[y['yong']]}</b> · 희신 <b>{ELEM_HANJA[y['hui']]}</b> · 기신 <b>{ELEM_HANJA[y['gi']]}</b></div>
          </td>
          <td align="right" valign="top" style="padding-top:6px;font-family:'Malgun Gothic',sans-serif;font-size:12px;color:#46413A;line-height:1.75;">
            {"<br>".join(f"{ELEM_HANJA[k]} {e['percent'][k]:.1f}% ({e['counts'][k]})" for k in e['order'])}<br>
            <span style="color:#9A7A3E;font-weight:700;">합계 {e['sum']:.1f}%</span>
          </td>
        </tr></table>
      </td></tr>
    </table>
  </td></tr>
  <tr><td style="padding:18px 30px 0;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#1F1B16;border-radius:6px;">
      <tr><td style="padding:12px 10px 12px;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>{chip_cells}</tr></table>
      </td></tr>
    </table>
  </td></tr>
  <tr><td style="padding:18px 30px 0;">
    <p style="margin:0 0 4px;font-family:Arial,sans-serif;font-size:10px;font-weight:700;letter-spacing:.1em;color:#9A7A3E;">이 분석서의 한 줄들</p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{verdicts}</table>
  </td></tr>
  <tr><td style="padding:6px 30px 0;">
    {link_block}
    <p style="margin:22px 0 0;font-family:'Malgun Gothic',sans-serif;font-size:11px;line-height:1.7;color:#8C8272;">
      이 메일은 주문하신 주소로 발송되었습니다.
    </p>
  </td></tr>
  <tr><td style="padding:20px 30px 26px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-top:1px solid #E3D9C8;"><tr>
      <td style="padding-top:12px;font-family:Arial,sans-serif;font-size:10px;color:#8C8272;line-height:1.7;">
        斷道 · 명리단도 · 사주 프라이빗 분석<br>
        명리단도가 드리는 해석은 전통 사주명리학에 근거한 참고 자료입니다. 의학·법률·투자 같은 전문 판단을 대신하지 않습니다.<br>
        문의 {CONTACT_EMAIL} · <a href="{_esc(site)}" style="color:#9A7A3E;text-decoration:none;">{_esc(site)}</a>
      </td>
      <td align="right" valign="top" style="padding-top:12px;font-family:Arial,sans-serif;font-size:10px;color:#8C8272;white-space:nowrap;">© 2027 명리단도</td>
    </tr></table>
  </td></tr>
</table>
</td></tr></table>
</body></html>'''


def build_email_text(order: Dict[str, Any], chart: Dict[str, Any], chapters: Dict[str, Any], pdf_files: List[str]) -> str:
    p = chart["pillars"]
    e = chart["elements"]
    y = chart["yongsin"]
    lines = [
        f"{chart['name']} 님, 의뢰하신 사주 분석서가 완성되었습니다.",
        "",
        f"원국: {p['year']['ganji']} · {p['month']['ganji']} · {p['day']['ganji']} · {p['hour']['ganji']} ({chart['day_master']['day_pillar']} 일주 · {chart['gender_label']})",
        f"오행: " + " / ".join(f"{ELEM_HANJA[k]} {e['percent'][k]:.1f}%({e['counts'][k]})" for k in e["order"]) + f" = 합계 {e['sum']:.1f}%",
        f"용신 {ELEM_HANJA[y['yong']]} · 희신 {ELEM_HANJA[y['hui']]} · 기신 {ELEM_HANJA[y['gi']]}",
        "",
        "첨부 파일:",
    ]
    lines += [f"- {Path(f).name}" for f in pdf_files]
    lines += [
        "",
        f"상품: {order.get('pkgName', '')} · 주문번호 {order.get('id', '')}",
        "이 분석서는 명리적 관점의 참고 자료이며 의학·법률·투자 판단을 대신하지 않습니다.",
        "",
        "명리단도 斷道 · 안 될 자리는 끊고, 갈 길만 남깁니다.",
        f"문의 {CONTACT_EMAIL} · © 2027 명리단도",
    ]
    return "\n".join(lines)


def _parse_from(from_addr: str):
    """'명리단도 斷道 <wonyong1376@gmail.com>' → (display, addr)."""
    s = from_addr.strip()
    if "<" in s and ">" in s:
        disp, addr = s.rsplit("<", 1)
        return disp.strip().strip('"'), addr.rstrip(">").strip()
    return "", s


def write_eml(out_dir: Path, order: Dict[str, Any], chart: Dict[str, Any], html: str, text: str,
              subject: str, pdf_paths: List[Path], from_addr: str, reply_to: Optional[str]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    msg = EmailMessage()
    disp, addr = _parse_from(from_addr)
    msg["From"] = formataddr((disp, addr)) if disp else addr
    msg["To"] = f"{chart['name']} <{order['customer']['email']}>"
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="myeonglidando.local")
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    for pdf in pdf_paths:
        ctype, _ = mimetypes.guess_type(str(pdf))
        maintype, subtype = (ctype or "application/pdf").split("/", 1)
        msg.add_attachment(pdf.read_bytes(), maintype=maintype, subtype=subtype, filename=pdf.name)
    out = out_dir / f"{order.get('id', 'order')}_{chart['name']}_email.eml"
    out.write_bytes(msg.as_bytes())
    (out_dir / "email_preview.html").write_text(html, encoding="utf-8")
    (out_dir / "email_body.txt").write_text(text, encoding="utf-8")
    return out


def send_via_resend(api_key: str, payload: Dict[str, Any], *, timeout: int = 60, max_retries: int = 3) -> Dict[str, Any]:
    url = "https://api.resend.com/emails"
    data = json.dumps(payload).encode("utf-8")
    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, data=data, method="POST", headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
            "Accept": "application/json",
            # urllib 기본 UA(Python-urllib)는 Resend 앞 Cloudflare가 1010 Access denied로 막는다.
            "User-Agent": "myeonglidando-engine/1.0 (urllib)"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            last_err = RuntimeError(f"HTTP {e.code}: {body}")
            if e.code in (400, 401, 403, 404, 422):
                break  # 재시도 무의미
            if attempt < max_retries:
                time.sleep(min(8, 2 ** attempt))
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
            if attempt < max_retries:
                time.sleep(min(8, 2 ** attempt))
    raise RuntimeError(f"Resend 발송 실패: {last_err}")


def send_via_gas(gas_url: str, payload: Dict[str, Any], *, timeout: int = 60, max_retries: int = 3) -> Dict[str, Any]:
    """Google Apps Script 웹앱(HTTPS 443)으로 PDF 첨부 메일 발송. 302 리다이렉트를 따라가며 JSON 응답을 읽는다."""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(gas_url, data=data, method="POST", headers={
            "Content-Type": "application/json; charset=utf-8"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                out = json.loads(raw)
                if not out.get("ok"):
                    raise RuntimeError(f"GAS error: {out.get('error') or raw[:200]}")
                return out
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            last_err = RuntimeError(f"HTTP {e.code}: {body}")
            if e.code in (400, 401, 403, 404):
                break
            if attempt < max_retries:
                time.sleep(min(8, 2 ** attempt))
        except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError) as e:
            last_err = e
            if attempt < max_retries and "GAS error" not in str(e):
                time.sleep(min(8, 2 ** attempt))
            else:
                break
    raise RuntimeError(f"GAS 발송 실패: {last_err}")


def send_via_smtp(smtp_user: str, app_password: str, to_addr: str, subject: str, html: str, text: str,
                  pdf_paths: List[Path], *, from_addr: str, reply_to: Optional[str] = None,
                  owner_email: Optional[str] = None, smtp_host: str = "smtp.gmail.com",
                  smtp_port: int = 465, timeout: int = 60, max_retries: int = 3) -> Dict[str, Any]:
    """Gmail 등 SMTP(SSL 465 / STARTTLS 587)로 PDF 첨부 메일 발송."""
    clean_pw = "".join(app_password.split())
    msg = EmailMessage()
    disp, addr = _parse_from(from_addr)
    # Gmail SMTP는 인증 계정과 다른 발신 주소를 거부/스팸 처리할 수 있어 smtp_user로 맞춘다.
    use_addr = smtp_user if "gmail.com" in smtp_host.lower() else (addr or smtp_user)
    msg["From"] = formataddr((disp or "명리단도 斷道", use_addr))
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg_id = make_msgid(domain="myeonglidando.com")
    msg["Message-ID"] = msg_id
    if reply_to:
        msg["Reply-To"] = reply_to
    if owner_email:
        bcc_list = [x.strip() for x in owner_email.split(",") if x.strip()]
        if bcc_list:
            msg["Bcc"] = ", ".join(bcc_list)
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    for pdf in pdf_paths:
        ctype, _ = mimetypes.guess_type(str(pdf))
        maintype, subtype = (ctype or "application/pdf").split("/", 1)
        msg.add_attachment(pdf.read_bytes(), maintype=maintype, subtype=subtype, filename=pdf.name)

    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            if smtp_port == 465:
                with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=timeout) as srv:
                    srv.login(smtp_user, clean_pw)
                    srv.send_message(msg)
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=timeout) as srv:
                    srv.starttls()
                    srv.login(smtp_user, clean_pw)
                    srv.send_message(msg)
            return {"id": msg_id.strip("<>"), "provider": "gmail_smtp"}
        except (smtplib.SMTPAuthenticationError,) as e:
            last_err = e
            break
        except (smtplib.SMTPException, OSError, TimeoutError) as e:
            last_err = e
            if attempt < max_retries:
                time.sleep(min(8, 2 ** attempt))
    raise RuntimeError(f"SMTP 발송 실패: {last_err}")


def send_report_email(order: Dict[str, Any], chart: Dict[str, Any], chapters: Dict[str, Any],
                      pdf_paths: List[str | Path], *, dry_run: bool = False, out_dir: Optional[str | Path] = None,
                      download_url: Optional[str] = None, api_key: Optional[str] = None,
                      mail_from: Optional[str] = None, reply_to: Optional[str] = None,
                      owner_email: Optional[str] = None, timeout: int = 60,
                      max_retries: int = 3) -> Dict[str, Any]:
    """PDF 첨부 메일 1통 발송(dry-run 이면 .eml 로컬 저장). Resend → GAS → Gmail SMTP 순."""
    pdf_paths = [Path(p) for p in pdf_paths]
    for p in pdf_paths:
        if not p.exists():
            raise FileNotFoundError(f"첨부할 PDF가 없습니다: {p}")
    key = api_key if api_key is not None else os.environ.get("RESEND_API_KEY", "")
    gas_url = os.environ.get("GAS_MAIL_URL", "").strip()
    gas_token = os.environ.get("GAS_MAIL_TOKEN", "").strip()
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pw = (os.environ.get("GMAIL_APP_PASSWORD") or os.environ.get("SMTP_APP_PASSWORD") or "").strip()
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
    smtp_port = int(os.environ.get("SMTP_PORT", "465"))
    has_provider = bool(key or gas_url or (smtp_user and smtp_pw))

    default_from = f"명리단도 斷道 <{smtp_user}>" if (not key and smtp_user) else DEFAULT_FROM
    from_addr = mail_from or os.environ.get("MAIL_FROM") or default_from
    reply = reply_to if reply_to is not None else (os.environ.get("REPLY_TO") or CONTACT_EMAIL)
    if owner_email is None:
        owner_email = os.environ.get("OWNER_EMAIL")
    to = order["customer"]["email"]
    subject = build_subject(order, chart)
    html = build_email_html(order, chart, chapters, [p.name for p in pdf_paths], download_url=download_url)
    text = build_email_text(order, chart, chapters, [p.name for p in pdf_paths])
    out_dir = Path(out_dir) if out_dir else (ENGINE_DIR / "outbox")
    result: Dict[str, Any] = {"to": to, "subject": subject, "attachments": [str(p) for p in pdf_paths],
                              "from": from_addr, "dry_run": bool(dry_run or not has_provider)}

    if dry_run or not has_provider:
        eml = write_eml(out_dir, order, chart, html, text, subject, pdf_paths, from_addr, reply)
        meta = {"dry_run": True, "eml": str(eml), "to": to, "subject": subject,
                "attachments": [p.name for p in pdf_paths], "from": from_addr,
                "note": "RESEND_API_KEY / GAS_MAIL_URL / GMAIL_APP_PASSWORD 미설정 또는 --dry-run → 실제 발송하지 않고 .eml 미리보기를 저장했습니다.",
                "created_at": datetime.now(KST).isoformat()}
        (out_dir / "email_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        result.update({"ok": True, "id": f"dry-run-{order.get('id', 'order')}", "eml": str(eml),
                       "html_preview": str(out_dir / "email_preview.html"), "text_preview": str(out_dir / "email_body.txt")})
        return result

    if key:
        payload: Dict[str, Any] = {
            "from": from_addr, "to": [to], "subject": subject, "html": html, "text": text,
            "attachments": [{"filename": p.name, "content": base64.b64encode(p.read_bytes()).decode("ascii")} for p in pdf_paths],
            "tags": [{"name": "order_id", "value": str(order.get("id", ""))[:256]}, {"name": "pkg", "value": str(order.get("pkg", ""))[:256]}],
        }
        if reply:
            payload["reply_to"] = reply
        if owner_email:
            payload["bcc"] = [x.strip() for x in owner_email.split(",") if x.strip()]
        resp = send_via_resend(key, payload, timeout=timeout, max_retries=max_retries)
        result.update({"ok": True, "id": resp.get("id"), "provider": "resend"})
        return result

    if gas_url:
        disp, _ = _parse_from(from_addr)
        gas_payload: Dict[str, Any] = {
            "token": gas_token,
            "to": to,
            "subject": subject,
            "html": html,
            "text": text,
            "name": disp or "명리단도 斷道",
            "attachments": [{"filename": p.name, "contentType": "application/pdf",
                             "base64": base64.b64encode(p.read_bytes()).decode("ascii")} for p in pdf_paths],
        }
        if reply:
            gas_payload["replyTo"] = reply
        if owner_email:
            gas_payload["bcc"] = owner_email
        resp = send_via_gas(gas_url, gas_payload, timeout=timeout, max_retries=max_retries)
        result.update({"ok": True, "id": resp.get("id") or f"gas-{order.get('id', 'order')}", "provider": "gmail_gas"})
        return result

    resp = send_via_smtp(
        smtp_user, smtp_pw, f"{chart['name']} <{to}>", subject, html, text, pdf_paths,
        from_addr=from_addr, reply_to=reply, owner_email=owner_email,
        smtp_host=smtp_host, smtp_port=smtp_port, timeout=timeout, max_retries=max_retries,
    )
    result.update({"ok": True, "id": resp.get("id"), "provider": resp.get("provider", "gmail_smtp")})
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="명리단도 메일 발송기 (Resend / dry-run .eml)")
    ap.add_argument("--order", required=True, help="order JSON 경로")
    ap.add_argument("--pdf", required=True, action="append", help="첨부 PDF 경로 (여러 번 지정 가능)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--download-url", default=None)
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--target-year", type=int, default=None)
    args = ap.parse_args(argv)

    order = json.loads(Path(args.order).read_text(encoding="utf-8"))
    chart = M.compute(order["customer"], as_of=args.as_of, target_year=args.target_year or order.get("targetYear"))
    import ai_generator as AI
    chapters = AI.generate_chapters(order, chart, dry_run=True)
    res = send_report_email(order, chart, chapters, args.pdf, dry_run=args.dry_run, out_dir=args.out_dir,
                            download_url=args.download_url)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
