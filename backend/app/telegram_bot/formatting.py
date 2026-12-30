"""Format pesan bot (fungsi murni, mudah dites)."""
from __future__ import annotations

from typing import Any

SCOPE_LABEL = {"total": "Total", "claude": "Claude", "deepseek": "DeepSeek", "seedance": "Seedance",
               "image": "Gambar", "video": "Video", "lead_cap": "Lead (P0)"}
KIND_LABEL = {"llm": "Teks (LLM)", "image": "Gambar", "video": "Video"}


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

    if s.get("month_by_kind"):
        lines.extend(["", "Bulan ini per jenis:"])
        for k in s["month_by_kind"]:
            extra = {"llm": f"{k['input_tokens'] + k['output_tokens']:,} token".replace(",", "."),
                     "image": f"{k['images']} gambar",
                     "video": f"±{k['video_seconds']} detik video"}.get(k["kind"], "")
            lines.append(f"  {KIND_LABEL.get(k['kind'], k['kind'])}: {rupiah(k['cost_idr'])} · {k['calls']}x · {extra}")
    section("Hari ini per layanan:", s["today_by_service"])
    section("Bulan ini per layanan:", s["month_by_service"])
    section("Bulan ini per agent:", s["month_by_agent"])
    if s.get("balances"):
        lines.extend(["", "Estimasi saldo provider (top-up − pemakaian):"])
        lines += [f"  {b['service']}: ${b['balance_usd']}" for b in s["balances"]]
    if s.get("fx"):
        lines.extend(["", f"Kurs: {s['fx']['usd_idr']} per USD ({s['fx']['date']}, sebelum markup)"])
    return "\n".join(lines)


SCOPE_ALIAS = {"total": "total", "claude": "claude", "deepseek": "deepseek", "kenari": "deepseek",
               "lead": "lead_cap", "lead_cap": "lead_cap", "p0": "lead_cap",
               "gambar": "image", "image": "image", "video": "video"}
SETLIMIT_HELP = ("Format: /setlimit <scope> <nominal>\n"
                 "scope: total, claude, deepseek, gambar, video, lead\n"
                 "nominal: 500000, 500.000, 500rb, 500k, 1jt, 1,5jt\n"
                 "Contoh: /setlimit total 500rb")


def parse_amount(text: str) -> int | None:
    """'500rb' → 500000, '1,5jt' → 1500000, '500.000' → 500000. None bila tidak valid."""
    t = text.strip().lower().replace("rp", "").replace(" ", "")
    mult = 1
    for suffix, m in (("juta", 1_000_000), ("jt", 1_000_000), ("ribu", 1_000), ("rb", 1_000), ("k", 1_000)):
        if t.endswith(suffix):
            t, mult = t[: -len(suffix)], m
            break
    if not t:
        return None
    if mult == 1:
        t = t.replace(".", "").replace(",", "")
        return int(t) if t.isdigit() else None
    t = t.replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return int(round(v * mult)) if v >= 0 else None


def parse_setlimit(args: list[str]) -> tuple[str, int] | None:
    if len(args) != 2:
        return None
    scope = SCOPE_ALIAS.get(args[0].lower())
    amount = parse_amount(args[1])
    if scope is None or amount is None:
        return None
    return scope, amount


def not_registered(telegram_user_id: int) -> str:
    return (f"⛔ Akun Telegram ini belum terdaftar.\nID kamu: {telegram_user_id}\n"
            "Minta admin mendaftarkan ID ini, lalu coba lagi.")
