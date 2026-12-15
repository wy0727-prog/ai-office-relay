"""State store: persistence, retention, atomic file, meeting guard, ack/replies."""

from __future__ import annotations

import json
import os

import pytest

from app import meeting
from app.store import Store


def _done_item(store: Store, text: str = "끝난 항목") -> dict:
    item = store.add(
        {
            "id": f"item-{text}-{os.urandom(3).hex()}",
            "message": text,
            "source": "web",
            "status": "done",
            "reply": "답변",
            "acked": True,
        }
    )
    return item


def test_state_file_is_valid_json_after_each_write(tmp_path):
    path = tmp_path / "state.json"
    store = Store(str(path), max_items=100)
    store.create_send("상태 저장 확인")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 2
    assert data["stopped_meetings"] == {}
    assert len(data["items"]) == 1
    assert data["items"][0]["message"] == "상태 저장 확인"


def test_state_is_reloaded_by_a_new_store(tmp_path):
    path = tmp_path / "state.json"
    first = Store(str(path))
    created = first.create_send("재시작 후에도 남는다", meeting_turns=4)
    first.reply(created["id"], "첫 답변")

    second = Store(str(path))
    items = second.items()
    assert [item["id"] for item in items] == [item["id"] for item in first.items()]
    assert items[0]["reply"] == "첫 답변"
    assert items[1]["status"] == "pending"


def test_atomic_write_leaves_no_temp_files(tmp_path):
    path = tmp_path / "state.json"
    store = Store(str(path))
    for index in range(5):
        store.create_send(f"항목 {index}")
    leftovers = [name for name in os.listdir(tmp_path) if name.startswith(".ai_office_state")]
    assert leftovers == []


def test_retention_keeps_100_items_and_drops_oldest_answered(tmp_path):
    store = Store(str(tmp_path / "state.json"), max_items=100)
    for index in range(130):
        _done_item(store, f"old-{index:03d}")
    assert len(store.items()) == 100
    kept = {item["message"] for item in store.items()}
    assert "old-000" not in kept
    assert "old-129" in kept


def test_pending_and_unacked_items_are_never_dropped(tmp_path):
    store = Store(str(tmp_path / "state.json"), max_items=3)
    pending = store.create_send("대기 중인 지시")
    unacked = store.add(
        {
            "id": "unacked-1",
            "message": "확인 전 답변",
            "source": "pickle",
            "status": "done",
            "reply": "답",
            "acked": False,
        }
    )
    for index in range(5):
        _done_item(store, f"done-{index}")

    ids = {item["id"] for item in store.items()}
    assert pending["id"] in ids
    assert unacked["id"] in ids
    assert len(store.items()) <= 5


def test_pending_guard_blocks_a_second_open_turn(tmp_path):
    """A pending turn in the same meeting stops any extra turn from being queued."""
    store = Store(str(tmp_path / "state.json"))
    meeting_item = store.create_send("가드 테스트", meeting_turns=4)

    # A forced open turn already waits in this meeting (e.g. a retried send).
    store.add(
        {
            "id": "intruder",
            "message": "[자동 회의 2/4] 가드 테스트",
            "source": "pickle",
            "status": "pending",
            "meeting_id": meeting_item["meeting_id"],
            "turn_index": 2,
            "max_turns": 4,
            "turns_left": 2,
        }
    )

    done_item, follow_up, duplicate = store.reply(meeting_item["id"], "첫 답변")
    assert duplicate is False
    assert done_item["status"] == "done"
    assert follow_up is None  # no third turn while a turn is still open

    open_turns = [
        item
        for item in store.items()
        if item["meeting_id"] == meeting_item["meeting_id"] and item["status"] == "pending"
    ]
    assert [item["turn_index"] for item in open_turns] == [2]


def test_next_source_alternates():
    assert meeting.next_source("web") == "pickle"
    assert meeting.next_source("agent-room") == "pickle"
    assert meeting.next_source("pickle") == "agent-room"


def test_ack_marks_only_known_ids(tmp_path):
    store = Store(str(tmp_path / "state.json"))
    item = store.create_send("ack 대상")
    store.reply(item["id"], "답")
    assert store.ack([item["id"], "nope"]) == 1
    assert store.get(item["id"])["acked"] is True
    assert store.ack([item["id"]]) == 0  # already acked, nothing written


