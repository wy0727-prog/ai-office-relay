#!/usr/bin/env python3
"""
명리단도 斷道 — 엔진 러너 HTTP 서버 (approve.js / webhook.js 의 ENGINE_URL 계약)

  POST /run      Authorization: Bearer <ENGINE_TOKEN>
                 { "order": {...}, "dry_run": false, "as_of": "...", "target_year": 2027, "force": false,
                   "send": true, "retries": 3,
                   "async": true, "callback_url": "https://myeonglidando.com/api/engine-callback" }
                 · async 없음/거짓 → 기존과 동일한 동기 실행(만세력→AI→PDF→메일) 후 결과 JSON 반환(하위 호환).
                 · async 참 → 요청 검증 후 백그라운드 스레드에서 파이프라인을 실행하고
                   즉시 202 Accepted 로 { "ok": true, "accepted": true, "order_id": ..., "status": "processing" } 반환.
                   완료(성공/실패)되면 callback_url 로 POST 콜백(Authorization: Bearer <ENGINE_TOKEN> · X-Engine-Token).
                   콜백 본문: { order_id, status: sent|rendered|failed, sent_at, pdf_key, error_message, ... }
                   콜백 실패 시 최대 2회 재시도(짧은 백오프).
                 · 중복 방지: 같은 order_id 가 지금 in_flight 이거나 results/{order_id}.json 이 이미 sent 면
                   다시 만들거나 보내지 않고 현재 상태만 돌려준다.
  GET  /result/{order_id}   Authorization: Bearer <ENGINE_TOKEN>
                 → { ok, found, order_id, status: processing|sent|rendered|failed|not_found, sent_at, pdf_key, ... }
  GET  /health   → { ok, dry_run, orders_done, in_flight }

  실행 (예):
    ENGINE_TOKEN=... GEMINI_API_KEY=... RESEND_API_KEY=... MAIL_FROM=... \
    LD_LIBRARY_PATH=/workspace/.chromelibs/usr/lib/x86_64-linux-gnu \
    python3 engine/server.py --host 0.0.0.0 --port 8787

  ※ Cloudflare Pages Functions(approve.js)에서 ENGINE_URL=https://<이 서버> 로 호출한다.
"""
from __future__ import annotations

import argparse
import base64
import gc
import hmac
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import unquote, urlsplit

ENGINE_DIR = Path(__file__).resolve().parent
BASE = ENGINE_DIR.parent
sys.path.insert(0, str(ENGINE_DIR))
import pipeline as PL  # noqa: E402

KST = timezone(timedelta(hours=9))

STATE_LOCK = threading.Lock()   # in_flight · results 기록 보호 (아주 짧게만 잡는다)
RUN_LOCK = threading.Lock()     # 파이프라인 실제 실행 직렬화 (메모리 보호 — 예전 전역 LOCK 대체)
IN_FLIGHT: set = set()          # 지금 백그라운드에서 돌고 있는 order_id 들

ENGINE_TOKEN = os.environ.get("ENGINE_TOKEN", "")
OUT_ROOT = Path(os.environ.get("PIPELINE_OUT_DIR") or (BASE / "outbox"))
DRY_RUN_DEFAULT = os.environ.get("ENGINE_DRY_RUN", "") == "1"
INCLUDE_PDF = os.environ.get("INCLUDE_PDF_BASE64", "") == "1"
CALLBACK_ATTEMPTS = 3           # 최초 1회 + 최대 2회 재시도
CALLBACK_BACKOFF = (1.5, 3.0)   # 재시도 전 대기(초)
CALLBACK_TIMEOUT = 20
USER_AGENT = "myeonglidando-engine/1.0 (python-urllib)"
FINAL_STATUSES = ("sent", "rendered", "failed")


def _now_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _safe_id(order_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(order_id))


def _out_dir_for(order_id: str) -> Path:
    return OUT_ROOT / _safe_id(order_id)


def _results_dir() -> Path:
    return OUT_ROOT / "results"


def _result_path(order_id: str) -> Path:
    return _results_dir() / f"{_safe_id(order_id)}.json"


def _pdf_key(order_id: str) -> str:
    return f"pdf/{order_id}.pdf"


