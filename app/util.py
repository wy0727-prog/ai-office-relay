"""Small shared helpers (timestamps and ids)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone


def now_iso() -> str:
    """UTC timestamp in a fixed-width ISO form, so plain string compare sorts correctly."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id() -> str:
    return uuid.uuid4().hex[:12]
