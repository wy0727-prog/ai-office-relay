"""실시간 핑퐁(`gemini_muse`) 모드와 팀장 중간 피드백 주입(`/inject`).

검증 항목
* `gemini_muse`: 피클 차례 없이 제미나이 ↔ 뮤즈만 번갈아 자동 생성된다.
* 무제한·즉각에서도 한 번의 자동응답 체인은 상한(GEMINI_MUSE_MAX_CHAIN)에서 끊기고,
  안전 간격(핑퐁 일시정지) 뒤 다음 체인으로 이어진다(무한 재귀·API 폭주 방지).
* `turn_interval_sec` 는 핑퐁에서도 그대로 존중된다(서버가 그 간격 뒤에 다음 턴 생성).
* `/inject`: `X-API-Key` 전용, 404/409, 턴 수를 올리지 않는 `injected` 항목,
  현재 pending 이 있으면 중복 생성 없음, 쉬고 있으면 다음 제미나이 턴을 깨운다,
  피드백이 다음 프롬프트 맥락에 최우선 블록으로 들어간다.
* `/signal` 이 피클 5분 점검용으로 돌고 있는 핑퐁 회의를 알려 준다.
* 업무·영업 베이스가 제미나이·뮤즈 시스템 프롬프트에 함께 들어가고, 사생활은 없다.
"""

from __future__ import annotations

import time

import pytest

from app import gemini_client, main as main_module
from app.security import make_session_token

from .conftest import GEMINI_TEST_KEY

MUSE_PREFIX = "너는 '뮤즈'"


def _mock(monkeypatch, *, text="자동 응답", calls=None, by_persona=None, error=None):
    def _fake(prompt, *, api_key, model, system, timeout, **extra):
        who = "muse" if system.startswith(MUSE_PREFIX) else "gemini"
        if calls is not None:
            calls.append({"persona": who, "prompt": prompt, "system": system})

        if error is not None:
            raise gemini_client.GeminiError(error)
        if by_persona:
            return by_persona[who]
        return text

    monkeypatch.setattr(gemini_client, "generate_text", _fake)


def _send(client, headers, **payload):
    return client.post("/api/muse-chat/send", json=payload, headers=headers)


def _inject(client, headers, meeting_id, feedback, **extra):
    return client.post(
        f"/api/muse-chat/meetings/{meeting_id}/inject",
        json={"feedback": feedback, **extra},
        headers=headers,
    )


def _stop(client, headers, meeting_id):
    return client.post(f"/api/muse-chat/meetings/{meeting_id}/stop", headers=headers)


def _feed(client, headers, meeting_id):
    return client.get(
        f"/api/agent-chat/feed?meeting_id={meeting_id}", headers=headers
    ).json()["items"]


def _pending(client, headers, for_agent=None):
    query = f"?for_agent={for_agent}" if for_agent else ""
    return client.get(f"/api/muse-chat/pending{query}", headers=headers).json()


def _wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    return None


def _seed(store, meeting_id, turn, source, *, reply="", status="done", max_turns=4):
    """배포·재시작으로 멈춰 있던 회의를 흉내 낸다(과거 시각으로 넣는다)."""
    created = f"2026-12-15T14:{turn:02d}:00.000Z"
    store.add(
        {
            "id": f"{meeting_id}-t{turn}",
            "message": f"[자동 회의 {turn}/∞] 신규매출 브레인스토밍",
            "source": source,
            "status": status,
            "reply": reply,
            "created_at": created,
            "replied_at": created if status == "done" else None,
            "meeting_id": meeting_id,
            "topic": "신규매출 브레인스토밍",
            "turn_index": turn,
            "max_turns": max_turns,
            "meeting_mode": "gemini_muse",
        }
    )


# ── 모드 순서·종료 ─────────────────────────────────────────────────────


