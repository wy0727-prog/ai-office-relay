"""Automatic meeting rules: who speaks next, and the body passed between turns.

A meeting is a chain of items that share one `meeting_id`. Turn 1 is created by
the dashboard and always starts in the agent room (메타 뮤즈). Each reply to a
pending turn queues exactly one next turn:

    agent-room / web (메타 뮤즈) → pickle (피클 AI) → agent-room → pickle → …

The chain stops when `turn_index` reaches `max_turns`, so the number of turns a
meeting can ever produce is bounded by `max_turns` (1–10).
"""

from __future__ import annotations

import re
import uuid

from .util import now_iso, new_id

MUSE_SOURCES = ("web", "agent-room")
AGENT_SOURCES: dict[str, tuple[str, ...]] = {"muse": MUSE_SOURCES, "pickle": ("pickle",)}
SPEAKER = {"web": "메타 뮤즈", "agent-room": "메타 뮤즈", "pickle": "피클 AI"}


def header(turn_index: int, max_turns: int, topic: str) -> str:
    return f"[자동 회의 {turn_index}/{max_turns}] {topic}"


HEADER_RE = re.compile(r"^\[자동 회의 (\d+)/(\d+)\]\s*(.*)$", re.DOTALL | re.MULTILINE)


def _base_item(
    *,
    message: str,
    source: str,
    meeting_id: str | None,
    topic: str | None,
    turn_index: int,
    max_turns: int,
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
        "turns_left": max(0, max_turns - turn_index),
    }


def first_turn(
    *,
    message: str,
    target: str = "muse",
    meeting_turns: int = 1,
    topic: str | None = None,
) -> dict:
    """Build the item created by `/api/muse-chat/send`."""
    text = (message or "").strip()
    if not text:
        raise ValueError("message is empty")
    meeting_turns = int(meeting_turns)

    if meeting_turns >= 2:
        agenda = (topic or text).strip()
        meeting_id = uuid.uuid4().hex[:10]
        body = header(1, meeting_turns, agenda)
        if agenda != text:
            body = f"{body}\n\n{text}"
        return _base_item(
            message=body,
            source="agent-room",
            meeting_id=meeting_id,
            topic=agenda,
            turn_index=1,
            max_turns=meeting_turns,
        )

    source = "muse" if target == "muse" else target
    source = "web" if source == "muse" else "pickle"
    return _base_item(
        message=text,
        source=source,
        meeting_id=None,
        topic=None,
        turn_index=1,
        max_turns=1,
    )


def next_source(source: str) -> str:
    """The agent that answers after `source` inside a meeting."""
    return "pickle" if source in MUSE_SOURCES else "agent-room"


def needs_next_turn(item: dict) -> bool:
    """True only for a meeting item that still has turns left."""
    if not item.get("meeting_id"):
        return False
    max_turns = int(item.get("max_turns") or 1)
    turn_index = int(item.get("turn_index") or 1)
    return max_turns >= 2 and turn_index < max_turns


def next_turn(previous: dict, previous_reply: str) -> dict:
    """The single follow-up item queued when `previous` is answered."""
    turn_index = int(previous["turn_index"]) + 1
    max_turns = int(previous["max_turns"])
    topic = previous.get("topic") or ""
    source = next_source(previous["source"])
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
    )
    item["previous_item_id"] = previous["id"]
    return item