def _write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read_result(order_id: str) -> Optional[Dict[str, Any]]:
    p = _result_path(order_id)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _authorized(headers: Any) -> bool:
    """Authorization: Bearer <ENGINE_TOKEN> 또는 X-Engine-Token: <ENGINE_TOKEN>."""
    if not ENGINE_TOKEN:
        return True
    auth = str(headers.get("Authorization") or "").strip()
    token = ""
    m = re.match(r"^Bearer\s+(.+)$", auth, re.I)
    if m:
        token = m.group(1).strip()
    if not token:
        token = str(headers.get("X-Engine-Token") or "").strip()
    return bool(token) and hmac.compare_digest(token.encode("utf-8"), ENGINE_TOKEN.encode("utf-8"))


def handle_run(body: Dict[str, Any]) -> Dict[str, Any]:
    order = body.get("order") or {}
    order_id = str(order.get("id") or "MLD-LOCAL-0000")
    out_dir = _out_dir_for(order_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    force = bool(body.get("force"))
    dry_run = bool(body["dry_run"]) if "dry_run" in body else DRY_RUN_DEFAULT

    result_file = out_dir / "pipeline_result.json"
    # 멱등: 같은 주문의 성공 결과가 있으면 다시 돌리지 않는다(이중 발송 방지)
    if result_file.exists() and not force:
        try:
            prev = json.loads(result_file.read_text(encoding="utf-8"))
            if prev.get("ok") and prev.get("orderId") == order_id and not body.get("rerun_failed"):
                prev["cached"] = True
                return _shape_response(prev, order_id, out_dir, dry_run, include_pdf=INCLUDE_PDF)
        except Exception:
            pass

    res = PL.run_pipeline(
        order, dry_run=dry_run, out_dir=out_dir,
        as_of=body.get("as_of"), target_year=body.get("target_year"),
        send=bool(body.get("send", True)), retries=int(body.get("retries", 3)),
    )
    return _shape_response(res, order_id, out_dir, dry_run, include_pdf=INCLUDE_PDF)


def _shape_response(res: Dict[str, Any], order_id: str, out_dir: Path, dry_run: bool, include_pdf: bool = False) -> Dict[str, Any]:
    email = res.get("email") or {}
    out: Dict[str, Any] = {
        "ok": bool(res.get("ok")),
        "orderId": order_id,
        "status": res.get("status"),
        "sentAt": res.get("finishedAt") or res.get("updatedAt"),
        "pages": res.get("pages"),
        "elapsedMs": res.get("elapsedMs"),
        "dry_run": bool(dry_run or email.get("dry_run")),
        "cached": bool(res.get("cached")),
        "pdf": res.get("pdf"),
        "error": res.get("error"),
        "steps": [s.get("name") for s in (res.get("steps") or [])],
        "step_results": [{"name": s.get("name"), "ok": s.get("ok"), "ms": s.get("ms")} for s in (res.get("steps") or [])],
        "email": {"ok": email.get("ok"), "id": email.get("id"), "to": email.get("to"), "subject": email.get("subject"),
                  "dry_run": email.get("dry_run"), "eml": email.get("eml")} if email else None,
    }
    if include_pdf and res.get("ok") and res.get("pdf"):
        p = Path(res["pdf"])
        if p.exists():
            out["pdf_base64"] = base64.b64encode(p.read_bytes()).decode("ascii")
    return out


# ---------------------------------------------------------------------------
# 비동기 실행 · 결과 조회 · 콜백
# ---------------------------------------------------------------------------

def validate_async_request(body: Dict[str, Any]) -> Optional[str]:
    """백그라운드로 넘기기 전에 최소한의 요청 검증(즉시 400 으로 돌려줄 수 있는 것만)."""
    order = body.get("order")
    if not isinstance(order, dict) or not order:
        return "order 객체가 필요합니다."
    order_id = str(order.get("id") or "").strip()
    if not order_id:
        return "order.id 가 필요합니다."
    cust = order.get("customer")
    if not isinstance(cust, dict) or not cust.get("name") or not cust.get("birthDate"):
        return "order.customer.name / birthDate 가 필요합니다."
    if order.get("pkg") == "duo" and not isinstance(order.get("partner"), dict):
        return "duo 상품은 partner 정보가 필요합니다."
    cb = body.get("callback_url")
    if cb is not None and cb != "":
        if not isinstance(cb, str) or not re.match(r"^https?://[^\s]+$", cb.strip()):
            return "callback_url 은 http(s) URL 이어야 합니다."
    return None


def start_async_run(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """검증된 요청을 백그라운드 스레드로 넘기고 즉시 응답(202 / 중복 200)을 돌려준다."""
    order = body["order"]
    order_id = str(order["id"]).strip()
    callback_url = str(body.get("callback_url") or "").strip()
    now = _now_iso()
    with STATE_LOCK:
        if order_id in IN_FLIGHT:
            # 이미 돌고 있다 — 새로 만들지 않는다.
            return 202, {"ok": True, "accepted": True, "duplicate": True, "order_id": order_id, "status": "processing"}
        prev = _read_result(order_id)
        if prev and prev.get("status") == "sent":
            # 이미 발송 완료 — 재생성·재발송하지 않고 현재 상태만 돌려준다.
            return 200, {"ok": True, "accepted": False, "duplicate": True, "order_id": order_id, "status": "sent",
                         "sent_at": prev.get("sent_at"), "pdf_key": prev.get("pdf_key")}
        IN_FLIGHT.add(order_id)
        _write_json_atomic(_result_path(order_id), {
            "order_id": order_id, "status": "processing", "started_at": now, "finished_at": None,
            "sent_at": None, "pdf_key": None, "error_message": None,
            "callback_url": callback_url or None,
        })
    t = threading.Thread(target=_background_run, args=(dict(body), order_id, callback_url, now),
                         daemon=True, name=f"run-{_safe_id(order_id)[:24]}")
    t.start()
    return 202, {"ok": True, "accepted": True, "order_id": order_id, "status": "processing", "started_at": now}


def _background_run(body: Dict[str, Any], order_id: str, callback_url: str, started_at: str) -> None:
    run_body = {k: v for k, v in body.items() if k not in ("async", "callback_url")}
    out: Dict[str, Any]
    try:
        with RUN_LOCK:
            out = handle_run(run_body)
            gc.collect()
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "status": "failed", "error": f"{type(e).__name__}: {e}"}

    finished = _now_iso()
    ok = bool(out.get("ok"))
    status = str(out.get("status") or "")
    if status not in FINAL_STATUSES:
        status = "rendered" if ok else "failed"
    sent_at = (out.get("sentAt") or out.get("sent_at")) if status == "sent" else None
    error_message = None if ok else str(out.get("error") or "엔진 파이프라인 실패")[:400]
    rec: Dict[str, Any] = {
        "order_id": order_id, "status": status, "started_at": started_at, "finished_at": finished,
        "sent_at": sent_at, "pdf_key": _pdf_key(order_id) if ok else None, "error_message": error_message,
        "dry_run": bool(out.get("dry_run")), "pages": out.get("pages"), "elapsed_ms": out.get("elapsedMs"),
    }
    if callback_url:
        payload = {
            "order_id": order_id, "status": status, "sent_at": sent_at, "pdf_key": rec["pdf_key"],
            "error_message": error_message, "dry_run": rec["dry_run"], "pages": rec["pages"],
            "elapsed_ms": rec["elapsed_ms"], "finished_at": finished,
        }
        rec["callback"] = send_callback(callback_url, payload)
    with STATE_LOCK:
        try:
            _write_json_atomic(_result_path(order_id), rec)
        finally:
            IN_FLIGHT.discard(order_id)


def send_callback(url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """완료 콜백 POST. 실패 시 최대 2회 재시도(짧은 백오프)."""
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT}
    if ENGINE_TOKEN:
        headers["Authorization"] = f"Bearer {ENGINE_TOKEN}"
        headers["X-Engine-Token"] = ENGINE_TOKEN
    last_status: Optional[int] = None
    last_error: Optional[str] = None
    for attempt in range(1, CALLBACK_ATTEMPTS + 1):
        try:
            req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=CALLBACK_TIMEOUT) as r:
                code = int(getattr(r, "status", 200) or 200)
                text = r.read(300).decode("utf-8", "replace")
                if 200 <= code < 300:
                    return {"ok": True, "attempts": attempt, "status": code}
                last_status, last_error = code, text[:200]
        except urllib.error.HTTPError as e:
            last_status = e.code
            try:
                last_error = e.read(300).decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001
                last_error = str(e)
        except Exception as e:  # noqa: BLE001
            last_error = f"{type(e).__name__}: {e}"[:200]
        if attempt < CALLBACK_ATTEMPTS:
            time.sleep(CALLBACK_BACKOFF[min(attempt - 1, len(CALLBACK_BACKOFF) - 1)])
    return {"ok": False, "attempts": CALLBACK_ATTEMPTS, "status": last_status, "error": last_error}


