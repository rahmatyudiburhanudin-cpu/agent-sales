"""Operasi admin cost-gateway (ARCHITECTURE.md §4.6: api tidak pernah menulis budgets langsung).

set_budget_limit: ubah/buat limit budget periode berjalan. Baris dikunci FOR UPDATE (satu baris),
alert 80%/100% di-reset bila pemakaian sudah di bawah ambang limit baru, dan dicatat di audit_log.
"""
from __future__ import annotations

import json
from typing import Any

import psycopg

from .money import period_of

LOCK_RANK = {"total": 1, "claude": 2, "deepseek": 2, "seedance": 2, "lead_cap": 3}
MAX_LIMIT_IDR = 100_000_000  # pengaman salah ketik (Rp100 juta per scope per bulan)


class InvalidBudget(ValueError):
    pass


def set_budget_limit(conn: psycopg.Connection, *, scope: str, limit_idr: int, admin_user_id: int,
                     period: str | None = None) -> dict[str, Any]:
    if scope not in LOCK_RANK:
        raise InvalidBudget(f"scope tidak dikenal: {scope}")
    if not 0 <= limit_idr <= MAX_LIMIT_IDR:
        raise InvalidBudget(f"limit harus 0 – {MAX_LIMIT_IDR}")
    period = period or period_of()
    with conn.transaction():
        row = conn.execute("SELECT id, limit_idr, spent_idr, reserved_idr FROM budgets "
                           "WHERE scope = %s AND period = %s FOR UPDATE", (scope, period)).fetchone()
        if row is None:
            bid = conn.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES (%s,%s,%s,%s) "
                               "RETURNING id", (scope, LOCK_RANK[scope], period, limit_idr)).fetchone()[0]
            old, used = None, 0
        else:
            bid, old, spent, reserved = row
            used = spent + reserved
            conn.execute(
                "UPDATE budgets SET limit_idr = %s, "
                "alert_80_sent_at = CASE WHEN %s < %s * 0.8 THEN NULL ELSE alert_80_sent_at END, "
                "alert_100_sent_at = CASE WHEN %s < %s THEN NULL ELSE alert_100_sent_at END "
                "WHERE id = %s", (limit_idr, used, limit_idr, used, limit_idr, bid))
        conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                     "VALUES (%s, 'budget_limit_set', 'budget', %s, %s)",
                     (f"user:{admin_user_id}", bid,
                      json.dumps({"scope": scope, "period": period, "old_limit_idr": old, "new_limit_idr": limit_idr})))
    return {"scope": scope, "period": period, "old_limit_idr": old, "limit_idr": limit_idr, "used_idr": used}
