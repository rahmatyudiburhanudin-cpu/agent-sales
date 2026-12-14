"""Alert budget 80% / 100% (ARCHITECTURE.md §6.7).

- Ambang dihitung dari spent_idr + reserved_idr.
- Sekali per periode per scope: dedupe di sumber lewat kolom alert_80_sent_at / alert_100_sent_at.
- Panggilan yang DITOLAK karena budget (BudgetExceeded) juga memicu alert 100% untuk scope itu
  (blocked=True), walau pemakaian belum persis 100% (P1 ditolak bila proyeksi melewati limit).
- Baris dikunci SELECT … FOR UPDATE ORDER BY lock_rank lalu di-UPDATE per id (aturan §6.3).
- Publish terjadi DI DALAM transaksi: bila XADD gagal, penanda tidak tersimpan dan alert dicoba lagi
  di panggilan berikutnya (at-least-once; duplikat hanya bila commit gagal setelah XADD).
"""
from __future__ import annotations

from typing import Any

import psycopg

from app.core.notify import Publisher

from .money import period_of


def check_budget_alerts(conn: psycopg.Connection, publisher: Publisher, *, blocked_scope: str | None = None,
                        period: str | None = None) -> list[dict[str, Any]]:
    period = period or period_of()
    events: list[dict[str, Any]] = []
    with conn.transaction():
        rows = conn.execute(
            "SELECT id, scope, limit_idr, spent_idr, reserved_idr, alert_80_sent_at, alert_100_sent_at "
            "FROM budgets WHERE period = %s ORDER BY lock_rank, id FOR UPDATE", (period,)).fetchall()
        for bid, scope, limit_idr, spent, reserved, a80, a100 in rows:
            used = spent + reserved
            hit100 = limit_idr > 0 and used >= limit_idr
            blocked = scope == blocked_scope
            if a100 is None and (hit100 or blocked):
                conn.execute("UPDATE budgets SET alert_100_sent_at = now(), "
                             "alert_80_sent_at = coalesce(alert_80_sent_at, now()) WHERE id = %s", (bid,))
                events.append(_event(scope, period, 100, limit_idr, used, blocked))
            elif a80 is None and limit_idr > 0 and used * 100 >= limit_idr * 80:
                conn.execute("UPDATE budgets SET alert_80_sent_at = now() WHERE id = %s", (bid,))
                events.append(_event(scope, period, 80, limit_idr, used, False))
        for ev in events:
            publisher.publish(ev)
    return events


def _event(scope: str, period: str, threshold: int, limit_idr: int, used_idr: int, blocked: bool) -> dict:
    return {"kind": "budget_alert", "audience": "admin", "scope": scope, "period": period,
            "threshold": threshold, "limit_idr": limit_idr, "used_idr": used_idr, "blocked": blocked}


EST_RATIO_MAX = 3.0


def check_estimate(conn: psycopg.Connection, publisher: Publisher, usage_event_id: int) -> dict | None:
    """Alert estimasi meleset (§6.3): rasio token input aktual/estimasi > 3x atau < 1/3.

    Yang dibandingkan token INPUT, bukan biaya: estimasi biaya memakai max_tokens untuk output (batas atas),
    jadi rasio biaya hampir selalu < 1/3 dan akan spam. Salah unit price_rates juga tidak terlihat dari rasio
    biaya (estimasi & aktual memakai tarif yang sama). Yang tertangkap: chars_per_token salah / prompt berubah.
    Maks. sekali per hari per agent (tabel cron_runs).
    """
    row = conn.execute(
        "SELECT e.input_tokens, r.est_input_tokens, coalesce(r.agent, '-'), r.model FROM usage_events e "
        "JOIN budget_reservations r ON r.id = e.reservation_id WHERE e.id = %s", (usage_event_id,)).fetchone()
    if row is None or not row[0] or not row[1]:
        return None
    actual, est, agent, model = row
    ratio = actual / est
    if 1 / EST_RATIO_MAX <= ratio <= EST_RATIO_MAX:
        return None
    ev = {"kind": "estimate_miss", "audience": "admin", "agent": agent, "model": model,
          "est_input_tokens": est, "actual_input_tokens": actual, "ratio": round(ratio, 2)}
    with conn.transaction():
        claimed = conn.execute(
            "INSERT INTO cron_runs (job, run_key) VALUES ('estimate_miss', %s || ':' || "
            "to_char(now() AT TIME ZONE 'Asia/Jakarta', 'YYYY-MM-DD')) ON CONFLICT DO NOTHING RETURNING 1",
            (agent,)).fetchone()
        if claimed is None:
            return None
        publisher.publish(ev)
    return ev
