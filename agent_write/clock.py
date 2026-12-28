"""Deterministic virtual clock.

No wall-clock reads anywhere in the write path, so the evidence files are
reproducible byte-for-byte and the recovery timeline can be printed in seconds.
"""
from __future__ import annotations

from datetime import datetime, timezone

BASE = datetime(2026, 3, 2, 8, 0, 0, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self, start: float | None = None) -> None:
        self._now = start if start is not None else BASE

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        self._now += seconds
        return self._now

    def iso(self) -> str:
        return datetime.fromtimestamp(self._now, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def offset(self) -> float:
        """Seconds since the clock's start, for printing a timeline."""
        return self._now - BASE
