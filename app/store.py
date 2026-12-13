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
}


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

    # --------------------------------------------------------------- writes
    def create_send(
        self,
        message: str,
        target: str = "muse",
        meeting_turns: int = 1,
        topic: str | None = None,
        meeting_mode: str | None = None,
    ) -> dict:
        with self._lock:
            item = meeting.first_turn(
                message=message,
                target=target,
                meeting_turns=meeting_turns,
                topic=topic,
                meeting_mode=meeting_mode,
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

            follow_up = None
            if meeting.needs_next_turn(item) and not self._has_pending_locked(
                item.get("meeting_id")
            ):
                follow_up = meeting.next_turn(item, item["reply"])
                self._items.append(follow_up)

            self._save_locked()
            return (
                dict(item),
                dict(follow_up) if follow_up else None,
                False,
            )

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
                    if item["status"] == "done" and item.get("acked")
                ),
                None,
            )
            if index is None:
                break
            self._items.pop(index)

    def _save_locked(self) -> None:
        self._trim_locked()
        payload = json.dumps(
            {"version": 1, "saved_at": now_iso(), "items": self._items},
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

    @staticmethod
    def _normalise(item: dict) -> dict:
        normalised = dict(ITEM_FIELDS)
        normalised.update({k: v for k, v in item.items() if v is not None or k in ITEM_FIELDS})
        if not normalised.get("created_at"):
            normalised["created_at"] = now_iso()
        normalised["turn_index"] = int(normalised.get("turn_index") or 1)
        normalised["max_turns"] = int(normalised.get("max_turns") or 1)
        normalised["turns_left"] = int(normalised.get("turns_left") or 0)
        normalised["acked"] = bool(normalised.get("acked"))
        normalised["status"] = "done" if normalised.get("status") == "done" else "pending"
        return normalised
