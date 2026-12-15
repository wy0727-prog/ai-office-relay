"""무제한 회의(∞) · 수동 종료(stop) · 턴 간격(turn_interval_sec).

* `meeting_turns=0` → 수동 종료 전까지 계속 다음 턴이 생긴다(헤더 1/∞).
* `POST /api/muse-chat/meetings/{id}/stop` → 대기 중 턴 정리 + 예약된 다음 턴 취소.
* `turn_interval_sec` → 답변은 바로 저장하되 다음 턴은 그 시간 뒤에 만든다.
"""

from __future__ import annotations

import time

import pytest

from app import main as main_module


def _send(client, headers, **payload):
    return client.post("/api/muse-chat/send", json=payload, headers=headers)


def _reply(client, headers, item_id, text):
    return client.post(
        "/api/muse-chat/reply", json={"id": item_id, "reply": text}, headers=headers
    )


def _pending_count(client, headers):
    return client.get("/api/muse-chat/pending", headers=headers).json()["count"]


def _stop(client, headers, meeting_id):
    return client.post(f"/api/muse-chat/meetings/{meeting_id}/stop", headers=headers)


def _wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    return None


# ── 무제한 회의 ───────────────────────────────────────────────────────


def test_unlimited_meeting_uses_infinity_header(client, headers):
    body = _send(client, headers, message="끝없이 돌릴 회의", meeting_turns=0).json()
    item = body["item"]
    assert item["meeting_id"]
    assert item["max_turns"] == 0
    assert item["turns_left"] == -1
    assert item["meeting_stopped"] is False
    assert item["message"].startswith("[자동 회의 1/∞] 끝없이 돌릴 회의")
    assert body["meeting"] == {
        "id": item["meeting_id"],
        "topic": "끝없이 돌릴 회의",
        "max_turns": 0,
        "unlimited": True,
        "turn_index": 1,
        "turns_left": -1,
        "mode": "muse_pickle",
        "turn_interval_sec": 0,
        "stopped": False,
    }


def test_unlimited_meeting_never_stops_on_its_own(client, headers):
    """예전 상한(10턴)을 넘겨도 계속 다음 턴이 생긴다."""
    turn = _send(client, headers, message="무제한", meeting_turns=0).json()["item"]
    for turn_no in range(1, 15):
        data = _reply(client, headers, turn["id"], f"{turn_no}번째 발언").json()
        assert data["meeting_ended"] is False
        nxt = data["next_item"]
        assert nxt is not None, f"{turn_no}턴 뒤 다음 턴이 없다"
        assert nxt["turn_index"] == turn_no + 1
        assert nxt["max_turns"] == 0
        assert nxt["turns_left"] == -1
        assert nxt["message"].startswith(f"[자동 회의 {turn_no + 1}/∞]")
        assert f"{turn_no}번째 발언" in nxt["message"]
        turn = nxt

    assert _pending_count(client, headers) == 1


# ── 수동 종료 ─────────────────────────────────────────────────────────


def test_stop_ends_unlimited_meeting_and_clears_pending(client, headers):
    body = _send(client, headers, message="중간에 멈출 회의", meeting_turns=0).json()
    meeting_id = body["meeting"]["id"]
    turn = body["item"]
    assert _pending_count(client, headers) == 1

    data = _stop(client, headers, meeting_id).json()
    assert data["ok"] is True
    assert data["meeting_id"] == meeting_id
    assert data["meeting_ended"] is True
    assert data["unlimited"] is True
    assert data["cancelled_pending"] == 1
    assert data["already_stopped"] is False
    assert data["stopped_at"]

    assert _pending_count(client, headers) == 0
    feed = client.get("/api/agent-chat/feed", headers=headers).json()
    assert feed["count"] == 1
    assert feed["items"][0]["status"] == "stopped"
    assert feed["items"][0]["meeting_stopped"] is True

    # 멈춘 뒤에 늦게 도착한 답변은 저장만 되고 다음 턴을 만들지 않는다.
    late = _reply(client, headers, turn["id"], "늦게 도착한 발언")
    assert late.status_code == 200
    late_body = late.json()
    assert late_body["next_item"] is None
    assert late_body["meeting_ended"] is True
    assert _pending_count(client, headers) == 0
    assert client.get("/api/agent-chat/feed", headers=headers).json()["count"] == 1


def test_stop_keeps_earlier_answers(client, headers):
    body = _send(client, headers, message="두 턴 하고 멈춤", meeting_turns=6).json()
    meeting_id = body["meeting"]["id"]
    first = body["item"]
    second = _reply(client, headers, first["id"], "첫 발언").json()["next_item"]

    data = _stop(client, headers, meeting_id).json()
    assert data["turns_completed"] == 1
    assert data["cancelled_pending"] == 1

    items = client.get(
        f"/api/agent-chat/feed?meeting_id={meeting_id}", headers=headers
    ).json()["items"]
    assert [item["status"] for item in items] == ["done", "stopped"]
    assert items[0]["reply"] == "첫 발언"
    assert items[1]["turn_index"] == second["turn_index"]


def test_stop_is_idempotent(client, headers):
    meeting_id = _send(client, headers, message="두 번 멈춤", meeting_turns=0).json()["meeting"][
        "id"
    ]
    first = _stop(client, headers, meeting_id).json()
    second = _stop(client, headers, meeting_id)
    assert second.status_code == 200
    body = second.json()
    assert body["already_stopped"] is True
    assert body["cancelled_pending"] == 0
    assert body["stopped_at"] == first["stopped_at"]


