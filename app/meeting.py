"""Automatic meeting rules: who speaks next, and the body passed between turns.

A meeting is a chain of items that share one `meeting_id`. Turn 1 is created by
the dashboard, then each reply to a pending turn queues exactly one next turn.
The order depends on `meeting_mode`:

    muse_pickle  (기본값, 기존 동작)  메타 뮤즈 → 피클 → 메타 뮤즈 → 피클 → …
    pickle_gemini                     제미나이 → 피클 → 제미나이 → 피클 → …
    all                               제미나이 → 피클 → 메타 뮤즈 → 제미나이 → …

`gemini` 차례는 서버가 Gemini API로 직접 답하므로(즉시 응답) 메타 뮤즈가
연결되지 않아도 바로 2인 자동 회의가 돌아간다.

The chain stops when `turn_index` reaches `max_turns`, so the number of turns a
meeting can ever produce is bounded by `max_turns` (2–50). `max_turns = 0` means
**무제한**: the chain keeps queueing turns until the meeting is stopped with
`POST /api/muse-chat/meetings/{id}/stop` (header `[자동 회의 n/∞]`).

`turn_interval_sec` (0·60·180·300·600) puts a pause between turns: the reply is
saved at once, but the next turn is created only after that many seconds
(`awaiting_next_turn` + `next_turn_due_at` on the answered item), and a stop in
between cancels it.
"""

from __future__ import annotations

import re
import uuid

from .util import now_iso, new_id

MUSE_SOURCES = ("web", "agent-room")
AGENT_SOURCES: dict[str, tuple[str, ...]] = {
    "muse": MUSE_SOURCES,
    "pickle": ("pickle",),
    "gemini": ("gemini",),
}
SPEAKER = {
    "web": "메타 뮤즈",
    "agent-room": "메타 뮤즈",
    "pickle": "피클 AI",
    "gemini": "제미나이",
}

# 회의 참여 구성 → 발언 순서(첫 턴이 첫 원소).
MEETING_ORDER: dict[str, tuple[str, ...]] = {
    "muse_pickle": ("agent-room", "pickle"),
    "pickle_gemini": ("gemini", "pickle"),
    "all": ("gemini", "pickle", "agent-room"),
}
# API 기본값은 관례적으로 기존 동작(뮤즈+피클)을 유지한다. 웹 화면은 항상
# meeting_mode 를 명시로 보내고, 기본 선택은 pickle_gemini 다.
DEFAULT_MEETING_MODE = "muse_pickle"


def normalise_mode(mode: str | None) -> str:
    return mode if mode in MEETING_ORDER else DEFAULT_MEETING_MODE


# `meeting_turns=0` 은 무제한 회의(수동 종료 전까지 계속)를 뜻한다.
UNLIMITED_TURNS = 0


def is_unlimited(max_turns: int | str | None) -> bool:
    """`max_turns` 가 무제한(0)인지."""
    try:
        return int(max_turns or 0) == UNLIMITED_TURNS
    except (TypeError, ValueError):
        return False


def turns_label(max_turns: int | str | None) -> str:
    return "∞" if is_unlimited(max_turns) else str(int(max_turns or 1))


def header(turn_index: int, max_turns: int, topic: str) -> str:
    return f"[자동 회의 {turn_index}/{turns_label(max_turns)}] {topic}"


HEADER_RE = re.compile(r"^\[자동 회의 (\d+)/(\d+|∞)\]\s*(.*)$", re.DOTALL | re.MULTILINE)


def _base_item(
    *,
    message: str,
    source: str,
    meeting_id: str | None,
    topic: str | None,
    turn_index: int,
    max_turns: int,
    meeting_mode: str | None = None,
    turn_interval_sec: int = 0,
) -> dict:
    created_at = now_iso()
    return {
        "id": new_id(),
        "message": message,
        "source": source,
        "status": "pending",
        "reply": "",
        "created_at": created_at,
        "replied_at": None,
        "acked": False,
        "meeting_id": meeting_id,
        "topic": topic,
        "turn_index": turn_index,
        "max_turns": max_turns,
        # 무제한 회의는 남은 턴이 없다(-1 = ∞).
        "turns_left": -1 if is_unlimited(max_turns) else max(0, max_turns - turn_index),
        "meeting_mode": meeting_mode,
        # 턴 사이 간격(초). 0이면 즉각, 60·180·300·600이면 그만큼 기다렸다가 다음 발언.
        "turn_interval_sec": int(turn_interval_sec or 0),
        "awaiting_next_turn": False,
        "next_turn_due_at": None,
        "meeting_stopped": False,
        "stopped_at": None,
    }


