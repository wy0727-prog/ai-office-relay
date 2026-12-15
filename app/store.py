"""JSON state store.

* one file, written atomically (temp file + `os.replace`)
* at most `max_items` items, oldest answered-and-acknowledged ones dropped first;
  pending and unacknowledged items are never dropped
* optional 60-second snapshot to a secret GitHub Gist, because Render's free
  instance wipes `/tmp` on restart and redeploy
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Iterable

from . import meeting
from .util import now_iso

ITEM_FIELDS = {
    "id": "",
    "message": "",
    "source": "web",
    "status": "pending",
    "reply": "",
    "created_at": "",
    "replied_at": None,
    "acked": False,
    "meeting_id": None,
    "topic": None,
    "turn_index": 1,
    "max_turns": 1,
    "turns_left": 0,
    "meeting_mode": None,
    "turn_interval_sec": 0,
    "awaiting_next_turn": False,
    "next_turn_due_at": None,
    "meeting_stopped": False,
    "stopped_at": None,
    # 팀장(피클 AI) 중간 피드백 주입 항목. 회의 턴 수에는 들어가지 않는다.
    "injected": False,
}


class MeetingStopped(RuntimeError):
    """이미 종료된 회의에 피드백을 넣으려 했다(넣어도 반영될 곳이 없다)."""

STATE_VERSION = 2
STATUSES = ("pending", "done", "stopped")


def parse_iso(value: str | None) -> datetime | None:
    """`now_iso()` 가 만든 문자열을 UTC datetime 으로(실패하면 None)."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def due_at_in(seconds: int) -> str:
    moment = datetime.now(timezone.utc) + timedelta(seconds=max(0, int(seconds)))
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def seconds_until(value: str | None) -> float:
    """그 시각까지 남은 초(지났거나 해석할 수 없으면 0)."""
    due = parse_iso(value)
    if due is None:
        return 0.0
    return max(0.0, (due - datetime.now(timezone.utc)).total_seconds())