def test_stop_after_natural_end_reports_ended(client, headers):
    body = _send(client, headers, message="이미 끝난 회의", meeting_turns=2).json()
    meeting_id = body["meeting"]["id"]
    second = _reply(client, headers, body["item"]["id"], "첫 발언").json()["next_item"]
    end = _reply(client, headers, second["id"], "마지막 발언").json()
    assert end["meeting_ended"] is True

    data = _stop(client, headers, meeting_id).json()
    assert data["meeting_ended"] is True
    assert data["cancelled_pending"] == 0
    assert data["turns_completed"] == 2


def test_stop_unknown_meeting_returns_404(client, headers):
    response = _stop(client, headers, "no-such-meeting")
    assert response.status_code == 404
    assert response.json()["ok"] is False


def test_stop_requires_auth(client):
    response = client.post("/api/muse-chat/meetings/whatever/stop")
    assert response.status_code == 401


# ── 턴 간격 ──────────────────────────────────────────────────────────


def test_turn_interval_is_saved_on_meeting(client, headers):
    body = _send(client, headers, message="3분 간격 회의", meeting_turns=6, turn_interval_sec=180).json()
    assert body["item"]["turn_interval_sec"] == 180
    assert body["meeting"]["turn_interval_sec"] == 180


@pytest.mark.parametrize("interval", [0, 60, 180, 300, 600])
def test_turn_interval_allowed_values(client, headers, interval):
    assert _send(client, headers, message="허용 간격", meeting_turns=4, turn_interval_sec=interval).status_code == 200


@pytest.mark.parametrize("interval", [30, 90, 601, -60])
def test_turn_interval_out_of_list_returns_422(client, headers, interval):
    assert _send(client, headers, message="범위 밖 간격", meeting_turns=4, turn_interval_sec=interval).status_code == 422


def test_immediate_mode_queues_next_turn_at_once(client, headers):
    body = _send(client, headers, message="즉각 회의", meeting_turns=4, turn_interval_sec=0).json()
    data = _reply(client, headers, body["item"]["id"], "첫 발언").json()
    assert data["next_item"] is not None
    assert data["next_turn_scheduled"] is None
    assert data["meeting_ended"] is False
    assert data["item"]["awaiting_next_turn"] is False


def test_interval_defers_next_turn_until_due(client, headers, monkeypatch):
    monkeypatch.setattr(main_module, "schedule_delay", lambda item: 0.05)

    body = _send(
        client, headers, message="1분 간격", meeting_turns=6, turn_interval_sec=60
    ).json()
    meeting_id = body["meeting"]["id"]
    data = _reply(client, headers, body["item"]["id"], "첫 발언").json()

    # 답변은 즉시 저장되지만 다음 턴은 아직 없다.
    assert data["next_item"] is None
    assert data["meeting_ended"] is False
    assert data["turn_interval_sec"] == 60
    assert data["next_turn_scheduled"]["in_sec"] == 60
    assert data["next_turn_scheduled"]["due_at"]
    assert data["item"]["awaiting_next_turn"] is True
    assert _pending_count(client, headers) == 0

    def next_turn():
        items = client.get(
            f"/api/agent-chat/feed?meeting_id={meeting_id}", headers=headers
        ).json()["items"]
        return items[1] if len(items) > 1 else None

    follow_up = _wait_for(next_turn)
    assert follow_up is not None, "간격이 지나도 다음 턴이 생기지 않았다"
    assert follow_up["turn_index"] == 2
    assert follow_up["turn_interval_sec"] == 60
    assert follow_up["status"] == "pending"
    assert "첫 발언" in follow_up["message"]

    # 다음 턴에도 같은 간격이 이어진다.
    second = _reply(client, headers, follow_up["id"], "둘째 발언").json()
    assert second["next_item"] is None
    assert second["next_turn_scheduled"]["in_sec"] == 60


def test_stop_cancels_the_scheduled_next_turn(client, headers, monkeypatch):
    monkeypatch.setattr(main_module, "schedule_delay", lambda item: 0.4)

    body = _send(
        client, headers, message="멈추면 예약도 취소", meeting_turns=0, turn_interval_sec=300
    ).json()
    meeting_id = body["meeting"]["id"]
    data = _reply(client, headers, body["item"]["id"], "첫 발언").json()
    assert data["item"]["awaiting_next_turn"] is True
    assert len(client.app.state.scheduler.pending(meeting_id)) == 1

    stopped = _stop(client, headers, meeting_id).json()
    assert stopped["cancelled_scheduled"] == 1
    assert client.app.state.scheduler.pending(meeting_id) == []

    time.sleep(0.6)  # 예약 시각이 지나도 아무 일도 일어나지 않아야 한다
    items = client.get(
        f"/api/agent-chat/feed?meeting_id={meeting_id}", headers=headers
    ).json()["items"]
    assert len(items) == 1
    assert items[0]["status"] == "done"
    assert items[0]["awaiting_next_turn"] is False
    assert _pending_count(client, headers) == 0


def test_interval_meeting_ends_at_last_turn_without_scheduling(client, headers, monkeypatch):
    monkeypatch.setattr(main_module, "schedule_delay", lambda item: 0.05)
    body = _send(client, headers, message="2턴 간격", meeting_turns=2, turn_interval_sec=60).json()
    first = _reply(client, headers, body["item"]["id"], "첫 발언").json()
    assert first["next_turn_scheduled"] is not None

    follow_up = _wait_for(
        lambda: [
            item
            for item in client.get(
                f"/api/agent-chat/feed?meeting_id={body['meeting']['id']}", headers=headers
            ).json()["items"]
            if item["turn_index"] == 2
        ]
    )
    assert follow_up
    last = _reply(client, headers, follow_up[0]["id"], "마지막 발언").json()
    assert last["meeting_ended"] is True
    assert last["next_item"] is None
    assert last["next_turn_scheduled"] is None
