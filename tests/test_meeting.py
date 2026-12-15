"""Automatic meeting: first turn, alternation, quoting, termination and loop guards."""

from __future__ import annotations

import pytest


def _send(client, headers, **payload):
    response = client.post("/api/muse-chat/send", json=payload, headers=headers)
    return response


def test_single_question_defaults_to_muse(client, headers):
    response = _send(client, headers, message="이번 주 캠페인 요약해 줘")
    assert response.status_code == 200
    body = response.json()
    item = body["item"]
    assert item["source"] == "web"
    assert item["status"] == "pending"
    assert item["meeting_id"] is None
    assert item["max_turns"] == 1
    assert item["turns_left"] == 0
    assert body["meeting"] is None
    assert item["message"] == "이번 주 캠페인 요약해 줘"


def test_single_question_to_pickle(client, headers):
    response = _send(client, headers, message="숨고 견적 상태 알려 줘", target="pickle")
    assert response.status_code == 200
    assert response.json()["item"]["source"] == "pickle"


def test_meeting_first_turn_is_agent_room(client, headers):
    body = _send(client, headers, message="체험단 캠페인 방향", meeting_turns=4).json()
    item = body["item"]
    assert item["source"] == "agent-room"
    assert item["meeting_id"]
    assert item["turn_index"] == 1
    assert item["max_turns"] == 4
    assert item["turns_left"] == 3
    assert item["topic"] == "체험단 캠페인 방향"
    assert item["message"].startswith("[자동 회의 1/4] 체험단 캠페인 방향")
    assert body["meeting"] == {
        "id": item["meeting_id"],
        "topic": "체험단 캠페인 방향",
        "max_turns": 4,
        "unlimited": False,
        "turn_index": 1,
        "turns_left": 3,
        "mode": "muse_pickle",
        "turn_interval_sec": 0,
        "stopped": False,
    }


def test_meeting_uses_explicit_topic_in_header(client, headers):
    body = _send(
        client,
        headers,
        message="wiska 신제품 3종을 어떻게 알릴지 구체적으로 논의해 줘",
        topic="wiska 신제품 런칭",
        meeting_turns=6,
    ).json()
    item = body["item"]
    assert item["topic"] == "wiska 신제품 런칭"
    assert item["message"].startswith("[자동 회의 1/6] wiska 신제품 런칭")
    assert "구체적으로 논의" in item["message"]


