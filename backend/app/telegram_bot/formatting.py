"""Format pesan bot (fungsi murni, mudah dites)."""
from __future__ import annotations

from typing import Any

SCOPE_LABEL = {"total": "Total", "claude": "Claude", "deepseek": "DeepSeek", "seedance": "Seedance",
               "lead_cap": "Lead (P0)"}


def rupiah(n: int) -> str:
    return "Rp" + f"{int(n):,}".replace(",", ".")


def _bar(used: int, limit: int, width: int = 10) -> str:
    if limit <= 0:
        return "░" * width
    filled = min(width, round(used / limit * width))
    return "█" * filled + "░" * (width - filled)


def format_cost(s: dict[str, Any]) -> str:
    lines = [f"💰 Biaya AI — periode {s['period']}", ""]
    if not s["budgets"]:
        lines.append("⚠️ Budget periode ini belum diisi (cost-gateway akan menolak semua panggilan).")
    for b in s["budgets"]:
        used = b["spent_idr"] + b["reserved_idr"]
        pct = (used / b["limit_idr"] * 100) if b["limit_idr"] else 0
        warn = " ⛔" if pct >= 100 else (" ⚠️" if pct >= 80 else "")
        lines.append(f"{SCOPE_LABEL.get(b['scope'], b['scope'])}: {rupiah(used)} / {rupiah(b['limit_idr'])} "
                     f"({pct:.1f}%){warn}")
        lines.append(f"  {_bar(used, b['limit_idr'])}" + (f"  (ditahan {rupiah(b['reserved_idr'])})"
                                                         if b["reserved_idr"] else ""))

    def section(title: str, rows: list[dict[str, Any]]) -> None:
        lines.extend(["", title])
        if not rows:
            lines.append("  (belum ada pemakaian)")
        for r in rows:
            lines.append(f"  {r['key']}: {rupiah(r['cost_idr'])} · {r['calls']}x · ${r['cost_usd']}")

    section("Hari ini per layanan:", s["today_by_service"])
    section("Bulan ini per layanan:", s["month_by_service"])
    section("Bulan ini per agent:", s["month_by_agent"])
    if s.get("fx"):
        lines.extend(["", f"Kurs: {s['fx']['usd_idr']} per USD ({s['fx']['date']}, sebelum markup)"])
    return "\n".join(lines)


def not_registered(telegram_user_id: int) -> str:
    return (f"⛔ Akun Telegram ini belum terdaftar.\nID kamu: {telegram_user_id}\n"
            "Minta admin mendaftarkan ID ini, lalu coba lagi.")