class Store:
    def __init__(
        self,
        path: str,
        max_items: int = 100,
        gist_id: str = "",
        github_token: str = "",
    ):
        self.path = path
        self.max_items = max_items
        self.gist_id = gist_id
        self.github_token = github_token
        self._lock = threading.RLock()
        self._items: list[dict] = []
        # 중지된 회의: meeting_id → stopped_at(ISO). 끝난 뒤에 온 늦은 답변도
        # 다음 턴을 만들지 않도록 여기서 막는다.
        self._stopped: dict[str, str] = {}
        self._last_snapshot = 0.0
        self._load()

    # ---------------------------------------------------------------- reads
    def items(self) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self._items]

    def get(self, item_id: str) -> dict | None:
        with self._lock:
            for item in self._items:
                if item["id"] == item_id:
                    return dict(item)
        return None

    def pending(self, for_agent: str | None = None, limit: int | None = None) -> list[dict]:
        sources = meeting.AGENT_SOURCES.get(for_agent or "")
        with self._lock:
            out = [
                dict(item)
                for item in self._items
                if item["status"] == "pending"
                and (sources is None or item["source"] in sources)
            ]
        if limit:
            out = out[:limit]
        return out

    def replied(
        self,
        since: str | None = None,
        unacked_only: bool = False,
        limit: int | None = 50,
    ) -> list[dict]:
        with self._lock:
            out = [
                dict(item)
                for item in self._items
                if item["status"] == "done" and item.get("reply")
            ]
        out.sort(key=lambda item: item.get("replied_at") or item["created_at"])
        if since:
            out = [item for item in out if (item.get("replied_at") or "") > since]
        if unacked_only:
            out = [item for item in out if not item.get("acked")]
        if limit:
            out = out[-limit:]
        return out

    def feed(self, limit: int = 200, since: str | None = None) -> list[dict]:
        with self._lock:
            out = [dict(item) for item in self._items]
        out.sort(key=lambda item: item["created_at"])  # stable: keeps insertion order on a tie
        if since:
            out = [item for item in out if item["created_at"] > since]
        if limit:
            out = out[-limit:]
        return out

    def meeting_history(self, meeting_id: str, limit: int = 12) -> list[dict]:
        """회의 한 건의 지난 턴(오래된 순). 제미나이 맥락으로 넘긴다."""
        with self._lock:
            out = [
                dict(item)
                for item in self._items
                if item.get("meeting_id") == meeting_id
            ]
        out.sort(key=lambda item: (item["created_at"], int(item.get("turn_index") or 1)))
        return out[-limit:] if limit else out

    def is_meeting_stopped(self, meeting_id: str | None) -> bool:
        if not meeting_id:
            return False
        with self._lock:
            return meeting_id in self._stopped

    def pingpong_meetings(self, limit: int = 5) -> list[dict]:
        """지금 돌고 있는 실시간 핑퐁(gemini_muse) 회의 요약 — 피클 5분 점검용.

        피클은 이 모드에서 발언자로 끼지 않으므로 `pending` 만 보면 영영 깨어나지
        않는다. 그래서 "끝나지 않았고 피클 피드백보다 나중 발언이 있는" 회의를
        따로 내어 준다(`new_turns_since_feedback` > 0 이면 볼 것이 있다는 뜼).
        """
        with self._lock:
            groups: dict[str, list[dict]] = {}
            for item in self._items:
                mid = item.get("meeting_id")
                if not mid:
                    continue
                if not meeting.is_pingpong(item.get("meeting_mode")):
                    continue
                groups.setdefault(mid, []).append(dict(item))
            stopped = set(self._stopped)

        out: list[dict] = []
        for mid, turns in groups.items():
            if mid in stopped:
                continue
            turns.sort(
                key=lambda item: (item["created_at"], int(item.get("turn_index") or 1))
            )
            real = [item for item in turns if not item.get("injected")]
            if not real:
                continue
            last = real[-1]
            running = last["status"] == "pending" or bool(last.get("awaiting_next_turn"))
            if not running:
                continue  # 자연 종료됐거나 끝난 회의 — 점검할 것이 없다

            feedback = [
                item
                for item in turns
                if item.get("injected") and (item.get("reply") or "").strip()
            ]
            last_feedback_at = max(
                (item.get("created_at") or "" for item in feedback), default=""
            )
            new_turns = [
                item
                for item in real
                if item["status"] == "done"
                and (item.get("replied_at") or item["created_at"]) > last_feedback_at
            ]
            out.append(
                {
                    "meeting_id": mid,
                    "topic": last.get("topic"),
                    "turn_index": int(last.get("turn_index") or 1),
                    "max_turns": int(last.get("max_turns") or 0),
                    "unlimited": meeting.is_unlimited(last.get("max_turns")),
                    "turns_done": sum(1 for item in real if item["status"] == "done"),
                    "new_turns_since_feedback": len(new_turns),
                    "feedback_count": len(feedback),
                    "last_speaker": last.get("source"),
                    "last_at": last.get("created_at"),
                }
            )
        out.sort(key=lambda entry: entry["last_at"] or "")
        return out[-limit:] if limit else out

    # --------------------------------------------------------------- writes
    def create_send(
        self,
        message: str,
        target: str = "muse",
        meeting_turns: int = 1,
        topic: str | None = None,
        meeting_mode: str | None = None,
        turn_interval_sec: int = 0,
    ) -> dict:
        with self._lock:
            item = meeting.first_turn(
                message=message,
                target=target,
                meeting_turns=meeting_turns,
                topic=topic,
                meeting_mode=meeting_mode,
                turn_interval_sec=turn_interval_sec,
            )
            self._items.append(item)
            self._save_locked()
            return dict(item)

    def add(self, item: dict) -> dict:
        """Used by tests and tools to insert a prepared item."""
        with self._lock:
            normalised = self._normalise(item)
            self._items.append(normalised)
            self._save_locked()
            return dict(normalised)

    def reply(self, item_id: str, text: str) -> tuple[dict, dict | None, bool]:
        """pending → done, then queue the next meeting turn (at most one).

        Returns (item, next_item, duplicate). `duplicate` is True when the item
        was already answered: no field is touched and no turn is queued.
        Raises KeyError when the id is unknown.

        `turn_interval_sec > 0` 이면 다음 턴을 지금 만들지 않고 `awaiting_next_turn`
        + `next_turn_due_at` 만 찍어 두며, `next_item` 은 None 이 된다. 실제 생성은
        `queue_next_turn()` 이 그 시간 뒤에 한다.
        """
        with self._lock:
            item = next((i for i in self._items if i["id"] == item_id), None)
            if item is None:
                raise KeyError(item_id)
            if item["status"] == "done":
                return dict(item), None, True

            item["status"] = "done"
            item["reply"] = (text or "").strip()
            item["replied_at"] = now_iso()
            item["acked"] = False
            item["awaiting_next_turn"] = False
            item["next_turn_due_at"] = None

            follow_up = None
            if (
                meeting.has_more_turns(item)
                and not self._is_stopped_locked(item.get("meeting_id"))
                and not self._has_pending_locked(item.get("meeting_id"))
            ):
                interval = int(item.get("turn_interval_sec") or 0)
                if interval > 0:
                    item["awaiting_next_turn"] = True
                    item["next_turn_due_at"] = due_at_in(interval)
                else:
                    follow_up = meeting.next_turn(item, item["reply"])
                    self._items.append(follow_up)

            self._save_locked()
            return (
                dict(item),
                dict(follow_up) if follow_up else None,
                False,
            )

    def inject_feedback(
        self,
        meeting_id: str,
        feedback: str,
        source: str = "pickle",
        trigger_next: bool = True,
    ) -> tuple[dict, dict | None]:
        """팀장(피클 AI) 정정·추가 지시를 진행 중인 회의에 꽂는다.

        * 항목은 `injected=True` · `source=pickle` · `status=done` 한 건으로 추가되고,
          회의의 턴 수(`turn_index`)를 올리지 않는다.
        * 대기 중인 턴이 있으면 중복 생성 없이 그것이 답해질 때 맥락에 포함된다.
        * 대화가 쉬고 있으면(`trigger_next`) 다음 발언자를 한 턴 열어 준다. 그 차례가
          제미나이·뮤즈면 호출부가 바로 답해 핑퐁이 다시 굴러간다.

        Raises KeyError when the meeting is unknown, `MeetingStopped` after a stop.
        """
        text = (feedback or "").strip()
        if not text:
            raise ValueError("feedback is empty")
        with self._lock:
            turns = [
                item for item in self._items if item.get("meeting_id") == meeting_id
            ]
            if not turns:
                raise KeyError(meeting_id)
            if self._is_stopped_locked(meeting_id):
                raise MeetingStopped(meeting_id)
            turns.sort(
                key=lambda item: (item["created_at"], int(item.get("turn_index") or 1))
            )
            real = [item for item in turns if not item.get("injected")]
            last = real[-1] if real else turns[-1]
            raw_max = last.get("max_turns")
            try:
                max_turns = int(raw_max) if raw_max not in (None, "") else 1
            except (TypeError, ValueError):
                max_turns = 1

            item = meeting.feedback_item(
                meeting_id=meeting_id,
                feedback=text,
                topic=last.get("topic"),
                turn_index=int(last.get("turn_index") or 1),
                max_turns=max_turns,
                source=source,
                meeting_mode=last.get("meeting_mode"),
            )
            self._items.append(item)

            follow_up = None
            if (
                trigger_next
                and not self._has_pending_locked(meeting_id)
                and meeting.has_more_turns(last)
            ):
                follow_up = meeting.next_turn(last, (last.get("reply") or "").strip())
                self._items.append(follow_up)

            self._save_locked()
            return dict(item), (dict(follow_up) if follow_up else None)

    def queue_next_turn(self, item_id: str) -> dict | None:
        """`awaiting_next_turn` 인 항목의 다음 턴을 만든다(간격 대기가 끝났을 때).

        회의가 중지됐거나 이미 다음 턴이 있으면 만들지 않고 None.
        """
        with self._lock:
            item = next((i for i in self._items if i["id"] == item_id), None)
            if item is None or not item.get("awaiting_next_turn"):
                return None
            if item["status"] != "done":
                return None
            if self._is_stopped_locked(item.get("meeting_id")) or not meeting.has_more_turns(
                item
            ):
                item["awaiting_next_turn"] = False
                item["next_turn_due_at"] = None
                self._save_locked()
                return None
            if self._has_pending_locked(item.get("meeting_id")):
                item["awaiting_next_turn"] = False
                item["next_turn_due_at"] = None
                self._save_locked()
                return None

            item["awaiting_next_turn"] = False
            item["next_turn_due_at"] = None
            follow_up = meeting.next_turn(item, item.get("reply") or "")
            self._items.append(follow_up)
            self._save_locked()
            return dict(follow_up)

    def stop_meeting(self, meeting_id: str) -> dict:
        """회의를 지금 끝낸다.

        중지 플래그를 세우고, 아직 대기 중(pending)이던 턴은 `stopped` 로 정리해
        더 이상 답변·다음 턴이 생기지 않게 한다. 이미 지나간 턴의 답변은 그대로 둔다.
        Raises KeyError when the meeting is unknown.
        """
        with self._lock:
            turns = [item for item in self._items if item.get("meeting_id") == meeting_id]
            if not turns:
                raise KeyError(meeting_id)
            turns.sort(key=lambda item: (item["created_at"], int(item.get("turn_index") or 1)))

            already_stopped = meeting_id in self._stopped
            stopped_at = self._stopped.get(meeting_id) or now_iso()
            self._stopped[meeting_id] = stopped_at

            cancelled = 0
            for item in turns:
                item["meeting_stopped"] = True
                item["stopped_at"] = stopped_at
                item["awaiting_next_turn"] = False
                item["next_turn_due_at"] = None
                if item["status"] == "pending":
                    item["status"] = "stopped"
                    cancelled += 1

            last = turns[-1]
            raw_max = last.get("max_turns")
            try:
                max_turns = int(raw_max) if raw_max not in (None, "") else 1
            except (TypeError, ValueError):
                max_turns = 1
            self._save_locked()
            return {
                "meeting_id": meeting_id,
                "topic": last.get("topic"),
                "mode": last.get("meeting_mode"),
                "max_turns": max_turns,
                "unlimited": meeting.is_unlimited(max_turns),
                "turn_index": int(last.get("turn_index") or 1),
                "turn_interval_sec": int(last.get("turn_interval_sec") or 0),
                "turns_completed": sum(
                    1
                    for item in turns
                    if item["status"] == "done" and not item.get("injected")
                ),
                "cancelled_pending": cancelled,
                "already_stopped": already_stopped,
                "stopped_at": stopped_at,
                "meeting_ended": True,
                "items": [dict(item) for item in turns],
            }

    def ack(self, item_ids: Iterable[str]) -> int:
        wanted = set(item_ids)
        with self._lock:
            updated = 0
            for item in self._items:
                if item["id"] in wanted and not item.get("acked"):
                    item["acked"] = True
                    item["acked_at"] = now_iso()
                    updated += 1
            if updated:
                self._save_locked()
            return updated

    # -------------------------------------------------------------- internals
    def _is_stopped_locked(self, meeting_id: str | None) -> bool:
        if not meeting_id:
            return False
        return meeting_id in self._stopped

    def _has_pending_locked(self, meeting_id: str | None) -> bool:
        if not meeting_id:
            return False
        return any(
            item["status"] == "pending" and item.get("meeting_id") == meeting_id
            for item in self._items
        )

    def _trim_locked(self) -> None:
        if self.max_items <= 0:
            return
        while len(self._items) > self.max_items:
            index = next(
                (
                    position
                    for position, item in enumerate(self._items)
                    if item["status"] in ("done", "stopped") and item.get("acked")
                ),
                None,
            )
            if index is None:
                break
            self._items.pop(index)

    def _save_locked(self) -> None:
        self._trim_locked()
        payload = json.dumps(
            {
                "version": STATE_VERSION,
                "saved_at": now_iso(),
                "items": self._items,
                "stopped_meetings": self._stopped,
            },
            ensure_ascii=False,
            indent=2,
        )
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        handle, tmp_path = tempfile.mkstemp(
            prefix=".ai_office_state.", suffix=".tmp", dir=directory, text=True
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        self._snapshot_locked(payload)

    def _snapshot_locked(self, payload: str) -> None:
        if not (self.gist_id and self.github_token):
            return
        now = time.monotonic()
        if now - self._last_snapshot < 60:
            return
        self._last_snapshot = now
        try:
            import httpx

            httpx.patch(
                f"https://api.github.com/gists/{self.gist_id}",
                headers={
                    "Authorization": f"Bearer {self.github_token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"files": {"ai_office_state.json": {"content": payload}}},
                timeout=3.0,
            )
        except Exception:  # noqa: BLE001 - a lost snapshot must never fail a request
            pass

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        items = data.get("items") if isinstance(data, dict) else data
        if isinstance(items, list):
            self._items = [
                self._normalise(item)
                for item in items
                if isinstance(item, dict) and item.get("id")
            ]
        stopped = data.get("stopped_meetings") if isinstance(data, dict) else None
        if isinstance(stopped, dict):
            self._stopped = {
                str(key): str(value)
                for key, value in stopped.items()
                if key and value
            }
        # 중지 기록이 있는 회의의 항목도 중지로 맞춰 둔다(구버전 파일 호환).
        for item in self._items:
            if item.get("meeting_id") in self._stopped:
                item["meeting_stopped"] = True
                item["stopped_at"] = self._stopped[item["meeting_id"]]

    @staticmethod
    def _normalise(item: dict) -> dict:
        normalised = dict(ITEM_FIELDS)
        normalised.update({k: v for k, v in item.items() if v is not None or k in ITEM_FIELDS})
        if not normalised.get("created_at"):
            normalised["created_at"] = now_iso()
        normalised["turn_index"] = int(normalised.get("turn_index") or 1)
        raw_max = normalised.get("max_turns")
        try:
            max_turns = int(raw_max) if raw_max not in (None, "") else 1
        except (TypeError, ValueError):
            max_turns = 1
        # 0 은 무제한(∞) — 그대로 보존하고, 비어 있으면 단건(1)로 본다.
        normalised["max_turns"] = 0 if max_turns == 0 else max(1, max_turns)
        normalised["turns_left"] = int(normalised.get("turns_left") or 0)
        normalised["turn_interval_sec"] = int(normalised.get("turn_interval_sec") or 0)
        normalised["acked"] = bool(normalised.get("acked"))
        normalised["awaiting_next_turn"] = bool(normalised.get("awaiting_next_turn"))
        normalised["meeting_stopped"] = bool(normalised.get("meeting_stopped"))
        normalised["injected"] = bool(normalised.get("injected"))
        status = normalised.get("status")
        normalised["status"] = status if status in STATUSES else "pending"
        return normalised
