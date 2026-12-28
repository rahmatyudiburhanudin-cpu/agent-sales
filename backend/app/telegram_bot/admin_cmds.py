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


AUTOPILOT_HELP = ("Autopilot balasan DM/komentar:\n"
                  "/autopilot — status\n"
                  "/autopilot on — pertanyaan umum dibalas otomatis (setelah jeda, bisa diambil alih)\n"
                  "/autopilot off — TOMBOL DARURAT: semua balasan kembali disetujui manual\n"
                  "/autopilot jeda <detik> — jeda sebelum terkirim (30–900, default 90)\n"
                  "/autopilot komentar on|off — komentar IG dibalas otomatis (template) di kolom komentar (default on); off = darurat")


def autopilot_text(st: dict) -> str:
    on = "🟢 AKTIF" if st.get("enabled") else "🔴 MATI (semua balasan manual)"
    com = "🟢 AKTIF" if st.get("comments_auto") else "🔴 MATI (balasan komentar disetujui manual)"
    lines = [f"🤖 Autopilot balasan DM: {on}", f"💬 Komentar dibalas otomatis (template): {com}",
             f"Jeda pembatalan: {st.get('delay_s')} detik",
             f"Batas otomatis per customer: {st.get('daily_cap_per_lead')}x / 24 jam"]
    if "auto_sent_24h" in st:
        lines.append(f"24 jam terakhir: {st['auto_sent_24h']} terkirim otomatis · {st.get('held_24h', 0)} diambil alih")
    lines += ["", "Otomatis: salam, tanya layanan/lokasi/jam/portofolio, harga dari knowledge.",
              "Selalu ke sales: keluhan, minta demo/penawaran, di luar knowledge, angka/klaim tak dikenal.",
              "Komentar: dibalas di kolom komentar dengan template (tanpa AI penulis). Penting → ajakan DM + notifikasi ke sales. Spam diabaikan."]
    return "\n".join(lines)


async def autopilot_cmd(api: "ApiClient", tg: int, args: list[str]) -> str:
    try:
        if not args:
            return autopilot_text(await api.autopilot(tg)) + "\n\n" + AUTOPILOT_HELP
        cmd = args[0].lower()
        if cmd in ("on", "off"):
            st = await api.set_autopilot(tg, enabled=(cmd == "on"))
            return autopilot_text(st)
        if cmd == "komentar" and len(args) == 2 and args[1].lower() in ("on", "off"):
            return autopilot_text(await api.set_autopilot(tg, comments_auto=(args[1].lower() == "on")))
        if cmd == "jeda" and len(args) == 2 and args[1].isdigit():
            return autopilot_text(await api.set_autopilot(tg, delay_s=int(args[1])))
    except Exception as e:  # noqa: BLE001
        return _err(e, tg)
    return AUTOPILOT_HELP
