"""Stream Redis `notifications` (ARCHITECTURE.md §6.7, §8.3).

Semua container hanya XADD; hanya telegram-bot yang membaca (consumer group) dan mengirim ke Telegram.
Isi event: JSON tanpa teks pesan/data pribadi (hanya angka, scope, ID).
"""
from __future__ import annotations

import json
from typing import Any, Protocol

STREAM = "notifications"
STREAM_MAXLEN = 10_000


class Publisher(Protocol):
    def publish(self, event: dict[str, Any]) -> None: ...


class RedisPublisher:
    def __init__(self, url: str):
        import redis
        self._r = redis.Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5)

    def publish(self, event: dict[str, Any]) -> None:
        self._r.xadd(STREAM, {"data": json.dumps(event, separators=(",", ":"))},
                     maxlen=STREAM_MAXLEN, approximate=True)


class ListPublisher:
    """Untuk tes."""

    def __init__(self, fail: bool = False):
        self.events: list[dict[str, Any]] = []
        self.fail = fail

    def publish(self, event: dict[str, Any]) -> None:
        if self.fail:
            raise ConnectionError("redis mati")
        self.events.append(event)
