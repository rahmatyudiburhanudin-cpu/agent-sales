"""Status kesehatan seluruh sistem untuk monitor eksternal (ARCHITECTURE.md §6.2, §9).

GET /status (publik): DB, cost-gateway (internal), worker & telegram-bot (heartbeat Redis).
Tidak membocorkan detail (hanya ok/gagal + umur heartbeat). 200 bila semua ok, 503 bila ada yang gagal.
"""
from __future__ import annotations

import time
from typing import Any

import httpx
import psycopg

HEARTBEATS = {"worker": "heartbeat:worker", "telegram_bot": "heartbeat:telegram-bot"}
MAX_AGE_S = 600   # worker bisa sibuk memanggil LLM beberapa menit; > 10 menit = mati/macet


def collect(dsn: str, costgw_url: str | None, redis_url: str | None, *, http_get=None, redis_client=None,
            now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    checks: dict[str, Any] = {}
    try:
        with psycopg.connect(dsn, connect_timeout=5) as c:
            c.execute("SELECT 1")
        checks["database"] = "ok"
    except Exception as e:  # noqa: BLE001
        checks["database"] = f"gagal ({type(e).__name__})"

    if costgw_url:
        try:
            get = http_get or (lambda url: httpx.get(url, timeout=5))
            r = get(costgw_url.rstrip("/") + "/health")
            checks["cost_gateway"] = "ok" if r.status_code == 200 else f"gagal (HTTP {r.status_code})"
        except Exception as e:  # noqa: BLE001
            checks["cost_gateway"] = f"gagal ({type(e).__name__})"

    if redis_url or redis_client is not None:
        try:
            if redis_client is None:
                import redis
                redis_client = redis.Redis.from_url(redis_url, socket_timeout=5, socket_connect_timeout=5)
            for name, key in HEARTBEATS.items():
                raw = redis_client.get(key)
                if raw is None:
                    checks[name] = "gagal (tidak ada heartbeat)"
                    continue
                age = int(now - int(raw))
                checks[name] = "ok" if age <= MAX_AGE_S else f"gagal (heartbeat {age} dtk lalu)"
        except Exception as e:  # noqa: BLE001
            for name in HEARTBEATS:
                checks[name] = f"gagal (redis {type(e).__name__})"

    ok = all(v == "ok" for v in checks.values())
    return {"status": "ok" if ok else "degraded", "checks": checks, "checked_at": int(now)}