def test_four_turn_meeting_runs_to_completion(client, headers):
    body = _send(client, headers, message="리뷰플레이스 12월 캠페인 전략", meeting_turns=4).json()
    turn = body["item"]
    seen_sources = [turn["source"]]
    previous_replies = []

    for expected_turn in range(1, 5):
        reply_text = f"{expected_turn}번째 발언"
        response = client.post(
            "/api/muse-chat/reply",
            json={"id": turn["id"], "reply": reply_text},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        data = response.json()

        assert data["item"]["status"] == "done"
        assert data["item"]["reply"] == reply_text
        assert data["duplicate"] is False

        if expected_turn < 4:
            nxt = data["next_item"]
            assert nxt is not None
            assert nxt["status"] == "pending"
            assert nxt["meeting_id"] == body["meeting"]["id"]
            assert nxt["turn_index"] == expected_turn + 1
            assert nxt["turns_left"] == 4 - (expected_turn + 1)
            assert nxt["message"].startswith(f"[자동 회의 {expected_turn + 1}/4]")
            # The previous answer travels with the next turn for context.
            assert reply_text in nxt["message"]
            assert "직전 발언" in nxt["message"]
            previous_replies.append(reply_text)
            seen_sources.append(nxt["source"])
            turn = nxt
        else:
            assert data["next_item"] is None
            assert data["meeting_ended"] is True

    assert seen_sources == ["agent-room", "pickle", "agent-room", "pickle"]

    feed = client.get("/api/agent-chat/feed", headers=headers).json()
    assert feed["count"] == 4  # one item per turn; the answer rides on the same item
    assert [item["source"] for item in feed["items"]] == seen_sources
    assert all(item["status"] == "done" and item["reply"] for item in feed["items"])
    assert client.get("/api/muse-chat/pending", headers=headers).json()["count"] == 0


@pytest.mark.parametrize("max_turns", [2, 6, 8, 10])
def test_meeting_length_matches_choice(client, headers, max_turns):
    body = _send(client, headers, message="긴 회의", meeting_turns=max_turns).json()
    assert body["item"]["max_turns"] == max_turns
    turn = body["item"]
    produced = 1
    while True:
        data = client.post(
            "/api/muse-chat/reply",
            json={"id": turn["id"], "reply": f"발언 {produced}"},
            headers=headers,
        ).json()
        if data["next_item"] is None:
            break
        produced += 1
        turn = data["next_item"]
    assert produced == max_turns


@pytest.mark.parametrize("bad", [-1, -10, 51, 99])
def test_meeting_turns_out_of_range_returns_422(client, headers, bad):
    response = _send(client, headers, message="범위 밖", meeting_turns=bad)
    assert response.status_code == 422


def test_meeting_turns_lower_bound_is_accepted(client, headers):
    assert _send(client, headers, message="1턴", meeting_turns=1).status_code == 200
    assert _send(client, headers, message="0턴=무제한", meeting_turns=0).status_code == 200
    assert _send(client, headers, message="10턴", meeting_turns=10).status_code == 200
    assert _send(client, headers, message="20턴", meeting_turns=20).status_code == 200
    assert _send(client, headers, message="50턴", meeting_turns=50).status_code == 200


def test_duplicate_reply_is_blocked_and_adds_no_turn(client, headers):
    body = _send(client, headers, message="중복 방지", meeting_turns=4).json()
    first_id = body["item"]["id"]

    first = client.post(
        "/api/muse-chat/reply", json={"id": first_id, "reply": "첫 답변"}, headers=headers
    )
    assert first.status_code == 200
    count_after_first = client.get("/api/agent-chat/feed", headers=headers).json()["count"]

    second = client.post(
        "/api/muse-chat/reply", json={"id": first_id, "reply": "두 번째 답변"}, headers=headers
    )
    assert second.status_code == 409
    assert second.json()["duplicate"] is True
    assert second.json()["item"]["reply"] == "첫 답변"

    count_after_second = client.get("/api/agent-chat/feed", headers=headers).json()["count"]
    assert count_after_second == count_after_first

    pending = client.get("/api/muse-chat/pending", headers=headers).json()["items"]
    assert len(pending) == 1  # only turn 2, never a duplicate of it


def test_reply_to_unknown_item_returns_404(client, headers):
    response = client.post(
        "/api/muse-chat/reply", json={"id": "does-not-exist", "reply": "x"}, headers=headers
    )
    assert response.status_code == 404
    assert response.json()["ok"] is False


def test_pending_is_filtered_per_agent(client, headers):
    _send(client, headers, message="뮤즈 몫", meeting_turns=4)
    _send(client, headers, message="피클 몫", target="pickle")

    muse = client.get("/api/muse-chat/pending?for_agent=muse", headers=headers).json()
    pickle = client.get("/api/muse-chat/pending?for_agent=pickle", headers=headers).json()
    everything = client.get("/api/muse-chat/pending", headers=headers).json()

    assert everything["count"] == 2
    assert [item["source"] for item in muse["items"]] == ["agent-room"]
    assert [item["source"] for item in pickle["items"]] == ["pickle"]


def test_signal_counts_by_source(client, headers):
    _send(client, headers, message="신호 1", meeting_turns=4)
    _send(client, headers, message="신호 2", target="pickle")
    body = client.get("/api/muse-chat/signal", headers=headers).json()
    assert body["has_pending"] is True
    assert body["pending_count"] == 2
    assert body["by_source"] == {"web": 0, "agent-room": 1, "pickle": 1, "gemini": 0}


@pytest.mark.parametrize("message", ["", "   "])
def test_empty_message_returns_422(client, headers, message):
    assert _send(client, headers, message=message).status_code == 422


def test_message_length_limit(client, headers):
    assert _send(client, headers, message="가" * 4001).status_code == 422


def test_reply_requires_text(client, headers):
    body = _send(client, headers, message="빈 답변").json()
    response = client.post(
        "/api/muse-chat/reply", json={"id": body["item"]["id"], "reply": ""}, headers=headers
    )
    assert response.status_code == 422
