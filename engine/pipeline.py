#!/usr/bin/env python3
"""
명리단도 斷道 — 주문 파이프라인 러너
====================================

한 줄 명령으로 주문 1건을 끝까지 처리한다:
  order JSON → ① 만세력(사주 계산) → ② AI 챕터(10 PART) → ③ A5 PDF → ④ 메일(Resend/dry-run .eml) → 상태 갱신

  · 각 단계는 재시도(--retries, 기본 3)와 소요 시간 기록, 상태 파일(processing/rendered/sent/failed) 갱신을 갖는다.
  · --dry-run 이면 GEMINI/RESEND 키가 있어도 실제 호출 없이 오프라인 템플릿 + .eml 미리보기로 끝낸다.
  · 상태 파일(JSON)은 D1 orders.status 를 대신하는 로컬 기록이다 (orders.js/approve.js 계약과 동일한 필드).

CLI 예:
  python3 engine/pipeline.py --order orders/kim_seoyeon_premium.json --dry-run \
      --out-dir /workspace/downloads/myeonglidando-engine-test \
      --out-pdf /workspace/downloads/myeonglidando-engine-test/김서연_테스트분석서.pdf \
      --as-of 2026-12-28T01:17:45+09:00 --target-year 2027
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ENGINE_DIR = Path(__file__).resolve().parent
BASE = ENGINE_DIR.parent
sys.path.insert(0, str(ENGINE_DIR))

import manseryeok as M       # noqa: E402
import ai_generator as AI    # noqa: E402
import render_pdf as RP      # noqa: E402
import mailer as MA          # noqa: E402

KST = timezone(timedelta(hours=9))


def _now() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


class StatusBook:
    """D1 orders 행을 대신하는 로컬 상태 파일. 단계마다 원자적으로 기록한다."""

    def __init__(self, path: Optional[Path], order_id: str):
        self.path = path
        self.data: Dict[str, Any] = {
            "id": order_id, "status": "pending", "error": None,
            "createdAt": _now(), "updatedAt": _now(), "steps": [],
        }
        self._flush()

    def set(self, status: Optional[str] = None, error: Optional[str] = None, **extra: Any) -> None:
        if status:
            self.data["status"] = status
        if error is not None:
            self.data["error"] = error
        self.data.update(extra)
        self.data["updatedAt"] = _now()
        self._flush()

    def step(self, name: str, ok: bool, ms: int, detail: Any = None, attempts: int = 1) -> None:
        self.data["steps"].append({"name": name, "ok": ok, "ms": ms, "attempts": attempts, "detail": detail, "at": _now()})
        self.data["updatedAt"] = _now()
        self._flush()

    def _flush(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)


def _with_retry(fn: Callable[[], Any], *, attempts: int = 3, delay: float = 1.5,
                on_retry: Optional[Callable[[int, Exception], None]] = None) -> Any:
    last: Optional[Exception] = None
    for i in range(1, max(1, attempts) + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            if i < attempts:
                if on_retry:
                    on_retry(i, e)
                time.sleep(delay * i)
    raise last  # type: ignore[misc]


def _safe_name(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-가-힣" else "_" for ch in s)


def run_pipeline(order: Dict[str, Any], *, dry_run: bool = False, out_dir: Optional[str | Path] = None,
                 out_pdf: Optional[str | Path] = None, as_of: Optional[str] = None,
                 target_year: Optional[int] = None, status_file: Optional[str | Path] = None,
                 send: bool = True, retries: int = 3, retry_delay: float = 1.5,
                 png_pages: Optional[List[int]] = None, png_dir: Optional[str | Path] = None,
                 gemini_model: Optional[str] = None) -> Dict[str, Any]:
    started = time.time()
    order_id = str(order.get("id") or f"MLD-LOCAL-{int(started) % 10000}")
    out_dir = Path(out_dir) if out_dir else (BASE / "outbox" / order_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    status = StatusBook(Path(status_file) if status_file else (out_dir / "order_status.json"), order_id)
    result: Dict[str, Any] = {"ok": False, "orderId": order_id, "dryRun": bool(dry_run), "startedAt": _now(),
                              "outDir": str(out_dir), "steps": []}

    def record(name: str, ok: bool, ms: int, detail: Any = None, attempts: int = 1) -> None:
        status.step(name, ok, ms, detail, attempts)
        result["steps"].append({"name": name, "ok": ok, "ms": ms, "attempts": attempts, "detail": detail})

    try:
        # ----- 0. 입력 검증 -----
        t0 = time.time()
        cust = order.get("customer")
        if not isinstance(cust, dict) or not cust.get("name") or not cust.get("birthDate"):
            raise ValueError("order.customer.name / birthDate 가 필요합니다.")
        if order.get("pkg") not in ("basic", "premium", "duo"):
            order["pkg"] = order.get("pkg") or "premium"
        if order.get("pkg") == "duo" and not isinstance(order.get("partner"), dict):
            raise ValueError("duo 상품은 partner 정보가 필요합니다.")
        record("validate", True, int((time.time() - t0) * 1000),
               {"pkg": order.get("pkg"), "name": cust.get("name"), "partner": (order.get("partner") or {}).get("name")})

        # ----- 1. 만세력 -----
        t0 = time.time()
        status.set("processing", processing_step="manseryeok")
        chart = M.compute(cust, as_of=as_of, target_year=target_year or order.get("targetYear"))
        duo_chart = None
        if order.get("pkg") == "duo":
            duo_chart = M.compute(order["partner"], as_of=as_of, target_year=target_year or order.get("targetYear"))
        chart_path = out_dir / f"{_safe_name(cust['name'])}_chart.json"
        chart_path.write_text(json.dumps(chart, ensure_ascii=False, indent=2), encoding="utf-8")
        duo_chart_path = None
        if duo_chart:
            duo_chart_path = out_dir / f"{_safe_name(duo_chart['name'])}_chart.json"
            duo_chart_path.write_text(json.dumps(duo_chart, ensure_ascii=False, indent=2), encoding="utf-8")
        assert chart["elements"]["verified"] is True and abs(chart["elements"]["sum"] - 100.0) < 1e-9, "오행 합계 100.0% 검증 실패"
        record("manseryeok", True, int((time.time() - t0) * 1000), {
            "pillars": {k: chart["pillars"][k]["ganji"] for k in ("year", "month", "day", "hour")},
            "elements": chart["elements"]["check_line"],
            "yongsin": {k: chart["yongsin"][k] for k in ("yong", "hui", "gi", "gu", "han")},
            "chart": str(chart_path), "partnerChart": str(duo_chart_path) if duo_chart_path else None})

        # ----- 2. AI 챕터 -----
        t0 = time.time()
        status.set(processing_step="ai_chapters")
        attempts_used = 1
        def _ai() -> Dict[str, Any]:
            nonlocal attempts_used
            attempts_used = 1
            for k in range(1, retries + 1):
                attempts_used = k
                try:
                    return AI.generate_chapters(order, chart, duo_chart, dry_run=dry_run, model=gemini_model,
                                                fallback_on_error=False)
                except Exception:
                    if k >= retries:
                        raise
                    time.sleep(retry_delay * k)
            raise RuntimeError("unreachable")

        try:
            chapters = _with_retry(_ai, attempts=retries, delay=retry_delay)
        except Exception as e:
            # AI가 끝내 실패해도 오프라인 템플릿으로 고객이 빈손이 되지 않게 한다 (메타에 기록)
            chapters = AI.generate_chapters(order, chart, duo_chart, dry_run=True)
            chapters["meta"] = dict(chapters["meta"], generated_by="template-fallback", error=str(e)[:200])
            record("ai_chapters", False, int((time.time() - t0) * 1000),
                   {"generated_by": "template-fallback", "error": str(e)[:300]}, attempts_used)
        else:
            record("ai_chapters", True, int((time.time() - t0) * 1000),
                   {"generated_by": chapters["meta"].get("generated_by"), "model": chapters["meta"].get("model"),
                    "chapters": len(chapters["chapters"]), "monthly": len(chapters["monthly"]), "roadmap": len(chapters["roadmap"])},
                   attempts_used)

        duo_obj = None
        if duo_chart is not None:
            porder = dict(order, customer=order["partner"], partner=None)
            try:
                pch = _with_retry(lambda: AI.generate_chapters(porder, duo_chart, None, dry_run=dry_run, model=gemini_model,
                                                               fallback_on_error=False), attempts=retries, delay=retry_delay)
            except Exception:
                pch = AI.generate_chapters(porder, duo_chart, None, dry_run=True)
                pch["meta"] = dict(pch["meta"], generated_by="template-fallback")
            duo_obj = {"chart": duo_chart, "chapters": pch}
            (out_dir / f"{_safe_name(duo_chart['name'])}_chapters.json").write_text(
                json.dumps(pch, ensure_ascii=False, indent=2), encoding="utf-8")
        chapters_path = out_dir / f"{_safe_name(cust['name'])}_chapters.json"
        chapters_path.write_text(json.dumps(chapters, ensure_ascii=False, indent=2), encoding="utf-8")

        # ----- 3. A5 PDF -----
        t0 = time.time()
        status.set(processing_step="render_pdf")
        if out_pdf is None:
            out_pdf = out_dir / f"{_safe_name(cust['name'])}_분석서_{order_id}.pdf"
        out_pdf = Path(out_pdf)
        build_dir = out_dir / "build"
        render = _with_retry(
            lambda: RP.render_document(order, chart, chapters, duo_obj, out_pdf=out_pdf, png_dir=png_dir,
                                       png_pages=png_pages, build_dir=build_dir),
            attempts=retries, delay=retry_delay)
        record("render_pdf", True, int((time.time() - t0) * 1000), {
            "pdf": str(out_pdf), "pages": render["pages"], "sizeKB": render["size_kb"],
            "adjusted": render["adjusted"], "remainingIssues": len(render["remaining_issues"]),
            "html": render.get("html"), "renderReport": str(build_dir / "render_report.json")})
        status.set("rendered", pdf_path=str(out_pdf), pages=render["pages"])

        # ----- 4. 메일 -----
        mail_res: Dict[str, Any] = {"skipped": True}
        if send:
            t0 = time.time()
            status.set(processing_step="mail")
            mail_res = _with_retry(
                lambda: MA.send_report_email(order, chart, chapters, [out_pdf], dry_run=dry_run,
                                             out_dir=out_dir, max_retries=retries),
                attempts=retries, delay=retry_delay)
            record("mail", bool(mail_res.get("ok")), int((time.time() - t0) * 1000), {
                "to": mail_res.get("to"), "subject": mail_res.get("subject"), "id": mail_res.get("id"),
                "dryRun": mail_res.get("dry_run"), "eml": mail_res.get("eml"),
                "htmlPreview": mail_res.get("html_preview"), "textPreview": mail_res.get("text_preview"),
                "attachments": [Path(p).name for p in mail_res.get("attachments", [])]})

        # ----- 5. 완료 -----
        if dry_run:
            final_status = "rendered" if not send else "rendered"  # dry-run 은 실제 발송이 없으니 sent 로 올리지 않는다
        else:
            final_status = "sent" if send else "rendered"
        status.set(final_status, sentAt=_now() if (final_status == "sent") else None, pdf_path=str(out_pdf), pages=render["pages"])
        result.update({
            "ok": True, "status": final_status, "pdf": str(out_pdf), "pdfSizeKB": render["size_kb"],
            "pages": render["pages"], "pageDimsPt": render["page_dims_pt"], "textChars": render["text_chars"],
            "elementsCheck": chart["elements"]["check_line"], "elementsVerified": chart["elements"]["verified"],
            "generatedBy": chapters["meta"].get("generated_by"),
            "email": mail_res, "chart": str(chart_path), "chapters": str(chapters_path),
            "renderReport": str(build_dir / "render_report.json"),
            "statusFile": str(status.path) if status.path else None,
            "pngs": render.get("pngs", []),
        })
    except Exception as e:  # noqa: BLE001
        tb = traceback.format_exc(limit=4)
        status.set("failed", error=f"{type(e).__name__}: {str(e)[:400]}")
        result.update({"ok": False, "status": "failed", "error": f"{type(e).__name__}: {str(e)[:400]}", "trace": tb})
    finally:
        result["elapsedMs"] = int((time.time() - started) * 1000)
        result["finishedAt"] = _now()
        (out_dir / "pipeline_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="명리단도 주문 파이프라인 (만세력→AI→PDF→메일)")
    ap.add_argument("--order", required=True, help="order JSON 경로")
    ap.add_argument("--dry-run", action="store_true", help="키가 있어도 실호출 없이 템플릿+.eml 로컬 실행")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--out-pdf", default=None)
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--target-year", type=int, default=None)
    ap.add_argument("--status-file", default=None)
    ap.add_argument("--no-email", action="store_true")
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--png-pages", default=None, help="쉼표 구분 페이지 번호 (예: 1,5)")
    ap.add_argument("--png-dir", default=None)
    ap.add_argument("--model", default=None)
    args = ap.parse_args(argv)

    order = json.loads(Path(args.order).read_text(encoding="utf-8"))
    png_pages = [int(x) for x in args.png_pages.split(",") if x.strip()] if args.png_pages else None
    res = run_pipeline(order, dry_run=args.dry_run, out_dir=args.out_dir, out_pdf=args.out_pdf,
                       as_of=args.as_of, target_year=args.target_year, status_file=args.status_file,
                       send=not args.no_email, retries=args.retries, png_pages=png_pages, png_dir=args.png_dir,
                       gemini_model=args.model)
    brief = {k: res.get(k) for k in ("ok", "status", "orderId", "dryRun", "pdf", "pdfSizeKB", "pages", "elementsCheck",
                                     "elementsVerified", "generatedBy", "elapsedMs", "error", "statusFile")}
    brief["steps"] = [(s["name"], s["ok"], s["ms"]) for s in res.get("steps", [])]
    brief["email"] = {k: (res.get("email") or {}).get(k) for k in ("ok", "to", "subject", "dry_run", "id", "eml", "html_preview")}
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