def test_pingpong_mode_alternates_gemini_and_muse_without_pickle(
    make_client, headers, monkeypatch
):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls, by_persona={"gemini": "제미나이 발언", "muse": "뮤즈 발언"})

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(
            client,
            headers,
            message="12월 신규매출 브레인스토밍",
            meeting_turns=4,
            meeting_mode="gemini_muse",
        ).json()
        assert body["meeting"]["mode"] == "gemini_muse"
        assert body["meeting"]["turn_interval_sec"] == 0
        meeting_id = body["meeting"]["id"]

        items = _feed(client, headers, meeting_id)
        assert [item["source"] for item in items] == [
            "gemini",
            "agent-room",
            "gemini",
            "agent-room",
        ]
        assert [item["reply"] for item in items] == [
            "제미나이 발언",
            "뮤즈 발언",
            "제미나이 발언",
            "뮤즈 발언",
        ]
        assert all(item["status"] == "done" for item in items)  # 피클 대기 없이 끝까지
        assert "pickle" not in {item["source"] for item in items}
        assert _pending(client, headers)["count"] == 0

    assert [call["persona"] for call in calls] == ["gemini", "muse", "gemini", "muse"]


@pytest.mark.parametrize("turns", [4, 6, 8, 10])
def test_finite_pingpong_meeting_ends_exactly_at_max_turns(
    make_client, headers, monkeypatch, turns
):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(
            client,
            headers,
            message="끝이 있는 핑퐁",
            meeting_turns=turns,
            meeting_mode="gemini_muse",
        ).json()
        items = _feed(client, headers, body["meeting"]["id"])

    assert len(items) == turns
    assert all(item["status"] == "done" for item in items)
    assert len(calls) == turns


# ── 안전 상한(연속 자동응답 체인) ──────────────────────────────────────


def test_unlimited_pingpong_cuts_chain_at_cap_then_resumes(
    make_client, headers, monkeypatch
):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)

    with make_client(
        gemini_api_key=GEMINI_TEST_KEY, gemini_muse_max_chain=3, gemini_muse_pause_sec=0.05
    ) as client:
        body = _send(
            client, headers, message="무제한 핑퐁", meeting_turns=0, meeting_mode="gemini_muse"
        ).json()
        meeting_id = body["meeting"]["id"]

        # 한 체인은 상한(3턴)에서 끊기고, 4턴이 pending 으로 남아 있다.
        items = _feed(client, headers, meeting_id)
        assert [item["status"] for item in items] == ["done", "done", "done", "pending"]
        assert len(calls) == 3
        assert len(client.app.state.scheduler.pending(meeting_id)) == 1

        # 안전 간격이 지나면 다음 체인이 이어져 계속 돈다(회의는 끝나지 않음).
        assert _wait_for(lambda: len(_feed(client, headers, meeting_id)) >= 6)
        grown = _feed(client, headers, meeting_id)
        assert grown[5]["turn_index"] == 6
        assert client.app.state.store.is_meeting_stopped(meeting_id) is False

        # 중지하면 예약된 다음 체인도 취소된다.
        stopped = _stop(client, headers, meeting_id).json()
        assert stopped["cancelled_scheduled"] >= 1
        assert client.app.state.scheduler.pending(meeting_id) == []
        count_after_stop = len(_feed(client, headers, meeting_id))
        time.sleep(0.3)
        assert len(_feed(client, headers, meeting_id)) == count_after_stop
        assert _pending(client, headers)["count"] == 0


def test_pingpong_respects_turn_interval(make_client, headers, monkeypatch):
    monkeypatch.setattr(main_module, "schedule_delay", lambda item: 0.05)
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        body = _send(
            client,
            headers,
            message="1분 간격 핑퐁",
            meeting_turns=4,
            meeting_mode="gemini_muse",
            turn_interval_sec=60,
        ).json()
        meeting_id = body["meeting"]["id"]
        items = _feed(client, headers, meeting_id)
        # 간격이 있으면 다음 턴을 바로 만들지 않는다(체인 재귀도 없다).
        assert len(items) == 1
        assert items[0]["status"] == "done"
        assert items[0]["awaiting_next_turn"] is True
        assert items[0]["next_turn_due_at"]
        assert len(calls) == 1

        assert _wait_for(lambda: len(_feed(client, headers, meeting_id)) == 2)
        follow = _feed(client, headers, meeting_id)[1]
        assert follow["source"] == "agent-room"
        assert follow["turn_interval_sec"] == 60
        # 간격이 지나 만들어진 턴은 서버가 바로 답한다.
        assert _wait_for(
            lambda: _feed(client, headers, meeting_id)[1]["status"] == "done"
        )
        _stop(client, headers, meeting_id)  # 남은 간격 예약 정리


