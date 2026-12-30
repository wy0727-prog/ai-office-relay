#!/usr/bin/env python3
"""
명리단도 斷道 — 엔진 러너 HTTP 서버 (approve.js / webhook.js 의 ENGINE_URL 계약)

  POST /run      Authorization: Bearer <ENGINE_TOKEN>
                 { "order": {...}, "dry_run": false, "as_of": "...", "target_year": 2027, "force": false }
                 → 파이프라인 실행(만세력→AI→PDF→메일) 후 결과 JSON 반환. 주문별 결과 파일로 멱등 처리.
  GET  /health   → { ok, dry_run, orders_done }

  실행 (예):
    ENGINE_TOKEN=... GEMINI_API_KEY=... RESEND_API_KEY=... MAIL_FROM=... \
    LD_LIBRARY_PATH=/workspace/.chromelibs/usr/lib/x86_64-linux-gnu \
    python3 engine/server.py --host 0.0.0.0 --port 8787

  ※ Cloudflare Pages Functions(approve.js)에서 ENGINE_URL=https://<이 서버> 로 호출한다.
  ※ 상시 서버는 사용자가 직접 띄우는 선택 사항이다(로컬/소형 VM). 이 파일은 실행·검증용.
"""
from __future__ import annotations

import argparse
import base64
import gc
import json
import os
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

ENGINE_DIR = Path(__file__).resolve().parent
BASE = ENGINE_DIR.parent
sys.path.insert(0, str(ENGINE_DIR))
import pipeline as PL  # noqa: E402

LOCK = threading.Lock()
ENGINE_TOKEN = os.environ.get("ENGINE_TOKEN", "")
OUT_ROOT = Path(os.environ.get("PIPELINE_OUT_DIR") or (BASE / "outbox"))
DRY_RUN_DEFAULT = os.environ.get("ENGINE_DRY_RUN", "") == "1"
INCLUDE_PDF = os.environ.get("INCLUDE_PDF_BASE64", "") == "1"


def _out_dir_for(order_id: str) -> Path:
    return OUT_ROOT / "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in order_id)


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


class Handler(BaseHTTPRequestHandler):
    server_version = "MyeonglidandoEngine/1.0"

    def _json(self, data: Dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") in ("/health", ""):
            done = 0
            if OUT_ROOT.exists():
                done = sum(1 for _ in OUT_ROOT.glob("*/pipeline_result.json"))
            self._json({"ok": True, "engine": "myeonglidando", "dry_run": DRY_RUN_DEFAULT, "orders_done": done})
            return
        self._json({"ok": False, "error": "not_found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        if self.path.rstrip("/") != "/run":
            self._json({"ok": False, "error": "not_found"}, 404)
            return
        if ENGINE_TOKEN:
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {ENGINE_TOKEN}":
                self._json({"ok": False, "error": "인증이 필요합니다."}, 401)
                return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            self._json({"ok": False, "error": "JSON 본문이 필요합니다."}, 400)
            return
        with LOCK:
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
