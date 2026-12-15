"""Perintah admin biaya: /markup dan /adjust (§6.2, §6.9). Eksekusi oleh cost-gateway lewat api (cek role admin)."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

import httpx

from .formatting import not_registered, rupiah

if TYPE_CHECKING:
    from .main import ApiClient

MARKUP_HELP = "Format: /markup <persen>  — contoh: /markup 3%  atau  /markup 3  (= 3%, maks 20%)"
TOPUP_HELP = ("Format: /topup <claude|deepseek> <USD> <Rupiah dibayar> [referensi]\n"
              "Contoh: /topup claude 20 340000 INV-2026-12-15")
ADJUST_HELP = ("Format: /adjust <claude|deepseek> <USD> <catatan>\n"
               "Contoh: /adjust deepseek 0.25 selisih console DeepSeek minggu 51\n"
               "Nilai negatif untuk koreksi turun, mis. /adjust claude -0.10 kelebihan catat")


def parse_markup(arg: str) -> Decimal | None:
    t = arg.strip().replace(",", ".")
    pct = t.endswith("%")
    try:
        v = Decimal(t.rstrip("%"))
    except InvalidOperation:
        return None
    if pct or v >= 1:
        v = v / 100
    return v if Decimal(0) <= v <= Decimal("0.2") else None


def _err(e: Exception, tg: int) -> str:
    from .main import ApiError
    if isinstance(e, ApiError):
        if e.error == "NOT_REGISTERED":
            return not_registered(tg)
        if e.status == 403:
            return "⛔ Hanya admin yang boleh memakai perintah ini."
        if e.status == 422:
            return "⚠️ Nilai ditolak (cek format, batas nominal, atau kurs belum tersedia)."
    if isinstance(e, httpx.HTTPError):
        return "⚠️ Server tidak bisa dihubungi. Perubahan BELUM tersimpan."
    return "⚠️ Server bermasalah, coba lagi."


async def markup_cmd(api: "ApiClient", tg: int, args: list[str]) -> str:
    v = parse_markup(args[0]) if len(args) == 1 else None
    if v is None:
        return MARKUP_HELP
    try:
        r = await api.set_markup(tg, v)
    except Exception as e:  # noqa: BLE001
        return _err(e, tg)
    old = f"{Decimal(r['old']) * 100:.1f}%" if r.get("old") else "-"
    return (f"✅ Markup kurs: {old} → {Decimal(r['fx_markup']) * 100:.1f}%\n"
            "Berlaku untuk panggilan AI berikutnya. Tercatat di audit log.")


async def adjust_cmd(api: "ApiClient", tg: int, args: list[str]) -> str:
    if len(args) < 3 or args[0].lower() not in ("claude", "deepseek"):
        return ADJUST_HELP
    try:
        amount = Decimal(args[1].replace(",", "."))
    except InvalidOperation:
        return ADJUST_HELP
    note = " ".join(args[2:])
    try:
        r = await api.adjust(tg, args[0].lower(), amount, note)
    except Exception as e:  # noqa: BLE001
        return _err(e, tg)
    sign = "+" if r["cost_idr"] >= 0 else "−"
    return (f"✅ Adjustment {args[0].lower()} ${amount} ({sign}{rupiah(abs(r['cost_idr']))}) dicatat di ledger.\n"
            f"Budget total & {args[0].lower()} bulan ini ikut disesuaikan. Cek: /cost")


async def topup_cmd(api: "ApiClient", tg: int, args: list[str]) -> str:
    if len(args) < 3 or args[0].lower() not in ("claude", "deepseek"):
        return TOPUP_HELP
    try:
        usd = Decimal(args[1].replace(",", "."))
        idr = int(args[2].replace(".", "").replace(",", ""))
    except (InvalidOperation, ValueError):
        return TOPUP_HELP
    try:
        await api.topup(tg, args[0].lower(), usd, idr, " ".join(args[3:]))
    except Exception as e:  # noqa: BLE001
        return _err(e, tg)
    return (f"✅ Top-up {args[0].lower()} ${usd} ({rupiah(idr)}) dicatat. "
            "Estimasi saldo terlihat di /cost; alert dikirim bila saldo menipis.")
