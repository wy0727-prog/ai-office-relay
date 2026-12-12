"""Dashboard side: replies list, ack flow and the read-only feed."""

from __future__ import annotations


def _answer(client, headers, item_id, text):
    return client.post(
        "/api/muse-chat/reply", json={"id": item_id, "reply": text}, headers=headers
    )


def test_replies_list_and_ack_flow(client, headers):
    sent = client.post(
        "/api/muse-chat/send", json={"message": "답장 흐름 확인"}, headers=headers
    ).json()["item"]
    _answer(client, headers, sent["id"], "확인했습니다")

    unacked = client.get("/api/muse-chat/replies?unacked_only=true", headers=headers).json()
    assert unacked["count"] == 1
    assert unacked["items"][0]["reply"] == "확인했습니다"

    ack = client.post("/api/muse-chat/ack", json={"ids": [sent["id"]]}, headers=headers)
    assert ack.status_code == 200
    assert ack.json()["acked"] == 1

    assert (
        client.get("/api/muse-chat/replies?unacked_only=true", headers=headers).json()["count"]
        == 0
    )
    all_replies = client.get("/api/muse-chat/replies", headers=headers).json()
    assert all_replies["count"] == 1
    assert all_replies["items"][0]["acked"] is True


def test_ack_accepts_single_id(client, headers):
    sent = client.post("/api/muse-chat/send", json={"message": "단건 ack"}, headers=headers).json()
    _answer(client, headers, sent["item"]["id"], "답")
    response = client.post(
        "/api/muse-chat/ack", json={"id": sent["item"]["id"]}, headers=headers
    )
    assert response.json()["acked"] == 1


def test_ack_without_id_returns_422(client, headers):
    assert client.post("/api/muse-chat/ack", json={}, headers=headers).status_code == 422


def test_feed_lists_pending_and_done_in_time_order(client, headers):
    first = client.post(
        "/api/muse-chat/send", json={"message": "첫 번째"}, headers=headers
    ).json()["item"]
    _answer(client, headers, first["id"], "첫 답변")
    client.post("/api/muse-chat/send", json={"message": "두 번째"}, headers=headers)

    feed = client.get("/api/agent-chat/feed", headers=headers).json()
    assert feed["read_only"] is True
    assert [item["message"] for item in feed["items"]] == ["첫 번째", "두 번째"]
    assert feed["items"][0]["status"] == "done"
    assert feed["items"][1]["status"] == "pending"


def test_feed_never_acks(client, headers):
    sent = client.post("/api/muse-chat/send", json={"message": "ack 없음"}, headers=headers).json()
    _answer(client, headers, sent["item"]["id"], "답")
    client.get("/api/agent-chat/feed", headers=headers)
    assert client.get("/api/muse-chat/replies", headers=headers).json()["items"][0]["acked"] is False


def test_feed_can_be_limited_and_filtered_by_meeting(client, headers):
    meeting = client.post(
        "/api/muse-chat/send", json={"message": "회의만", "meeting_turns": 4}, headers=headers
    ).json()
    client.post("/api/muse-chat/send", json={"message": "단발"}, headers=headers)

    meeting_id = meeting["meeting"]["id"]
    filtered = client.get(
        f"/api/agent-chat/feed?meeting_id={meeting_id}", headers=headers
    ).json()
    assert filtered["count"] == 1
    assert filtered["items"][0]["meeting_id"] == meeting_id

    limited = client.get("/api/agent-chat/feed?limit=1", headers=headers).json()
    assert limited["count"] == 1
    assert limited["items"][0]["message"] == "단발"
