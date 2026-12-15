#!/usr/bin/env python3
"""메타 뮤즈·피클용 릴레이 도우미 (signal · pending · reply · feed · inject).

키는 환경변수에서만 읽습니다. 명령줄 인자나 파일로 키를 넘기지 마세요.

    export RELAY_URL="https://ai-office-relay.onrender.com"
    export RELAY_SHARED_KEY="..."          # 금고에서 꺼내 환경변수로만
    python muse_relay.py signal
    python muse_relay.py pending --for-agent muse
    python muse_relay.py reply <item_id> "답변 본문"
    python muse_relay.py feed --limit 20
    python muse_relay.py inject <meeting_id> "팀장 정정·추가 지시"

종료 코드: 0 성공, 1 설정 오류, 2 요청 실패.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import httpx

RETRY_DELAYS = (2, 4, 8)


def _settings() -> tuple[str, str]:
    base = os.environ.get("RELAY_URL", "").strip().rstrip("/")
    key = os.environ.get("RELAY_SHARED_KEY", "").strip()
    if not base:
        print("RELAY_URL 환경변수가 없습니다.", file=sys.stderr)
        raise SystemExit(1)
    if not key:
        print("RELAY_SHARED_KEY 환경변수가 없습니다.", file=sys.stderr)
        raise SystemExit(1)
    return base, key


def _request(client: httpx.Client, method: str, url: str, **kwargs) -> httpx.Response:
    """One request with 429/5xx retries; never prints the key."""
    last: httpx.Response | None = None
    for attempt, delay in enumerate((0,) + RETRY_DELAYS):
        if delay:
            time.sleep(delay)
        try:
            response = client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            last = None
            print(f"요청 실패({attempt + 1}/4): {exc}", file=sys.stderr)
            continue
        last = response
        if response.status_code == 429:
            wait = int(response.headers.get("Retry-After", "5") or 5)
            print(f"429 · {wait}초 뒤 재시도", file=sys.stderr)
            time.sleep(min(wait, 30))
            continue
        if response.status_code >= 500:
            print(f"{response.status_code} · 재시도", file=sys.stderr)
            continue
        return response
    print("요청이 실패했습니다. 릴레이 상태와 키를 확인하세요.", file=sys.stderr)
    raise SystemExit(2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI Office relay helper")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("signal", help="대기 중인 항목이 있는지만 확인 (가벼움)")
    pending = sub.add_parser("pending", help="대기 중인 항목 가져오기")
    pending.add_argument("--for-agent", choices=("muse", "pickle"), default="muse")
    pending.add_argument("--limit", type=int, default=10)
    reply = sub.add_parser("reply", help="항목 하나에 답변 달기")
    reply.add_argument("item_id")
    reply.add_argument("text")
    feed = sub.add_parser("feed", help="채팅방 피드 읽기(읽기 전용)")
    feed.add_argument("--limit", type=int, default=20)
    inject = sub.add_parser(
        "inject", help="진행 중인 회의에 팀장(피클) 정정·추가 지시 넣기"
    )
    inject.add_argument("meeting_id")
    inject.add_argument("feedback")
    inject.add_argument(
        "--no-trigger",
        action="store_true",
        help="대화가 쉬고 있어도 다음 턴을 열지 않고 기록만 남긴다",
    )
    args = parser.parse_args(argv)

    base, key = _settings()
    headers = {"X-API-Key": key}

    with httpx.Client(base_url=base, headers=headers, timeout=20.0) as client:
        if args.command == "signal":
            response = _request(client, "GET", "/api/muse-chat/signal")
            body = response.json()
            print(json.dumps(body, ensure_ascii=False, indent=2))
            if body.get("has_pending"):
                print(
                    f"→ 대기 {body['pending_count']}건 "
                    f"(뮤즈 {body['by_source']['web'] + body['by_source']['agent-room']} · "
                    f"피클 {body['by_source']['pickle']})",
                    file=sys.stderr,
                )
            return 0

        if args.command == "pending":
            response = _request(
                client,
                "GET",
                "/api/muse-chat/pending",
                params={"for_agent": args.for_agent, "limit": args.limit},
            )
            print(json.dumps(response.json(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "reply":
            response = _request(
                client,
                "POST",
                "/api/muse-chat/reply",
                json={"id": args.item_id, "reply": args.text},
            )
            body = response.json()
            print(json.dumps(body, ensure_ascii=False, indent=2))
            if response.status_code == 409:
                print("이미 답변한 항목입니다. 다음 턴은 만들지 않았습니다.", file=sys.stderr)
                return 0
            if response.status_code == 404:
                print("없는 항목 id입니다.", file=sys.stderr)
                return 2
            if body.get("next_item"):
                nxt = body["next_item"]
                print(
                    f"→ 다음 턴 {nxt['turn_index']}/{nxt['max_turns']} "
                    f"({nxt['source']}) 대기",
                    file=sys.stderr,
                )
            elif body.get("meeting_ended"):
                print("→ 회의 종료", file=sys.stderr)
            return 0

        if args.command == "feed":
            response = _request(
                client, "GET", "/api/agent-chat/feed", params={"limit": args.limit}
            )
            print(json.dumps(response.json(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "inject":
            response = _request(
                client,
                "POST",
                f"/api/muse-chat/meetings/{args.meeting_id}/inject",
                json={
                    "feedback": args.feedback,
                    "trigger_next": not args.no_trigger,
                },
            )
            body = response.json()
            print(json.dumps(body, ensure_ascii=False, indent=2))
            if response.status_code == 404:
                print("없는 회의 id입니다.", file=sys.stderr)
                return 2
            if response.status_code == 409:
                print("이미 끝난(중지된) 회의입니다.", file=sys.stderr)
                return 2
            nxt = body.get("triggered_next_item")
            if nxt:
                print(
                    f"→ 다음 턴 {nxt['turn_index']}/{nxt['max_turns']} "
                    f"({nxt['source']}) 생성",
                    file=sys.stderr,
                )
            else:
                print(
                    f"→ 피드백 저장(대기 턴 {body.get('pending_turns', 0)}건의 맥락에 반영)",
                    file=sys.stderr,
                )
            return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
