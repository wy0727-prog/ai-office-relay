"""제미나이: 단건 즉시 응답, 회의 순환, 키 없음/API 오류 시 안전한 실패."""

from __future__ import annotations

import pytest

from app import gemini_client

from .conftest import GEMINI_TEST_KEY


def _mock_gemini(monkeypatch, *, text="제미나이 답변", calls=None, error=None):
    def _fake(prompt, *, api_key, model, system, timeout, **extra):
        if calls is not None:
            calls.append(
                {
                    "prompt": prompt,
                    "api_key": api_key,
                    "model": model,
                    "system": system,
                    "temperature": extra.get("temperature"),
                }
            )
        if error is not None:
            raise gemini_client.GeminiError(error)
        return text

    monkeypatch.setattr(gemini_client, "generate_text", _fake)


def _send(client, headers, **payload):
    return client.post("/api/muse-chat/send", json=payload, headers=headers)


def _feed(client, headers, meeting_id=None):
    query = f"?meeting_id={meeting_id}" if meeting_id else ""
    return client.get(f"/api/agent-chat/feed{query}", headers=headers).json()["items"]


def _reply(client, headers, item_id, text):
    return client.post(
        "/api/muse-chat/reply", json={"id": item_id, "reply": text}, headers=headers
    )


# ── 단건 ───────────────────────────────────────────────────────────────