# ── /inject 인증·오류 ────────────────────────────────────────────────


def test_inject_requires_api_key(client):
    response = client.post("/api/muse-chat/meetings/whatever/inject", json={"feedback": "정정"})
    assert response.status_code == 401
    assert response.json()["detail"] == "X-API-Key required"


def test_inject_does_not_accept_dashboard_session(client, settings):
    token, _ = make_session_token("wonyong1376@gmail.com", settings.session_secret)
    response = client.post(
        "/api/muse-chat/meetings/whatever/inject",
        json={"feedback": "정정"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401


def test_inject_unknown_meeting_returns_404(client, headers):
    response = _inject(client, headers, "no-such-meeting", "정정")
    assert response.status_code == 404
    assert response.json()["ok"] is False


def test_inject_after_stop_returns_409(client, headers):
    body = _send(client, headers, message="중간에 멈춘 회의", meeting_turns=4).json()
    meeting_id = body["meeting"]["id"]
    _stop(client, headers, meeting_id)

    response = _inject(client, headers, meeting_id, "늦게 도착한 정정")
    assert response.status_code == 409
    assert response.json()["detail"] == "meeting is already stopped"


# ── /inject 동작 ────────────────────────────────────────────────────


def test_inject_adds_pickle_feedback_without_adding_a_turn(
    make_client, headers, monkeypatch
):
    _mock(monkeypatch)

    with make_client(
        gemini_api_key=GEMINI_TEST_KEY, gemini_muse_max_chain=2, gemini_muse_pause_sec=30.0
    ) as client:
        body = _send(
            client, headers, message="무제한 핑퐁", meeting_turns=0, meeting_mode="gemini_muse"
        ).json()
        meeting_id = body["meeting"]["id"]
        before = _feed(client, headers, meeting_id)
        assert [item["status"] for item in before] == ["done", "done", "pending"]
        pending_turn = before[-1]

        response = _inject(
            client, headers, meeting_id, "정정: 목표는 미팅 건수가 아니라 신규 매출이다."
        )
        assert response.status_code == 200, response.text
        data = response.json()
        item = data["item"]

        assert item["source"] == "pickle"
        assert item["status"] == "done"
        assert item["injected"] is True
        assert item["meeting_id"] == meeting_id
        assert item["reply"] == "정정: 목표는 미팅 건수가 아니라 신규 매출이다."
        assert item["message"].startswith("[팀장 피드백]")
        # 회의 턴 수를 올리지 않는다(그 턴에서 함께 일어난 일로 기록).
        assert item["turn_index"] == pending_turn["turn_index"]
        assert data["included_in_next_turn"] is True
        # 이미 pending 인 턴이 있으므로 새 턴은 만들지 않는다.
        assert data["triggered_next_item"] is None
        assert data["pending_turns"] == 1

        after = _feed(client, headers, meeting_id)
        assert len(after) == len(before) + 1  # 피드백 1건만 늘었다
        assert [entry["turn_index"] for entry in after if not entry["injected"]] == [
            1,
            2,
            3,
        ]
        _stop(client, headers, meeting_id)  # 남은 일시정지 예약 정리


def test_inject_feedback_enters_the_next_agent_prompt(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)

    with make_client(
        gemini_api_key=GEMINI_TEST_KEY, gemini_muse_max_chain=2, gemini_muse_pause_sec=0.3
    ) as client:
        body = _send(
            client, headers, message="무제한 핑퐁", meeting_turns=0, meeting_mode="gemini_muse"
        ).json()
        meeting_id = body["meeting"]["id"]
        pending_turn = _feed(client, headers, meeting_id)[-1]
        assert pending_turn["status"] == "pending"

        _inject(
            client,
            headers,
            meeting_id,
            "정정: 체험단 기진행 이력은 감점 요인이다. '가짜 리뷰' 표현은 쓰지 말 것.",
        )

        # 일시정지 뒤 pending 턴이 답해지고, 그 프롬프트에 피드백이 최우선 블록으로 들어간다.
        assert _wait_for(
            lambda: next(
                (
                    entry
                    for entry in _feed(client, headers, meeting_id)
                    if entry["id"] == pending_turn["id"] and entry["status"] == "done"
                ),
                None,
            )
        )
        answered_prompt = calls[2]["prompt"]  # 1·2턴 뒤 세 번째 호출이 이 턴이다
        assert "팀장(피클 AI) 중간 피드백" in answered_prompt
        assert "체험단 기진행 이력은 감점 요인이다" in answered_prompt
        assert "아래 흐름보다 우선한다" in answered_prompt
        _stop(client, headers, meeting_id)  # 남은 일시정지 예약 정리


def test_inject_wakes_an_idle_pingpong_meeting(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        _seed(client.app.state.store, "mid1", 1, "gemini", reply="1턴 발언")
        _seed(client.app.state.store, "mid1", 2, "agent-room", reply="2턴 발언")

        data = _inject(
            client, headers, "mid1", "정정: 목표는 미팅 건수가 아니라 신규 매출이다."
        ).json()
        assert data["ok"] is True
        nxt = data["triggered_next_item"]
        assert nxt is not None
        assert nxt["source"] == "gemini"  # 핑퐁 순서상 다음은 제미나이
        assert nxt["turn_index"] == 3
        assert data["item"]["turn_index"] == 2

        # 서버가 바로 답해 다시 굴러간다(끝난 2턴 회의가 3턴부터 이어짐).
        items = _feed(client, headers, "mid1")
        assert [entry["turn_index"] for entry in items if not entry["injected"]] == [1, 2, 3, 4]
        assert all(entry["status"] == "done" for entry in items)
        assert "정정: 목표는" in calls[0]["prompt"]


def test_inject_trigger_can_be_turned_off(make_client, headers, monkeypatch):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        _seed(client.app.state.store, "mid2", 1, "gemini", reply="1턴 발언")
        _seed(client.app.state.store, "mid2", 2, "agent-room", reply="2턴 발언")

        data = _inject(
            client, headers, "mid2", "기록만 남기는 메모", trigger_next=False
        ).json()
        assert data["item"]["injected"] is True
        assert data["triggered_next_item"] is None
        assert [
            entry["turn_index"]
            for entry in _feed(client, headers, "mid2")
            if not entry["injected"]
        ] == [1, 2]
    assert calls == []


def test_stop_counts_only_real_turns_with_injected_feedback(
    make_client, headers, monkeypatch
):
    _mock(monkeypatch)

    with make_client(
        gemini_api_key=GEMINI_TEST_KEY, gemini_muse_max_chain=2, gemini_muse_pause_sec=30.0
    ) as client:
        body = _send(
            client, headers, message="무제한 핑퐁", meeting_turns=0, meeting_mode="gemini_muse"
        ).json()
        meeting_id = body["meeting"]["id"]
        _inject(client, headers, meeting_id, "정정 하나")

        data = _stop(client, headers, meeting_id).json()
        assert data["turns_completed"] == 2  # 주입된 피드백은 턴으로 세지 않는다
        assert data["cancelled_pending"] == 1


# ── /signal: 피클 5분 점검 ───────────────────────────────────────────


def test_signal_alerts_pickle_about_running_pingpong(
    make_client, headers, monkeypatch
):
    _mock(monkeypatch)

    with make_client(
        gemini_api_key=GEMINI_TEST_KEY, gemini_muse_max_chain=2, gemini_muse_pause_sec=30.0
    ) as client:
        body = _send(
            client, headers, message="무제한 핑퐁", meeting_turns=0, meeting_mode="gemini_muse"
        ).json()
        meeting_id = body["meeting"]["id"]

        signal = client.get("/api/muse-chat/signal", headers=headers).json()
        # 핑퐁 모드에서는 피클 앞 pending 이 없다 → 기존 신호로는 영영 못 깨어난다.
        assert signal["by_source"]["pickle"] == 0
        assert signal["has_pending"] is True  # pending 은 다음 발언자(제미나이/뮤즈) 몫
        assert signal["pingpong_review_needed"] is True
        entry = signal["pingpong_meetings"][0]
        assert entry["meeting_id"] == meeting_id
        assert entry["new_turns_since_feedback"] == 2
        assert entry["feedback_count"] == 0
        assert entry["unlimited"] is True

        _inject(client, headers, meeting_id, "정정 하나")
        signal = client.get("/api/muse-chat/signal", headers=headers).json()
        assert signal["pingpong_review_needed"] is False
        assert signal["pingpong_meetings"][0]["feedback_count"] == 1

        # 끝내면 더 이상 점검 대상이 아니다.
        _stop(client, headers, meeting_id)
        signal = client.get("/api/muse-chat/signal", headers=headers).json()
        assert signal["pingpong_meetings"] == []
        assert signal["pingpong_review_needed"] is False


def test_health_reports_pingpong_policy(make_client):
    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        health = client.get("/health").json()
        assert health["version"] == "1.5.0"
        assert health["meeting_modes"] == [
            "muse_pickle",
            "pickle_gemini",
            "all",
            "gemini_muse",
        ]
        assert health["pingpong"] == {"max_chain": 10, "pause_seconds": 5.0}
        assert GEMINI_TEST_KEY not in str(health)


def test_unknown_meeting_mode_falls_back_to_default(client, headers):
    response = _send(client, headers, message="알 수 없는 모드", meeting_turns=4, meeting_mode="nope")
    assert response.status_code == 422  # Literal 검증에서 걸린다


# ── 업무·영업 베이스(시스템 프롬프트) ────────────────────────────────


def test_business_base_is_in_both_personas_and_has_no_private_data(
    make_client, headers, monkeypatch
):
    calls: list[dict] = []
    _mock(monkeypatch, calls=calls)

    with make_client(gemini_api_key=GEMINI_TEST_KEY) as client:
        _send(client, headers, message="같은 질문", target="gemini")
        _send(client, headers, message="같은 질문", target="muse")

    systems = {call["persona"]: call["system"] for call in calls}
    assert set(systems) == {"gemini", "muse"}

    for system in systems.values():
        # 소속·목표
        assert "업무 베이스" in system
        assert "리뷰플레이스" in system and "콘텐츠영업1팀" in system
        assert "업력 12년" in system and "130만" in system
        assert "신규 매출" in system and "1회 테스트(무상)" in system
        # 타겟·품질 기준
        assert "퓨어 인디" in system
        assert "감점" in system and "B2B" in system and "OEM" in system
        assert "온더플래닛" in system and "경쟁사" in system
        assert "공식 실행 파트너" in system and "화이트라벨" in system
        # 상품 강점
        assert "검색유입 구매평" in system
        assert "무신사" in system and "올리브영" in system
        # 문구 원칙
        assert "가짜 리뷰" in system
        assert "실제 구매 체험 리뷰어들의 포토·동영상 구매평" in system
        assert "확인 필요" in system
        # 성향·의사결정 스타일
        assert "의사결정 스타일" in system
        assert "결론과 핵심 수치" in system
        assert "파일럿" in system and "대량 확장" in system
        assert "역제안" in system
        assert "명의 조작" in system
        # 업무 히스토리
        assert "업무 히스토리" in system
        assert "6,831" in system
        assert "에이전틱코리아" in system and "GIBOON" in system
        assert "매드커뮤니케이션" in system and "TNMS" in system
        assert "CRM v1.4.5" in system
        assert "다시 하자고 제안하지 말고" in system

    # 사생활·개인정보(집주소·가족·재무·연락처)는 절대 넣지 않는다.
    for system in systems.values():
        for forbidden in (
            "해등로",
            "창동주공",
            "동남롯데",
            "계양구",
            "도봉구",
            "장지현",
            "도두리",
            "010-",
            "대출",
            "주민등록",
            "@",
        ):
            assert forbidden not in system


def test_pingpong_limits_can_be_set_from_env(monkeypatch):
    """상한·일시정지 간격은 환경변수로 바꿀 수 있다(기본 10턴·5초)."""
    from app.config import Settings

    monkeypatch.setenv("GEMINI_MUSE_MAX_CHAIN", "4")
    monkeypatch.setenv("GEMINI_MUSE_PAUSE_SEC", "2.5")
    configured = Settings.from_env()
    assert configured.gemini_muse_max_chain == 4
    assert configured.gemini_muse_pause_sec == pytest.approx(2.5)

    monkeypatch.delenv("GEMINI_MUSE_MAX_CHAIN")
    monkeypatch.delenv("GEMINI_MUSE_PAUSE_SEC")
    default = Settings.from_env()
    assert default.gemini_muse_max_chain == 10
    assert default.gemini_muse_pause_sec == pytest.approx(5.0)
