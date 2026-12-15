"""Jadwal harian sederhana untuk job di dalam proses (backup, retensi)."""
from __future__ import annotations

from datetime import datetime, timedelta

RETRY_AFTER = timedelta(minutes=30)
MAX_ATTEMPTS_PER_DAY = 3


class DailySchedule:
    """Sekali sehari setelah jam `hour` WIB. Gagal → dicoba lagi tiap 30 menit, maks. 3 percobaan per hari."""

    def __init__(self, hour: int):
        self.hour = hour
        self.day = None
        self.attempts = 0
        self.done = False
        self.last_try: datetime | None = None

    def due(self, now: datetime) -> bool:
        if now.date() != self.day:
            self.day, self.attempts, self.done, self.last_try = now.date(), 0, False, None
        if self.done or now.hour < self.hour or self.attempts >= MAX_ATTEMPTS_PER_DAY:
            return False
        return self.last_try is None or now - self.last_try >= RETRY_AFTER

    def record(self, now: datetime, ok: bool) -> None:
        self.attempts += 1
        self.last_try = now
        self.done = ok
