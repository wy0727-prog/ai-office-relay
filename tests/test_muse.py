"""뮤즈 자동 응답: 서버가 뮤즈 자리(source: agent-room / web)를 직접 답한다.

검증 항목
* 단건 지시·회의 차례 모두 뮤즈 페르소나로 즉시 답하고 다음 턴으로 넘긴다.
* 제미나이와 페르소나가 실제로 갈린다(같은 키·같은 모델, 다른 system).
* 피클 차례는 예전처럼 pending 으로 남는다.
* 키 없음 / MUSE_AUTO_REPLY=0 / API 오류에서도 서버가 멈추지 않는다.
* 회의는 max_turns 에서 반드시 끝난다(무한 루프 없음).
* 수동 트리거(/api/muse-chat/auto-answer)가 멈춰 있던 pending 을 닫는다.
"""

from __future__ import annotations

import pytest

from app import gemini_client

from .conftest import GEMINI_TEST_KEY

MUSE_PREFIX = "너는 '뮤즈'"
GEMINI_PREFIX = "너는 '제미나이'"


def _mock(monkeypatch, *, text="뮤즈 답변", calls=None, error=None, by_persona=None):
    """Gemini 호출을 가로채고, 어떤 페르소나로 불렸는지 기록한다."""

    def _fake(prompt, *, api_key, model, system, timeout, **extra):
        who = "muse" if system.startswith(MUSE_PREFIX) else "gemini"
        if calls is not None:
            calls.append(
                {
                    "persona": who,
                    "prompt": prompt,
                    "system": system,
                    "model": model,
                    "api_key": api_key,
                    "temperature": extra.get("temperature"),
                }
            )
        if error is not None:
            raise gemini_client.GeminiError(error)
        if by_persona:
            return by_persona[who]
        return text

    monkeypatch.setattr(gemini_client, "generate_text", _fake)


def _send(client, headers, **payload):
    return client.post("/api/muse-chat/send", json=payload, headers=headers)


def _reply(client, headers, item_id, text):
    return client.post(
        "/api/muse-chat/reply", json={"id": item_id, "reply": text}, headers=headers
    )


def _feed(client, headers, meeting_id=None):
    query = f"?meeting_id={meeting_id}" if meeting_id else ""
    return client.get(f"/api/agent-chat/feed{query}", headers=headers).json()["items"]


def _pending(client, headers, for_agent=None):
    query = f"?for_agent={for_agent}" if for_agent else ""
    return client.get(f"/api/muse-chat/pending{query}", headers=headers).json()


# ── 단건 ───────────────────────────────────────────────────────────────


def test_single_question_to_muse_is_answered_by_server(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, text="고객은 '무료'보다 '내 브랜드만 봐준다'에 반응합니다.", calls=calls)

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        response = _send(client, headers, message="제안 메일 첫 문장 하나만")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["item"]["source"] == "web"
        assert body["auto_answered"] is True
        assert body["meeting"] is None

        items = _feed(client, headers)
        assert len(items) == 1
        assert items[0]["status"] == "done"
        assert items[0]["reply"] == "고객은 '무료'보다 '내 브랜드만 봐준다'에 반응합니다."
        assert items[0]["replied_at"]
        assert _pending(client, headers)["count"] == 0

    assert len(calls) == 1
    assert calls[0]["persona"] == "muse"
    assert calls[0]["api_key"] == GEMINI_TEST_KEY  # 키 값은 응답·로그에 남지 않는다
    assert calls[0]["model"] == "gemini-3.5-flash-lite"
    assert "제안 메일 첫 문장" in calls[0]["prompt"]
    # 크리에이티브 자리라 제미나이(0.4)보다 높은 온도
    assert calls[0]["temperature"] == pytest.approx(0.85)


def test_health_reports_muse_without_leaking_key(make_client):
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        health = client.get("/health").json()
        assert health["muse_configured"] is True
        assert health["muse_auto_reply"] is True
        assert health["version"] == "1.3.0"
        assert GEMINI_TEST_KEY not in str(health)


# ── 역할 분리 ──────────────────────────────────────────────────────────


def test_muse_and_gemini_get_different_personas(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls, by_persona={"muse": "뮤즈 답", "gemini": "제미나이 답"})

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        _send(client, headers, message="같은 질문", target="muse")
        _send(client, headers, message="같은 질문", target="gemini")
        items = _feed(client, headers)

    assert [item["reply"] for item in items] == ["뮤즈 답", "제미나이 답"]
    muse = next(call for call in calls if call["persona"] == "muse")
    gemini = next(call for call in calls if call["persona"] == "gemini")

    assert muse["system"] != gemini["system"]
    # 뮤즈: 기획·카피·고객 심리·발상의 전환 + 자기 자신이 뮤즈라는 정체성
    assert "카피라이팅" in muse["system"]
    assert "발상의 전환" in muse["system"]
    assert "인플루언서를 뜻하지 않는다" in muse["system"]
    assert "제미나이 말투를 따라 하지 않는다" in muse["system"]
    # 제미나이: 실무·숫자 담당 + '뮤즈는 AI 동료'라는 맥락(인플루언서 오해 방지)
    assert "실무·숫자" in gemini["system"]
    assert "AI 동료 메타 뮤즈" in gemini["system"]
    assert "인플루언서가 아니라" in gemini["system"]
    assert "인플루언서 섭외 이야기가 아니라" in gemini["system"]


