"""턴 간격 지연 실행기 — 취소가 실제로 실행을 막는지."""

from __future__ import annotations

import time

from app.scheduler import TurnScheduler


def test_scheduled_job_runs_once():
    scheduler = TurnScheduler()
    calls: list[str] = []
    scheduler.schedule("m1:i1", 0.02, lambda: calls.append("run"))
    deadline = time.time() + 2
    while not calls and time.time() < deadline:
        time.sleep(0.01)
    assert calls == ["run"]
    assert scheduler.pending("m1") == []


def test_cancel_meeting_drops_every_job_of_that_meeting():
    scheduler = TurnScheduler()
    calls: list[str] = []
    scheduler.schedule(TurnScheduler.key("m1", "i1"), 0.2, lambda: calls.append("1"))
    scheduler.schedule(TurnScheduler.key("m1", "i2"), 0.2, lambda: calls.append("2"))
    scheduler.schedule(TurnScheduler.key("m2", "i3"), 0.2, lambda: calls.append("3"))

    assert scheduler.cancel_meeting("m1") == 2
    assert [key for key in scheduler.pending()] == ["m2:i3"]

    time.sleep(0.3)
    assert calls == ["3"]  # m2 는 그대로 실행된다


def test_same_item_is_scheduled_only_once():
    scheduler = TurnScheduler()
    calls: list[str] = []
    key = TurnScheduler.key("m1", "i1")
    scheduler.schedule(key, 0.15, lambda: calls.append("first"))
    scheduler.schedule(key, 0.15, lambda: calls.append("second"))
    time.sleep(0.3)
    assert calls == ["second"]


def test_failing_job_does_not_raise():
    scheduler = TurnScheduler()

    def boom() -> None:
        raise RuntimeError("실패")

    scheduler.schedule("m1:i1", 0.01, boom)
    time.sleep(0.1)
    assert scheduler.pending() == []