def get_result(order_id: str) -> Dict[str, Any]:
    """현재 상태: in_flight → processing · results/{id}.json → 그 상태 · 없으면 (동기 실행) pipeline_result.json 폴백."""
    with STATE_LOCK:
        in_flight = order_id in IN_FLIGHT
        rec = _read_result(order_id)
    if rec is None:
        pr = _out_dir_for(order_id) / "pipeline_result.json"
        if pr.exists():
            try:
                out = json.loads(pr.read_text(encoding="utf-8"))
                ok = bool(out.get("ok"))
                st = str(out.get("status") or ("rendered" if ok else "failed"))
                rec = {
                    "order_id": order_id, "status": st,
                    "sent_at": out.get("finishedAt") if st == "sent" else None,
                    "pdf_key": _pdf_key(order_id) if ok else None,
                    "error_message": None if ok else out.get("error"),
                    "dry_run": bool(out.get("dryRun")), "pages": out.get("pages"), "elapsed_ms": out.get("elapsedMs"),
                    "started_at": out.get("startedAt"), "finished_at": out.get("finishedAt"),
                }
            except Exception:
                rec = None
    if rec is None and not in_flight:
        return {"ok": True, "found": False, "order_id": order_id, "status": "not_found"}
    rec = dict(rec or {"order_id": order_id})
    status = "processing" if in_flight else str(rec.get("status") or "not_found")
    return {
        "ok": True, "found": True, "order_id": order_id, "status": status,
        "sent_at": rec.get("sent_at"), "pdf_key": rec.get("pdf_key"), "error_message": rec.get("error_message"),
        "dry_run": bool(rec.get("dry_run")), "pages": rec.get("pages"), "elapsed_ms": rec.get("elapsed_ms"),
        "started_at": rec.get("started_at"), "finished_at": rec.get("finished_at"),
        "in_flight": in_flight, "callback": rec.get("callback"),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "MyeonglidandoEngine/1.1"

    def _json(self, data: Dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path in ("/health", ""):
            done = 0
            if OUT_ROOT.exists():
                done = sum(1 for _ in OUT_ROOT.glob("*/pipeline_result.json"))
            with STATE_LOCK:
                in_flight = len(IN_FLIGHT)
            self._json({"ok": True, "engine": "myeonglidando", "dry_run": DRY_RUN_DEFAULT, "orders_done": done, "in_flight": in_flight})
            return
        if path.startswith("/result/"):
            if not _authorized(self.headers):
                self._json({"ok": False, "error": "인증이 필요합니다."}, 401)
                return
            order_id = unquote(path[len("/result/"):]).strip()
            if not order_id:
                self._json({"ok": False, "error": "order_id 가 필요합니다."}, 400)
                return
            self._json(get_result(order_id), 200)
            return
        self._json({"ok": False, "error": "not_found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path != "/run":
            self._json({"ok": False, "error": "not_found"}, 404)
            return
        if not _authorized(self.headers):
            self._json({"ok": False, "error": "인증이 필요합니다."}, 401)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
        except Exception:  # noqa: BLE001
            self._json({"ok": False, "error": "JSON 본문이 필요합니다."}, 400)
            return

        if body.get("async"):
            err = validate_async_request(body)
            if err:
                self._json({"ok": False, "error": err}, 400)
                return
            try:
                status, out = start_async_run(body)
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
                return
            self._json(out, status)
            return

        with RUN_LOCK:
            try:
                out = handle_run(body)
                self._json(out, 200 if out.get("ok") else 502)
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc(limit=3)}, 500)
            finally:
                gc.collect()

    def log_message(self, fmt: str, *args: Any) -> None:  # quieter logs
        sys.stderr.write("[engine] " + (fmt % args) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description="명리단도 엔진 러너 HTTP 서버")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args()
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[engine] listening on http://{args.host}:{args.port}  (dry_run={DRY_RUN_DEFAULT}, auth={'on' if ENGINE_TOKEN else 'off'})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
