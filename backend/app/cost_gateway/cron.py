"""Cron di dalam cost-gateway (ARCHITECTURE.md §6.2, §6.4, §6.7, §6.8).

Job (dijalankan thread latar tiap 60 dtk bila COSTGW_CRON=1; tiap job memakai pg_try_advisory_lock supaya
aman saat dua container hidup bersamaan ketika redeploy):
- sweeper      : reservasi LLM aktif yang lewat expires_at → settle SEBESAR ESTIMASI (status expired,
                 submit_state UNKNOWN), tanpa notifikasi; koreksi lewat rekonsiliasi.
- fx           : kurs USD→IDR harian ke fx_rates (sumber default: ECB via Frankfurter; JISDOR tidak punya
                 API resmi). Sekali per hari, mulai 10:00 WIB, juga saat start bila hari ini belum ada.
- fx_stale     : kurs terakhir > 3 hari → notifikasi operasional (maks. 1x per hari).
- weekly       : ringkasan biaya 7 hari ke admin, Senin 08:00 WIB (dedupe via tabel cron_runs).
Belum: cek saldo provider (Anthropic tidak punya API saldo), rekonsiliasi malam.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable

import httpx
import psycopg

from app.core.notify import Publisher

from .budget import _close
from .money import JAKARTA

log = logging.getLogger("cost_gateway.cron")

FX_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=IDR"
FX_STALE_DAYS = 3
LOCKS = {"sweeper": 710_001, "fx": 710_002, "fx_stale": 710_003, "weekly": 710_004}


def claim(conn: psycopg.Connection, job: str, run_key: str) -> bool:
    """True bila proses ini yang pertama menjalankan (job, run_key)."""
    return conn.execute("INSERT INTO cron_runs (job, run_key) VALUES (%s, %s) ON CONFLICT DO NOTHING "
                        "RETURNING 1", (job, run_key)).fetchone() is not None


# ------------------------------------------------------------------ sweeper (§6.4)
def sweep_expired(conn: psycopg.Connection) -> int:
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM budget_reservations WHERE status = 'active' AND expires_at < now() "
        "AND provider_job_id IS NULL AND service IN ('claude', 'deepseek') ORDER BY id").fetchall()]
    n = 0
    for rid in ids:
        est = conn.execute("SELECT est_cost_usd FROM budget_reservations WHERE id = %s", (rid,)).fetchone()[0]
        try:
            _close(conn, rid, actual_cost_usd=Decimal(est), status="expired", submit_state="UNKNOWN",
                   usage={"stop_reason": "expired_estimate"})
            n += 1
        except Exception as e:  # sudah ditutup proses lain di antara SELECT dan _close
            log.info("sweeper lewati reservasi %s: %s", rid, type(e).__name__)
    return n


# ------------------------------------------------------------------ kurs (§6.8)
def fetch_fx(get: Callable[[str], Any] | None = None) -> tuple[date, Decimal, str]:
    get = get or (lambda url: httpx.get(url, timeout=15))
    r = get(FX_URL)
    r.raise_for_status()
    d = r.json()
    rate = Decimal(str(d["rates"]["IDR"]))
    if not Decimal(5000) < rate < Decimal(50000):  # pengaman data rusak
        raise ValueError(f"kurs tidak masuk akal: {rate}")
    return date.fromisoformat(d["date"]), rate, "ECB"


def save_fx(conn: psycopg.Connection, fx_date: date, rate: Decimal, source: str) -> None:
    conn.execute("INSERT INTO fx_rates (date, usd_idr, source) VALUES (%s, %s, %s) "
                 "ON CONFLICT (date) DO UPDATE SET usd_idr = EXCLUDED.usd_idr, source = EXCLUDED.source, "
                 "fetched_at = now()", (fx_date, rate, source))


def check_fx_stale(conn: psycopg.Connection, publisher: Publisher, today: date) -> bool:
    """Maks. sekali per hari (cron_runs)."""
    row = conn.execute("SELECT max(date) FROM fx_rates").fetchone()
    last = row[0] if row else None
    if last is not None and (today - last).days <= FX_STALE_DAYS:
        return False
    with conn.transaction():
        if not claim(conn, "fx_stale", today.isoformat()):
            return False
        publisher.publish({"kind": "fx_stale", "audience": "admin", "last_date": last.isoformat() if last else None,
                           "days": (today - last).days if last else None})
    return True


# ------------------------------------------------------------------ ringkasan mingguan (§6.7)
def weekly_summary(conn: psycopg.Connection, publisher: Publisher, now: datetime) -> bool:
    week = now.strftime("%G-W%V")

    def group(col: str) -> list[dict]:
        return [{"key": k, "calls": c, "cost_idr": int(i)} for k, c, i in conn.execute(
            f"SELECT coalesce({col}, '-'), count(*), coalesce(sum(cost_idr), 0) FROM usage_events "
            "WHERE created_at >= now() - interval '7 days' GROUP BY 1 ORDER BY 3 DESC, 1").fetchall()]

    by_service = group("service")
    ev = {"kind": "weekly_cost", "audience": "admin", "week": week,
          "total_idr": sum(r["cost_idr"] for r in by_service), "by_service": by_service,
          "by_agent": group("agent")}
    with conn.transaction():  # publish gagal → klaim batal → dicoba lagi tick berikutnya
        if not claim(conn, "weekly_summary", week):
            return False
        publisher.publish(ev)
    return True


# ------------------------------------------------------------------ penjadwal
class Scheduler:
    def __init__(self, dsn: str, publisher: Publisher | None, *, fx_get=None):
        self.dsn, self.publisher, self.fx_get = dsn, publisher, fx_get
        self.last_fx_day: date | None = None
        self.last_stale_day: date | None = None

    def _locked(self, conn: psycopg.Connection, job: str, fn: Callable[[], Any]) -> Any:
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCKS[job],)).fetchone()[0]:
            return None
        try:
            return fn()
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCKS[job],))

    def tick(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(tz=JAKARTA)
        today = now.date()
        done: dict[str, Any] = {}
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            done["sweeper"] = self._locked(conn, "sweeper", lambda: sweep_expired(conn))
            have_today = conn.execute("SELECT 1 FROM fx_rates WHERE (fetched_at AT TIME ZONE 'Asia/Jakarta')::date = %s",
                                      (today,)).fetchone()
            if self.last_fx_day != today and (now.hour >= 10 or not have_today):
                def fx() -> str:
                    d, rate, src = fetch_fx(self.fx_get)
                    save_fx(conn, d, rate, src)
                    return f"{d} {rate} {src}"
                try:
                    done["fx"] = self._locked(conn, "fx", fx)
                    self.last_fx_day = today
                except Exception as e:  # coba lagi tick berikutnya; basi → alert
                    log.warning("ambil kurs gagal: %s", type(e).__name__)
            if self.publisher is not None:
                if self.last_stale_day != today:
                    done["fx_stale"] = self._locked(conn, "fx_stale",
                                                    lambda: check_fx_stale(conn, self.publisher, today))
                    self.last_stale_day = today
                if now.weekday() == 0 and now.hour >= 8:
                    done["weekly"] = self._locked(conn, "weekly", lambda: weekly_summary(conn, self.publisher, now))
        return done


def start_background(dsn: str, publisher: Publisher | None, interval_s: int = 60) -> threading.Thread | None:
    if os.environ.get("COSTGW_CRON") != "1":
        return None
    sched = Scheduler(dsn, publisher)

    def loop() -> None:
        while True:
            try:
                sched.tick()
            except Exception as e:
                log.warning("cron tick gagal: %s", type(e).__name__)
            time.sleep(interval_s)

    t = threading.Thread(target=loop, name="costgw-cron", daemon=True)
    t.start()
    log.info("cron cost-gateway aktif")
    return t
