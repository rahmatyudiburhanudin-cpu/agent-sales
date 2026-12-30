"""Ringkasan biaya untuk perintah /cost (ARCHITECTURE.md §6 Usage & Cost, MVP).

Hanya membaca (api_role punya SELECT pada budgets, usage_events, fx_rates). Waktu = Asia/Jakarta.
"""
from __future__ import annotations

from typing import Any

import psycopg

from app.cost_gateway.money import period_of

_TODAY = "date_trunc('day', now() AT TIME ZONE 'Asia/Jakarta') AT TIME ZONE 'Asia/Jakarta'"
_MONTH = "date_trunc('month', now() AT TIME ZONE 'Asia/Jakarta') AT TIME ZONE 'Asia/Jakarta'"


def _group(conn: psycopg.Connection, column: str, since: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT coalesce({column}, '-'), count(*), coalesce(sum(cost_idr), 0), coalesce(sum(cost_usd), 0) "
        f"FROM usage_events WHERE created_at >= {since} GROUP BY 1 ORDER BY 3 DESC, 1").fetchall()
    return [{"key": k, "calls": n, "cost_idr": int(idr), "cost_usd": str(usd)} for k, n, idr, usd in rows]


def _balances(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Estimasi saldo prepaid: total top-up − total pemakaian (USD), hanya service yang punya catatan top-up."""
    rows = conn.execute(
        "SELECT t.service, t.topup - coalesce((SELECT sum(cost_usd) FROM usage_events u WHERE u.service = t.service), 0) "
        "FROM (SELECT service, sum(amount_usd) topup FROM credit_topups GROUP BY service) t ORDER BY 1").fetchall()
    return [{"service": sv, "balance_usd": str(round(b, 2))} for sv, b in rows]


# jenis pemakaian untuk laporan: teks (LLM), gambar, video — dipisah sesuai permintaan (MEDIA_ARCHITECTURE §8)
KIND_SQL = "CASE service WHEN 'seedream' THEN 'image' WHEN 'seedance' THEN 'video' ELSE 'llm' END"
VIDEO_TOKENS_PER_SECOND = 21_600   # 720p 9:16 (perkiraan detik dari video_token)


def usage_by_kind(conn: psycopg.Connection, since: str = _MONTH) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT {KIND_SQL}, count(*), coalesce(sum(cost_idr), 0), coalesce(sum(cost_usd), 0), "
        f"coalesce(sum(input_tokens), 0), coalesce(sum(output_tokens), 0), "
        f"coalesce(sum(quantity) FILTER (WHERE unit = 'image'), 0), "
        f"coalesce(sum(quantity) FILTER (WHERE unit = 'video_token'), 0) "
        f"FROM usage_events WHERE created_at >= {since} AND kind = 'usage' GROUP BY 1").fetchall()
    by = {r[0]: r for r in rows}
    out = []
    for k in ("llm", "image", "video"):
        _k, calls, idr, usd, tin, tout, imgs, vtok = by.get(k, (k, 0, 0, 0, 0, 0, 0, 0))
        out.append({"kind": k, "calls": calls, "cost_idr": int(idr), "cost_usd": str(usd),
                    "input_tokens": int(tin), "output_tokens": int(tout), "images": int(imgs),
                    "video_tokens": int(vtok), "video_seconds": int(vtok) // VIDEO_TOKENS_PER_SECOND})
    return out


def cost_summary(conn: psycopg.Connection) -> dict[str, Any]:
    period = period_of()
    budgets = [
        {"scope": s, "limit_idr": lim, "spent_idr": spent, "reserved_idr": res}
        for s, lim, spent, res in conn.execute(
            "SELECT scope, limit_idr, spent_idr, reserved_idr FROM budgets WHERE period = %s "
            "ORDER BY lock_rank, scope", (period,)).fetchall()
    ]
    fx = conn.execute("SELECT date, usd_idr FROM fx_rates ORDER BY date DESC LIMIT 1").fetchone()
    return {
        "period": period,
        "budgets": budgets,
        "today_by_service": _group(conn, "service", _TODAY),
        "month_by_service": _group(conn, "service", _MONTH),
        "month_by_agent": _group(conn, "agent", _MONTH),
        "month_by_kind": usage_by_kind(conn),
        "fx": {"date": fx[0].isoformat(), "usd_idr": str(fx[1])} if fx else None,
        "balances": _balances(conn),
    }