def test_single_question_to_gemini_is_answered_by_server(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock_gemini(monkeypatch, text="이번 주는 캠페인 3건 마감입니다.", calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        response = _send(client, headers, message="이번 주 캠페인 요약해 줘", target="gemini")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["item"]["source"] == "gemini"
        assert body["item"]["meeting_id"] is None
        assert body["auto_answered"] is True
        assert body["meeting"] is None

        # BackgroundTasks 가 응답 뒤에 바로 돌아 답변이 저장돼 있다.
        items = _feed(client, headers)
        assert len(items) == 1
        assert items[0]["status"] == "done"
        assert items[0]["reply"] == "이번 주는 캠페인 3건 마감입니다."
        assert items[0]["replied_at"]
        assert client.get("/api/muse-chat/pending", headers=headers).json()["count"] == 0

    assert len(calls) == 1
    assert "이번 주 캠페인 요약해 줘" in calls[0]["prompt"]
    assert calls[0]["api_key"] == GEMINI_TEST_KEY
    assert calls[0]["model"] == "gemini-3.5-flash-lite"
    assert "제미나이" in calls[0]["system"]


def test_single_question_to_pickle_is_not_auto_answered(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock_gemini(monkeypatch, calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(client, headers, message="숨고 견적 상태", target="pickle").json()
        assert body["item"]["source"] == "pickle"
        assert body["auto_answered"] is False
        assert client.get("/api/muse-chat/pending", headers=headers).json()["count"] == 1
    assert calls == []


def test_missing_key_falls_back_without_crashing(make_client, headers):
    with make_client() as client:  # GEMINI_API_KEY 없음
        response = _send(client, headers, message="키 없이 물어보기", target="gemini")
        assert response.status_code == 200
        items = _feed(client, headers)
        assert items[0]["status"] == "done"
        assert "GEMINI_API_KEY" in items[0]["reply"]
        assert client.get("/api/muse-chat/pending", headers=headers).json()["count"] == 0
        health = client.get("/health").json()
        assert health["gemini_configured"] is False


def test_api_error_returns_guidance_not_500(make_client, headers, monkeypatch):
    _mock_gemini(monkeypatch, error="HTTP 429: quota exceeded")
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        response = _send(client, headers, message="할당량 초과", target="gemini")
        assert response.status_code == 200
        items = _feed(client, headers)
        assert items[0]["status"] == "done"
        assert "HTTP 429" in items[0]["reply"]
        # 서버는 계속 살아 있고 다음 요청도 받는다.
        assert _send(client, headers, message="다시", target="gemini").status_code == 200


def test_health_reports_gemini_configuration(make_client):
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        health = client.get("/health").json()
        assert health["gemini_configured"] is True
        assert health["gemini_model"] == "gemini-3.5-flash-lite"
        assert "test-key" not in str(health)  # 키 값은 절대 노출하지 않는다


# ── 회의 순환 ─────────────────────────────────────────────────────────


def test_pickle_gemini_meeting_runs_two_speakers(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock_gemini(monkeypatch, text="제미나이 의견", calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(
            client, headers, message="12월 캠페인 방향", meeting_turns=4, meeting_mode="pickle_gemini"
        ).json()
        assert body["item"]["source"] == "gemini"
        assert body["meeting"]["mode"] == "pickle_gemini"
        assert body["auto_answered"] is True

        meeting_id = body["meeting"]["id"]
        items = _feed(client, headers, meeting_id)
        # 1턴(제미나이)은 즉시 답해지고, 2턴(피클)이 대기로 열린다.
        assert [item["source"] for item in items] == ["gemini", "pickle"]
        assert items[0]["status"] == "done"
        assert items[0]["reply"] == "제미나이 의견"
        assert items[1]["status"] == "pending"
        assert items[1]["turn_index"] == 2
        assert "제미나이 의견" in items[1]["message"]

        # 피클이 2턴을 답하면 3턴은 다시 제미나이 차례 → 서버가 바로 답한다.
        turn2 = _reply(client, headers, items[1]["id"], "피클 의견")
        assert turn2.status_code == 200
        items = _feed(client, headers, meeting_id)
        assert [item["source"] for item in items] == ["gemini", "pickle", "gemini", "pickle"]
        assert items[2]["status"] == "done"
        assert "피클 의견" in calls[-1]["prompt"]  # 직전 발언이 맥락으로 전달됨
        assert items[3]["status"] == "pending"

        end = _reply(client, headers, items[3]["id"], "피클 마지막 의견")
        assert end.json()["meeting_ended"] is True
        assert end.json()["next_item"] is None

    assert len(calls) == 2  # 제미나이 2턴만, 연속 중복 호출 없음


def test_all_mode_rotates_gemini_pickle_muse(make_client, headers, monkeypatch):
    """all 모드: 제미나이·뮤즈 둘 다 서버가 답하고, 피클 차례에서만 대기한다."""
    calls: list[dict] = []
    _mock_gemini(monkeypatch, text="자동 응답", calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(
            client, headers, message="3인 회의", meeting_turns=6, meeting_mode="all"
        ).json()
        meeting_id = body["meeting"]["id"]
        assert body["item"]["source"] == "gemini"

        items = _feed(client, headers, meeting_id)
        assert [item["source"] for item in items] == ["gemini", "pickle"]
        assert items[1]["status"] == "pending"

        # 2턴(피클) → 3턴(메타 뮤즈, 자동) → 4턴(제미나이, 자동) → 5턴(피클)
        _reply(client, headers, items[1]["id"], "피클 의견")
        items = _feed(client, headers, meeting_id)
        assert [item["source"] for item in items] == [
            "gemini",
            "pickle",
            "agent-room",
            "gemini",
            "pickle",
        ]
        assert items[2]["status"] == "done"  # 3턴 뮤즈 자동 응답
        assert items[2]["reply"] == "자동 응답"
        assert items[3]["status"] == "done"  # 4턴 제미나이 자동 응답
        assert items[4]["status"] == "pending"  # 5턴은 피클 몫
        # 뮤즈 호출에는 '뮤즈' 페르소나가, 제미나이 호출에는 '제미나이' 페르소나가 간다.
        # (제미나이 프롬프트에도 '뮤즈는 AI 동료' 설명이 들어가므로 첫 문장으로 가른다.)
        muse_calls = [call for call in calls if call["system"].startswith("너는 '뮤즈'")]
        gemini_calls = [call for call in calls if call["system"].startswith("너는 '제미나이'")]
        assert len(muse_calls) == 1 and len(gemini_calls) == 2
        assert "피클 의견" in muse_calls[0]["prompt"]

        # 5턴 피클 → 6턴(뮤즈, 자동) → 회의 종료(max_turns=6)
        end = _reply(client, headers, items[4]["id"], "피클 5턴")
        assert end.status_code == 200
        items = _feed(client, headers, meeting_id)
        assert len(items) == 6  # max_turns 를 넘겨 생기지 않는다
        assert items[-1]["source"] == "agent-room"
        assert items[-1]["status"] == "done"  # 마지막 턴도 서버가 답해 끝냈다
        assert client.get("/api/muse-chat/pending", headers=headers).json()["count"] == 0

    assert len(calls) == 4  # 제미나이 1·4턴 + 뮤즈 3·6턴


def test_default_mode_keeps_old_muse_pickle_behaviour(client, headers, monkeypatch):
    """meeting_mode 를 안 보내면 예전 그대로 메타 뮤즈가 1턴 (제미나이 호출 없음)."""
    calls: list[dict] = []
    _mock_gemini(monkeypatch, calls=calls)
    body = _send(client, headers, message="기본 회의", meeting_turns=4).json()
    assert body["item"]["source"] == "agent-room"
    assert body["meeting"]["mode"] == "muse_pickle"
    assert body["auto_answered"] is False
    assert calls == []


def test_invalid_meeting_mode_returns_422(client, headers):
    response = _send(client, headers, message="이상한 모드", meeting_turns=4, meeting_mode="solo")
    assert response.status_code == 422


def test_pending_can_be_asked_per_agent_including_gemini(app, client, headers):
    app.state.store.add({"id": "g1", "message": "제미나이 몫", "source": "gemini", "status": "pending"})
    app.state.store.add({"id": "p1", "message": "피클 몫", "source": "pickle", "status": "pending"})

    gemini = client.get("/api/muse-chat/pending?for_agent=gemini", headers=headers).json()
    pickle = client.get("/api/muse-chat/pending?for_agent=pickle", headers=headers).json()
    signal = client.get("/api/muse-chat/signal", headers=headers).json()

    assert [item["id"] for item in gemini["items"]] == ["g1"]
    assert [item["id"] for item in pickle["items"]] == ["p1"]
    assert signal["by_source"]["gemini"] == 1
    assert signal["by_source"]["pickle"] == 1


@pytest.mark.parametrize("mode", ["muse_pickle", "pickle_gemini", "all"])
def test_every_mode_honours_meeting_length(client, headers, monkeypatch, mode):
    _mock_gemini(monkeypatch, text="제미나이")
    body = _send(client, headers, message="길이 확인", meeting_turns=3, meeting_mode=mode).json()
    meeting_id = body["meeting"]["id"]
    items = _feed(client, headers, meeting_id)
    produced = len(items)
    while True:
        pending = [item for item in items if item["status"] == "pending"]
        if not pending:
            break
        _reply(client, headers, pending[0]["id"], f"발언 {produced}")
        items = _feed(client, headers, meeting_id)
        produced = len(items)
    assert produced == 3
    assert all(item["status"] == "done" for item in items)
