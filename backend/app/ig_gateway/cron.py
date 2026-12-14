"""Cron harian di dalam ig-gateway (ARCHITECTURE.md §4.4): refresh token + alert ke stream notifications.

    python -m app.ig_gateway.cron once     # sekali jalan (mis. dari Railway cron / docker exec)
    python -m app.ig_gateway.cron loop     # tiap jam cek; refresh + alert sekali per hari

Alert (ke admin, dedupe lewat tabel cron_runs):
- refresh gagal                         → sekali per hari per akun
- token masih kedaluwarsa ≤ 14 hari     → sekali (H-14) per akun per tanggal kedaluwarsa
- token kedaluwarsa ≤ 3 hari            → sekali (H-3)
- token sudah kedaluwarsa / dicabut     → sekali per hari (publish & balasan berhenti)
Env: IGGW_DATABASE_URL, IGGW_REDIS_URL (tanpa Redis: refresh tetap jalan, alert dilewati).
"""
from __future__ import annotations

import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import psycopg

from app.core.notify import Publisher, RedisPublisher

from .oauth_cli import REFRESH_WITHIN, refresh_due

log = logging.getLogger("ig_gateway.cron")


def _claim(conn: psycopg.Connection, job: str, key: str) -> bool:
    return conn.execute("INSERT INTO cron_runs (job, run_key) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING 1",
                        (job, key)).fetchone() is not None


def _alert(conn: psycopg.Connection, publisher: Publisher | None, job: str, key: str, event: dict) -> bool:
    if publisher is None:
        return False
    with conn.transaction():  # publish gagal → klaim batal → dicoba lagi besok/tick berikutnya
        if not _claim(conn, job, key):
            return False
        publisher.publish(event)
    return True


def daily(conn: psycopg.Connection, http: httpx.Client, publisher: Publisher | None,
          now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    today = now.date().isoformat()
    failed: list[int] = []
    refreshed = refresh_due(conn, http, within=REFRESH_WITHIN, now=now, failed=failed)
    sent = []
    rows = conn.execute(
        "SELECT t.ig_account_id, a.username, t.expires_at, t.revoked_at FROM ig_tokens t "
        "JOIN ig_accounts a ON a.id = t.ig_account_id WHERE a.active ORDER BY t.ig_account_id").fetchall()
    for account_id, username, expires_at, revoked_at in rows:
        base = {"audience": "admin", "ig_account_id": account_id, "username": username,
                "expires_at": expires_at.isoformat() if expires_at else None}
        if revoked_at is not None or (expires_at is not None and expires_at <= now):
            if _alert(conn, publisher, "ig_token_dead", f"{account_id}:{today}",
                      dict(base, kind="ig_token_dead", revoked=revoked_at is not None)):
                sent.append(("dead", account_id))
            continue
        if account_id in failed and _alert(conn, publisher, "ig_token_refresh_failed", f"{account_id}:{today}",
                                           dict(base, kind="ig_token_refresh_failed")):
            sent.append(("failed", account_id))
        if expires_at is None:
            continue
        left = expires_at - now
        for stage in (3, 14):
            if left <= timedelta(days=stage):
                if _alert(conn, publisher, f"ig_token_h{stage}", f"{account_id}:{expires_at.date()}",
                          dict(base, kind="ig_token_expiring", stage=stage, days_left=max(0, left.days))):
                    sent.append((f"h{stage}", account_id))
                break  # H-3 menggantikan H-14 bila keduanya berlaku
    return {"refreshed": refreshed, "failed": failed, "alerts": sent}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    mode = (argv or sys.argv[1:] or ["once"])[0]
    redis_url = os.environ.get("IGGW_REDIS_URL")
    publisher = RedisPublisher(redis_url) if redis_url else None
    last_day = None
    while True:
        today = datetime.now(timezone.utc).date()
        if last_day != today:
            try:
                with psycopg.connect(os.environ["IGGW_DATABASE_URL"], autocommit=True) as conn, \
                        httpx.Client(timeout=30) as http:
                    log.info("ig cron: %s", daily(conn, http, publisher))
                last_day = today
            except Exception as e:
                log.warning("ig cron gagal: %s", type(e).__name__)
        if mode != "loop":
            return 0
        time.sleep(3600)


if __name__ == "__main__":
    sys.exit(main())