def test_replies_since_and_unacked_filters(tmp_path):
    store = Store(str(tmp_path / "state.json"))
    first = store.create_send("첫 지시")
    store.reply(first["id"], "첫 답")
    second = store.create_send("둘째 지시")
    store.reply(second["id"], "둘째 답")

    unacked = store.replied(unacked_only=True)
    assert [item["reply"] for item in unacked] == ["첫 답", "둘째 답"]

    store.ack([first["id"]])
    assert [item["reply"] for item in store.replied(unacked_only=True)] == ["둘째 답"]
    assert len(store.replied(since="2000-01-01T00:00:00Z")) == 2
    assert store.replied(since="2999-01-01T00:00:00Z") == []


def test_feed_is_chronological_and_read_only(tmp_path):
    store = Store(str(tmp_path / "state.json"))
    first = store.create_send("먼저")
    store.reply(first["id"], "답")
    store.create_send("나중")

    feed = store.feed()
    assert [item["message"] for item in feed] == ["먼저", "나중"]
    assert feed[0]["acked"] is False  # reading the feed never acks


def test_store_tolerates_a_corrupt_state_file(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    store = Store(str(path))
    assert store.items() == []
    store.create_send("복구")
    assert json.loads(path.read_text(encoding="utf-8"))["items"][0]["message"] == "복구"


# ── 무제한 · 종료 · 턴 간격 (store 수준) ────────────────────────────


def test_unlimited_meeting_needs_next_turn_forever(tmp_path):
    store = Store(str(tmp_path / "state.json"))
    item = store.create_send("무제한", meeting_turns=0)
    assert item["max_turns"] == 0
    assert item["turns_left"] == -1
    assert meeting.has_more_turns(item) is True
    assert meeting.is_unlimited(item["max_turns"]) is True

    done, follow_up, _ = store.reply(item["id"], "첫 답")
    assert follow_up is not None
    assert meeting.has_more_turns(follow_up) is True
    assert meeting.is_unlimited(follow_up["max_turns"]) is True


def test_stop_meeting_blocks_the_next_turn_and_persists(tmp_path):
    path = tmp_path / "state.json"
    store = Store(str(path))
    item = store.create_send("멈출 회의", meeting_turns=0)
    result = store.stop_meeting(item["meeting_id"])
    assert result["cancelled_pending"] == 1
    assert result["unlimited"] is True

    late, follow_up, duplicate = store.reply(item["id"], "늦은 답")
    assert duplicate is False
    assert follow_up is None
    assert late["status"] == "done"
    assert late["meeting_stopped"] is True

    # 재시작해도 중지 상태가 남아 다음 턴을 만들지 않는다.
    reloaded = Store(str(path))
    assert reloaded.is_meeting_stopped(item["meeting_id"]) is True
    assert all(entry["meeting_stopped"] for entry in reloaded.items())


def test_stop_unknown_meeting_raises(tmp_path):
    store = Store(str(tmp_path / "state.json"))
    with pytest.raises(KeyError):
        store.stop_meeting("nope")


def test_queue_next_turn_needs_a_waiting_item(tmp_path):
    store = Store(str(tmp_path / "state.json"))
    item = store.create_send("간격", meeting_turns=4, turn_interval_sec=60)
    assert store.queue_next_turn(item["id"]) is None  # 아직 답변 전

    done, follow_up, _ = store.reply(item["id"], "답")
    assert follow_up is None
    assert done["awaiting_next_turn"] is True
    assert done["next_turn_due_at"]

    created = store.queue_next_turn(item["id"])
    assert created is not None
    assert created["turn_index"] == 2
    assert created["turn_interval_sec"] == 60
    assert created["status"] == "pending"
    # 한 번만 만들어진다.
    assert store.queue_next_turn(item["id"]) is None


def test_queue_next_turn_is_dropped_after_stop(tmp_path):
    store = Store(str(tmp_path / "state.json"))
    item = store.create_send("간격", meeting_turns=0, turn_interval_sec=60)
    store.reply(item["id"], "답")
    store.stop_meeting(item["meeting_id"])
    assert store.queue_next_turn(item["id"]) is None
    assert store.pending() == []


def test_seconds_until_reads_the_due_time(tmp_path):
    from app.store import due_at_in, seconds_until

    assert seconds_until(due_at_in(0)) <= 0.1
    assert 55 < seconds_until(due_at_in(60)) <= 60.1
    assert seconds_until(None) == 0.0
    assert seconds_until("not-a-date") == 0.0