def first_turn(
    *,
    message: str,
    target: str = "muse",
    meeting_turns: int = 1,
    topic: str | None = None,
    meeting_mode: str | None = None,
    turn_interval_sec: int = 0,
) -> dict:
    """Build the item created by `/api/muse-chat/send`."""
    text = (message or "").strip()
    if not text:
        raise ValueError("message is empty")
    meeting_turns = int(meeting_turns)
    mode = normalise_mode(meeting_mode)

    if is_unlimited(meeting_turns) or meeting_turns >= 2:
        agenda = (topic or text).strip()
        meeting_id = uuid.uuid4().hex[:10]
        body = header(1, meeting_turns, agenda)
        if agenda != text:
            body = f"{body}\n\n{text}"
        return _base_item(
            message=body,
            source=MEETING_ORDER[mode][0],
            meeting_id=meeting_id,
            topic=agenda,
            turn_index=1,
            max_turns=meeting_turns,
            meeting_mode=mode,
            turn_interval_sec=turn_interval_sec,
        )

    source = "muse" if target == "muse" else target
    source = "web" if source == "muse" else source
    if source not in ("web", "pickle", "gemini"):
        source = "web"
    return _base_item(
        message=text,
        source=source,
        meeting_id=None,
        topic=None,
        turn_index=1,
        max_turns=1,
    )


def next_source(source: str, meeting_mode: str | None = None) -> str:
    """The agent that answers after `source` inside a meeting."""
    order = MEETING_ORDER.get(normalise_mode(meeting_mode))
    if order and source in order:
        return order[(order.index(source) + 1) % len(order)]
    # 옛 항목(meeting_mode 없음)이나 순서 밖 source 는 기존 규칙으로.
    return "pickle" if source in MUSE_SOURCES else "agent-room"


def has_more_turns(item: dict) -> bool:
    """다음 턴을 만들 수 있는가.

    무제한 회의(`max_turns == 0`)는 수동 종료 전까지 계속 `True` 다. 종료 여부는
    회의 상태(Store)가 판단하므로 여기서는 턴 수만 본다.
    """
    if not item.get("meeting_id"):
        return False
    if is_unlimited(item.get("max_turns")):
        return True
    max_turns = int(item.get("max_turns") or 1)
    turn_index = int(item.get("turn_index") or 1)
    return max_turns >= 2 and turn_index < max_turns


# 옛 이름(기존 호출부·테스트 호환).
needs_next_turn = has_more_turns


def next_turn(previous: dict, previous_reply: str) -> dict:
    """The single follow-up item queued when `previous` is answered."""
    turn_index = int(previous["turn_index"]) + 1
    max_turns = int(previous["max_turns"])
    topic = previous.get("topic") or ""
    mode = normalise_mode(previous.get("meeting_mode"))
    source = next_source(previous["source"], previous.get("meeting_mode"))
    speaker = SPEAKER.get(previous["source"], "상대")
    reply = (previous_reply or "").strip()

    body = (
        f"{header(turn_index, max_turns, topic)}\n\n"
        f"▶ 직전 발언 · {speaker}:\n{reply}\n\n"
        f"▶ 요청: 위 의견을 이어서 「{topic}」에 대해 답해 주세요."
    )
    item = _base_item(
        message=body,
        source=source,
        meeting_id=previous["meeting_id"],
        topic=topic,
        turn_index=turn_index,
        max_turns=max_turns,
        meeting_mode=mode,
        turn_interval_sec=int(previous.get("turn_interval_sec") or 0),
    )
    item["previous_item_id"] = previous["id"]
    return item