def test_muse_single_question_carries_recent_room_context(make_client, headers, monkeypatch, app):
    app.state.store.add(
        {
            "id": "old1",
            "message": "어제 지시",
            "source": "pickle",
            "status": "done",
            "reply": "12월 미팅 목표는 10건입니다.",
        }
    )
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        # make_client 는 별도 앱이라, 같은 저장소를 쓰도록 상태 파일을 맞춰 준다.
        client.app.state.store.add(
            {
                "id": "old1",
                "message": "어제 지시",
                "source": "pickle",
                "status": "done",
                "reply": "12월 미팅 목표는 10건입니다.",
            }
        )
        _send(client, headers, message="그 숫자를 고객 심리로 다시 써 봐")
    assert "12월 미팅 목표는 10건입니다." in calls[0]["prompt"]


# ── 회의 순환 ─────────────────────────────────────────────────────────


def test_muse_pickle_meeting_auto_answers_muse_turns(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, text="뮤즈 크리에이티브 의견", calls=calls)

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(client, headers, message="와디즈 인디 브랜드 콜드메일", meeting_turns=4).json()
        assert body["item"]["source"] == "agent-room"
        assert body["auto_answered"] is True

        meeting_id = body["meeting"]["id"]
        items = _feed(client, headers, meeting_id)
        # 1턴(뮤즈)은 즉시 답해지고 2턴(피클)이 대기로 열린다.
        assert [item["source"] for item in items] == ["agent-room", "pickle"]
        assert items[0]["status"] == "done"
        assert items[1]["status"] == "pending"
        assert "뮤즈 크리에이티브 의견" in items[1]["message"]

        # 피클이 2턴을 답하면 3턴은 다시 뮤즈 차례 → 서버가 이어서 답한다.
        assert _reply(client, headers, items[1]["id"], "피클 의견").status_code == 200
        items = _feed(client, headers, meeting_id)
        assert [item["source"] for item in items] == ["agent-room", "pickle", "agent-room", "pickle"]
        assert items[2]["status"] == "done"
        assert "피클 의견" in calls[-1]["prompt"]  # 직전 발언이 맥락으로 전달됨
        assert items[3]["status"] == "pending"

        end = _reply(client, headers, items[3]["id"], "피클 마지막")
        assert end.json()["meeting_ended"] is True
        assert end.json()["next_item"] is None
        assert _pending(client, headers)["count"] == 0

    assert len(calls) == 2
    assert all(call["persona"] == "muse" for call in calls)


def test_muse_turn_mixed_with_gemini_keeps_each_persona(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls, by_persona={"muse": "뮤즈", "gemini": "제미나이"})
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(client, headers, message="3인 회의", meeting_turns=4, meeting_mode="all").json()
        meeting_id = body["meeting"]["id"]
        items = _feed(client, headers, meeting_id)
        assert items[0]["source"] == "gemini"  # 1턴 제미나이(자동)
        assert _reply(client, headers, items[1]["id"], "피클").status_code == 200
        items = _feed(client, headers, meeting_id)
        # 3턴 뮤즈(자동) → 4턴 제미나이(자동) → 종료
        assert [item["source"] for item in items] == ["gemini", "pickle", "agent-room", "gemini"]
        assert items[2]["reply"] == "뮤즈"
        assert items[3]["reply"] == "제미나이"
        assert [call["persona"] for call in calls] == ["gemini", "muse", "gemini"]
        assert _pending(client, headers)["count"] == 0


@pytest.mark.parametrize("turns", [4, 6, 8, 10])
def test_all_mode_meeting_always_terminates_without_loop(
    make_client, headers, monkeypatch, turns
):
    """뮤즈·제미나이가 번갈아 자동 응답해도 max_turns 에서 정확히 끝난다."""
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(
            client, headers, message="긴 회의", meeting_turns=turns, meeting_mode="all"
        ).json()
        meeting_id = body["meeting"]["id"]

        for _ in range(turns + 3):  # 회의가 끝나면 더 돌지 않는다
            pending = [
                item
                for item in _feed(client, headers, meeting_id)
                if item["status"] == "pending"
            ]
            if not pending:
                break
            assert pending[0]["source"] == "pickle"  # 서버 몫은 모두 즉시 답해진다
            _reply(client, headers, pending[0]["id"], "피클 발언")

        items = _feed(client, headers, meeting_id)
        assert len(items) == turns
        assert all(item["status"] == "done" for item in items)
        assert _pending(client, headers)["count"] == 0
        # 자동 응답 횟수도 턴 수를 넘지 않는다(중복 호출 없음)
        assert len(calls) == len([item for item in items if item["source"] != "pickle"])


