"""회의 턴 간격(`turn_interval_sec`)을 지키기 위한 지연 실행기.

`turn_interval_sec > 0` 이면 답변이 저장된 뒤 바로 다음 턴을 만들지 않고, 그
시간이 지난 뒤에 만든다. 이 모듈은 그 "나중에 한 번"을 스레드 타이머로 들고
있으면서, 회의가 중지되면(`stop`) 예약을 통째로 취소한다.

* 요청을 붙잡지 않는다(응답은 즉시 돌아간다).
* 타이머는 회의별로 묶어 취소한다(`cancel_meeting`).
* 타이머가 늦게 깨어나도 실제 생성 여부는 `Store.queue_next_turn()` 이 다시
  확인하므로(중지·중복·턴 소진), 두 번 만들어지지 않는다.
* 프로세스가 재시작되면 예약은 사라진다(Render 무료 인스턴스는 `/tmp` 도 비운다).
"""

from __future__ import annotations

import threading
from collections.abc import Callable


class TurnScheduler:
    def __init__(self) -> None:
        self._timers: dict[str, threading.Timer] = {}
        self._lock = threading.RLock()

    @staticmethod
    def key(meeting_id: str, item_id: str) -> str:
        return f"{meeting_id}:{item_id}"

    def schedule(self, key: str, delay_seconds: float, job: Callable[[], None]) -> None:
        """`delay_seconds` 뒤에 `job` 을 한 번 실행한다. 같은 key 는 하나만 남는다."""
        self.cancel(key)
        timer = threading.Timer(max(0.0, float(delay_seconds)), self._run, args=(key, job))
        timer.daemon = True
        with self._lock:
            self._timers[key] = timer
        timer.start()

    def cancel(self, key: str) -> bool:
        with self._lock:
            timer = self._timers.pop(key, None)
        if timer is None:
            return False
        timer.cancel()
        return True

    def cancel_meeting(self, meeting_id: str) -> int:
        """그 회의에 걸린 예약을 모두 취소하고 개수를 돌려준다."""
        prefix = f"{meeting_id}:"
        with self._lock:
            keys = [key for key in self._timers if key.startswith(prefix)]
        return sum(1 for key in keys if self.cancel(key))

    def pending(self, meeting_id: str | None = None) -> list[str]:
        with self._lock:
            keys = list(self._timers)
        if meeting_id:
            prefix = f"{meeting_id}:"
            keys = [key for key in keys if key.startswith(prefix)]
        return keys

    def _run(self, key: str, job: Callable[[], None]) -> None:
        with self._lock:
            self._timers.pop(key, None)
        try:
            job()
        except Exception:  # noqa: BLE001 - 예약 실행 실패가 앱을 깨지 않게
            pass
