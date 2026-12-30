"""Cron di dalam cost-gateway (ARCHITECTURE.md §6.2, §6.4, §6.7, §6.8).

Job (dijalankan thread latar tiap 60 dtk bila COSTGW_CRON=1; tiap job memakai pg_try_advisory_lock supaya
aman saat dua container hidup bersamaan ketika redeploy):
- sweeper      : reservasi LLM aktif yang lewat expires_at → settle SEBESAR ESTIMASI (status expired,
                 submit_state UNKNOWN), tanpa notifikasi; koreksi lewat rekonsiliasi.
- fx           : kurs USD→IDR harian ke fx_rates (sumber default: ECB via Frankfurter; JISDOR tidak punya
                 API resmi). Sekali per hari, mulai 10:00 WIB, juga saat start bila hari ini belum ada.
- fx_stale     : kurs terakhir > 3 hari → notifikasi operasional (maks. 1x per hari).
- rollover     : baris budget bulan berjalan belum ada → salin limit bulan sebelumnya + notifikasi admin
                 (reserve juga melakukannya sendiri sebagai cadangan, jadi pergantian bulan tidak memutus AI).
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

from .budget import _close, rollover_period
from .money import JAKARTA, period_of

log = logging.getLogger("cost_gateway.cron")

FX_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=IDR"
FX_STALE_DAYS = 3
LOCKS = {"sweeper": 710_001, "fx": 710_002, "fx_stale": 710_003, "weekly": 710_004, "balance": 710_005,
         "recon": 710_006, "rollover": 710_007}


def claim(conn: psycopg.Connection, job: str, run_key: str) -> bool:
    """True bila proses ini yang pertama menjalankan (job, run_key)."""
    return conn.execute("INSERT INTO cron_runs (job, run_key) VALUES (%s, %s) ON CONFLICT DO NOTHING "
                        "RETURNING 1", (job, run_key)).fetchone() is not None


def rollover_budgets(conn: psycopg.Connection, publisher: Publisher | None, now: datetime) -> list:
    period = period_of(now)
    created = rollover_period(conn, period)
    if created and publisher is not None:
        publisher.publish({"kind": "budget_rollover", "audience": "admin", "period": period,
                           "limits": [{"scope": s, "limit_idr": lim} for s, lim in created]})
    return created


# ------------------------------------------------------------------ sweeper (§6.4)
def sweep_expired(conn: psycopg.Connection) -> int:
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM budget_reservations WHERE status = 'active' AND expires_at < now() "
        "AND provider_job_id IS NULL AND service IN ('claude', 'deepseek', 'seedream', 'seedance') "
        "ORDER BY id").fetchall()]   # media tanpa id task (crash sebelum tersimpan) → estimasi, tidak gratis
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


# ------------------------------------------------------------------ saldo provider & rekonsiliasi (§6.8, §6.9)
LOW_BALANCE_USD = Decimal(os.environ.get("PROVIDER_LOW_BALANCE_USD", "5"))
LOW_BALANCE_DAYS = 7


def provider_balances(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Estimasi saldo prepaid = total top-up − total pemakaian (USD). Hanya service yang punya catatan top-up."""
    rows = conn.execute(
        "SELECT t.service, t.topup, coalesce(u.used, 0), coalesce(u.week, 0) FROM "
        "(SELECT service, sum(amount_usd) topup FROM credit_topups GROUP BY service) t "
        "LEFT JOIN (SELECT service, sum(cost_usd) used, "
        "           sum(cost_usd) FILTER (WHERE created_at > now() - interval '7 days') week "
        "           FROM usage_events GROUP BY service) u ON u.service = t.service ORDER BY t.service").fetchall()
    out = []
    for service, topup, used, week in rows:
        bal = Decimal(topup) - Decimal(used)
        per_day = Decimal(week) / 7
        out.append({"service": service, "balance_usd": bal, "topup_usd": Decimal(topup), "used_usd": Decimal(used),
                    "days_left": int(bal / per_day) if per_day > 0 else None})
    return out


def check_provider_balance(conn: psycopg.Connection, publisher: Publisher, today: date) -> list[str]:
    sent = []
    for b in provider_balances(conn):
        low = b["balance_usd"] < LOW_BALANCE_USD or (b["days_left"] is not None and b["days_left"] < LOW_BALANCE_DAYS)
        if not low:
            continue
        with conn.transaction():
            if not claim(conn, f"low_balance_{b['service']}", today.isoformat()):
                continue
            publisher.publish({"kind": "provider_low_balance", "audience": "admin", "service": b["service"],
                               "balance_usd": str(b["balance_usd"].quantize(Decimal("0.01"))),
                               "days_left": b["days_left"]})
        sent.append(b["service"])
    return sent


def reconcile_internal(conn: psycopg.Connection, publisher: Publisher, today: date, period: str | None = None) -> list:
    """§6.9 internal: budgets.spent_idr harus = SUM(usage_events.cost_idr) periode itu (total, per service, lead_cap=P0)."""
    from .money import period_of
    period = period or period_of()
    start = f"{period}-01"
    rows = conn.execute(
        "WITH u AS (SELECT service, priority, cost_idr FROM usage_events "
        "  WHERE created_at >= (%(s)s::date AT TIME ZONE 'Asia/Jakarta') "
        "    AND created_at < ((%(s)s::date + interval '1 month') AT TIME ZONE 'Asia/Jakarta')) "
        "SELECT b.scope, b.spent_idr, CASE b.scope WHEN 'total' THEN (SELECT coalesce(sum(cost_idr),0) FROM u) "
        "  WHEN 'lead_cap' THEN (SELECT coalesce(sum(cost_idr),0) FROM u WHERE priority = 'P0') "
        "  ELSE (SELECT coalesce(sum(cost_idr),0) FROM u WHERE service = b.scope) END "
        "FROM budgets b WHERE b.period = %(p)s ORDER BY b.lock_rank, b.scope", {"s": start, "p": period}).fetchall()
    diffs = [{"scope": sc, "budget_spent_idr": int(sp), "ledger_idr": int(lg)} for sc, sp, lg in rows if int(sp) != int(lg)]
    if diffs:
        with conn.transaction():
            if claim(conn, "recon_mismatch", today.isoformat()):
                publisher.publish({"kind": "recon_mismatch", "audience": "admin", "period": period, "diffs": diffs})
    return diffs


# ------------------------------------------------------------------ penjadwal
class Scheduler:
    def __init__(self, dsn: str, publisher: Publisher | None, *, fx_get=None):
        self.dsn, self.publisher, self.fx_get = dsn, publisher, fx_get
        self.last_fx_day: date | None = None
        self.last_stale_day: date | None = None
        self.last_balance_day: date | None = None
        self.last_recon_day: date | None = None
        self.last_rollover_period: str | None = None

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
            if self.last_rollover_period != period_of(now):
                done["rollover"] = self._locked(conn, "rollover", lambda: rollover_budgets(conn, self.publisher, now))
                if done["rollover"] is not None:
                    self.last_rollover_period = period_of(now)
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
                if self.last_balance_day != today and now.hour >= 9:
                    done["balance"] = self._locked(conn, "balance", lambda: check_provider_balance(conn, self.publisher, today))
                    self.last_balance_day = today
                if self.last_recon_day != today and now.hour >= 1:
                    done["recon"] = self._locked(conn, "recon", lambda: reconcile_internal(conn, self.publisher, today))
                    self.last_recon_day = today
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