# ── 실패·비활성 ────────────────────────────────────────────────────────


def test_without_key_muse_turn_stays_pending_for_external_app(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)
    with make_client() as client:  # GEMINI_API_KEY 없음
        body = _send(client, headers, message="키 없이 뮤즈에게").json()
        assert body["auto_answered"] is False
        assert _pending(client, headers)["count"] == 1
        assert client.get("/health").json()["muse_configured"] is False
    assert calls == []


def test_muse_auto_reply_can_be_turned_off(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY, muse_auto_reply=False) as client:
        body = _send(client, headers, message="외부 뮤즈 앱에 맡기기").json()
        assert body["auto_answered"] is False
        pending = _pending(client, headers, for_agent="muse")
        assert [item["source"] for item in pending["items"]] == ["web"]
        health = client.get("/health").json()
        assert health["muse_configured"] is True
        assert health["muse_auto_reply"] is False
    assert calls == []


def test_muse_api_error_returns_guidance_not_500(make_client, headers, monkeypatch):
    _mock(monkeypatch, error="HTTP 429: quota exceeded")
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        response = _send(client, headers, message="할당량 초과")
        assert response.status_code == 200
        items = _feed(client, headers)
        assert items[0]["status"] == "done"  # 대기로 남겨 회의를 막지 않는다
        assert "HTTP 429" in items[0]["reply"]
        assert "뮤즈" in items[0]["reply"]
        # 서버는 살아 있고 다음 요청도 받는다.
        assert _send(client, headers, message="다시").status_code == 200


# ── 수동 트리거(배포 전 멈춰 있던 pending 정리) ───────────────────────


def _stale(mid=None, turn=1, max_turns=1, source="agent-room", **extra):
    item = {
        "id": extra.pop("id", f"stale-{source}-{turn}"),
        "message": extra.pop("message", "[자동 회의 1/4] 멈춰 있던 회의"),
        "source": source,
        "status": "pending",
        "meeting_id": mid,
        "turn_index": turn,
        "max_turns": max_turns,
        "created_at": "2026-12-13T22:33:19.958Z",
    }
    item.update(extra)
    return item


def test_auto_answer_endpoint_closes_stale_muse_pending(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, text="늦게라도 뮤즈가 답합니다", calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        store = client.app.state.store
        store.add(_stale("m1", turn=3, max_turns=4, id="stale-m1-3"))
        store.add(_stale("m2", turn=3, max_turns=4, id="stale-m2-3"))
        store.add(_stale(None, source="web", message="뮤즈는 왜 대답 안하니ㅡ"))
        store.add(_stale(None, source="pickle", message="피클 몫"))

        response = client.post("/api/muse-chat/auto-answer", json={}, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["answered_count"] == 3
        assert body["remaining_auto_pending"] == 0
        assert {entry["persona"] for entry in body["answered"]} == {"muse"}
        assert all(entry["ok"] for entry in body["answered"])

        pending = _pending(client, headers)
        # 피클 몫(기존 1건 + 회의가 한 턴 나아가며 생긴 피클 턴 2건)은 그대로 남는다.
        assert [item["source"] for item in pending["items"]] == ["pickle"] * 3
        done = [item for item in _feed(client, headers) if item["status"] == "done"]
        assert {item["reply"] for item in done} == {"늦게라도 뮤즈가 답합니다"}

    assert len(calls) == 3


def test_auto_answer_endpoint_accepts_specific_ids(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        store = client.app.state.store
        store.add(_stale(None, source="web", id="only-me"))
        store.add(_stale(None, source="web", id="leave-me"))

        body = client.post(
            "/api/muse-chat/auto-answer", json={"ids": ["only-me"]}, headers=headers
        ).json()
        assert [entry["id"] for entry in body["answered"]] == ["only-me"]
        pending_ids = [item["id"] for item in _pending(client, headers)["items"]]
        assert pending_ids == ["leave-me"]
    assert len(calls) == 1


def test_auto_answer_endpoint_requires_api_key(client):
    assert client.post("/api/muse-chat/auto-answer", json={}).status_code == 401


def test_auto_answer_endpoint_is_noop_when_nothing_pending(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = client.post("/api/muse-chat/auto-answer", json={}, headers=headers).json()
        assert body["answered"] == []
        assert body["remaining_auto_pending"] == 0
    assert calls == []
