"""Operasi admin cost-gateway (ARCHITECTURE.md §4.6: api tidak pernah menulis budgets langsung).

set_budget_limit: ubah/buat limit budget periode berjalan. Baris dikunci FOR UPDATE (satu baris),
alert 80%/100% di-reset bila pemakaian sudah di bawah ambang limit baru, dan dicatat di audit_log.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import psycopg

from .money import period_of

LOCK_RANK = {"total": 1, "claude": 2, "deepseek": 2, "seedance": 2, "image": 2, "video": 2, "lead_cap": 3}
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


# ------------------------------------------------------------------ markup kurs, harga, adjustment (§6.2, §6.9)
MAX_FX_MARKUP = Decimal("0.20")
MAX_ADJUSTMENT_USD = Decimal("1000")
SERVICES = ("claude", "deepseek", "seedance")
UNITS = ("input_token", "output_token", "cache_read", "cache_write", "image", "video_token", "second")


def _audit(conn: psycopg.Connection, admin_user_id: int, action: str, subject_type: str, subject_id, data: dict) -> None:
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) VALUES (%s,%s,%s,%s,%s)",
                 (f"user:{admin_user_id}", action, subject_type, subject_id, json.dumps(data, default=str)))


def set_fx_markup(conn: psycopg.Connection, *, value: Decimal, admin_user_id: int) -> dict[str, Any]:
    value = Decimal(value)
    if not Decimal(0) <= value <= MAX_FX_MARKUP:
        raise InvalidBudget(f"markup harus 0 – {MAX_FX_MARKUP} (0–20%)")
    with conn.transaction():
        old = conn.execute("SELECT value FROM cost_settings WHERE key = 'fx_markup' FOR UPDATE").fetchone()
        conn.execute("INSERT INTO cost_settings (key, value) VALUES ('fx_markup', %s) ON CONFLICT (key) DO UPDATE "
                     "SET value = EXCLUDED.value, updated_at = now()", (value,))
        _audit(conn, admin_user_id, "fx_markup_set", "cost_settings", None,
               {"old": old[0] if old else None, "new": value})
    return {"old": str(old[0]) if old else None, "fx_markup": str(value)}


def set_price(conn: psycopg.Connection, *, service: str, model: str, unit: str, unit_basis: str, price_usd: Decimal,
              admin_user_id: int, variant: str = "") -> dict[str, Any]:
    """Tarif baru berlaku sekarang; tarif lama ditutup (effective_to) — riwayat tetap ada untuk audit biaya."""
    if service not in SERVICES or unit not in UNITS or unit_basis not in ("per_unit", "per_1m"):
        raise InvalidBudget("service/unit/unit_basis tidak dikenal")
    price_usd = Decimal(price_usd)
    if price_usd < 0 or price_usd > 1000:
        raise InvalidBudget("harga tidak masuk akal")
    with conn.transaction():
        old = conn.execute("UPDATE price_rates SET effective_to = now() WHERE service=%s AND model=%s AND unit=%s "
                           "AND variant=%s AND effective_to IS NULL RETURNING price_usd, unit_basis",
                           (service, model, unit, variant)).fetchone()
        rid = conn.execute("INSERT INTO price_rates (service, model, unit, unit_basis, variant, price_usd, effective_from) "
                           "VALUES (%s,%s,%s,%s,%s,%s, now()) RETURNING id",
                           (service, model, unit, unit_basis, variant, price_usd)).fetchone()[0]
        _audit(conn, admin_user_id, "price_set", "price_rates", rid,
               {"service": service, "model": model, "unit": unit, "old": old, "new": [price_usd, unit_basis]})
    return {"id": rid, "old": [str(old[0]), old[1]] if old else None, "price_usd": str(price_usd)}


def record_adjustment(conn: psycopg.Connection, *, service: str, amount_usd: Decimal, note: str,
                      admin_user_id: int) -> dict[str, Any]:
    """Selisih rekonsiliasi provider (§6.9): usage_events kind=adjustment, attribution=unattributed, ikut
    menambah spent budget total & service periode berjalan (kunci FOR UPDATE ORDER BY lock_rank)."""
    from .money import current_fx_markup, latest_fx, usd_to_idr
    if service not in SERVICES:
        raise InvalidBudget(f"service tidak dikenal: {service}")
    amount_usd = Decimal(amount_usd)
    if amount_usd == 0 or abs(amount_usd) > MAX_ADJUSTMENT_USD:
        raise InvalidBudget(f"nominal harus ≠ 0 dan ≤ ${MAX_ADJUSTMENT_USD}")
    if not note.strip():
        raise InvalidBudget("catatan wajib diisi (sumber selisih)")
    with conn.transaction():
        fx, markup = latest_fx(conn), current_fx_markup(conn)
        idr = usd_to_idr(abs(amount_usd), fx, markup) * (1 if amount_usd > 0 else -1)
        ids = [r[0] for r in conn.execute("SELECT id FROM budgets WHERE period = %s AND scope = ANY(%s) "
                                          "ORDER BY lock_rank FOR UPDATE",
                                          (period_of(), ["total", service])).fetchall()]
        for bid in ids:
            conn.execute("UPDATE budgets SET spent_idr = spent_idr + %s WHERE id = %s", (idr, bid))
        eid = conn.execute(
            "INSERT INTO usage_events (kind, attribution, service, model, cost_usd, fx_rate, fx_markup, cost_idr) "
            "VALUES ('adjustment', 'unattributed', %s, 'rekonsiliasi', %s, %s, %s, %s) RETURNING id",
            (service, amount_usd, fx, markup, idr)).fetchone()[0]
        _audit(conn, admin_user_id, "usage_adjustment", "usage_event", eid,
               {"service": service, "amount_usd": amount_usd, "cost_idr": idr, "note": note.strip()[:200]})
    return {"usage_event_id": eid, "cost_idr": idr, "budgets_updated": len(ids)}


def record_topup(conn: psycopg.Connection, *, service: str, amount_usd: Decimal, amount_idr: int, reference: str,
                 admin_user_id: int) -> dict[str, Any]:
    """Top-up kredit prepaid (§6.8) → dasar estimasi saldo provider & rekonsiliasi tagihan."""
    if service not in SERVICES:
        raise InvalidBudget(f"service tidak dikenal: {service}")
    amount_usd = Decimal(amount_usd)
    if not Decimal(0) < amount_usd <= Decimal(10_000) or not 0 < int(amount_idr) <= 200_000_000:
        raise InvalidBudget("nominal top-up tidak masuk akal")
    with conn.transaction():
        tid = conn.execute("INSERT INTO credit_topups (service, amount_usd, amount_idr, paid_at, reference) "
                           "VALUES (%s,%s,%s, now(), %s) RETURNING id",
                           (service, amount_usd, int(amount_idr), reference[:100] or None)).fetchone()[0]
        _audit(conn, admin_user_id, "credit_topup", "credit_topup", tid,
               {"service": service, "amount_usd": amount_usd, "amount_idr": int(amount_idr)})
    return {"id": tid, "service": service, "amount_usd": str(amount_usd), "amount_idr": int(amount_idr)}
