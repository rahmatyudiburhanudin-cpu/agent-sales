"""Approval konten lewat Telegram (§5, §7): Setujui / Revisi / Tolak, dengan konfirmasi.

Callback data (≤ 64 byte), h = 16 hex pertama payload_hash (tombol lama/dipalsukan ditolak api):
    apv|<id>|view|<h>    tampilkan ulang
    apv|<id>|ok|<h>      layar konfirmasi setujui        apd|<id>|approve|<h>   eksekusi
    apv|<id>|no|<h>      layar konfirmasi tolak          apd|<id>|reject|<h>    eksekusi
    apv|<id>|rev|<h>     minta catatan revisi (pesan berikutnya dari user = catatan)
Isi yang ditampilkan SELALU diambil dari api (payload yang di-hash), bukan dari event stream.
"""
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import httpx

from .formatting import not_registered

if TYPE_CHECKING:
    from .main import ApiClient

Rows = list[list[tuple[str, str]]]
STATUS_LABEL = {"APPROVED": "✅ Disetujui", "REJECTED": "❌ Ditolak", "REVISION": "✏️ Diminta revisi",
                "STALE": "⚠️ Kedaluwarsa (knowledge berubah)", "SUPERSEDED": "↪️ Digantikan versi baru",
                "EXPIRED": "⌛ Lewat batas waktu"}


def approval_message(v: dict[str, Any]) -> tuple[str, Rows | None]:
    p = v["payload"]
    head = f"📝 Konten #{v['subject_id']} menunggu persetujuan (approval #{v['id']})"
    exp = datetime.fromisoformat(v["expires_at"]).astimezone(ZoneInfo("Asia/Jakarta"))
    meta = (f"Format: {p.get('format', '-')} · Foto: {len(p.get('asset_keys') or [])} · "
            f"Berlaku s/d {exp:%d-%m-%Y %H:%M} WIB")
    text = f"{head}\n\n{p.get('text') or ''}\n\n{meta}"
    if v["status"] != "PENDING":
        who = f" oleh {v['decided_by']}" if v.get("decided_by") else ""
        return f"{text}\n\n{STATUS_LABEL.get(v['status'], v['status'])}{who}", None
    h, i = v["hash_prefix"], v["id"]
    return text, [[("✅ Setujui", f"apv|{i}|ok|{h}"), ("✏️ Revisi", f"apv|{i}|rev|{h}")],
                  [("❌ Tolak", f"apv|{i}|no|{h}")]]


def _err(e: Exception, telegram_user_id: int) -> str:
    from .main import ApiError
    if isinstance(e, ApiError):
        if e.status == 403 and e.error == "NOT_REGISTERED":
            return not_registered(telegram_user_id)
        if e.status == 403:
            return "⛔ Hanya approver/admin yang boleh memutuskan."
        return {"ALREADY_DECIDED": "Approval ini sudah diputuskan sebelumnya.",
                "EXPIRED": "⌛ Approval ini sudah lewat batas waktu.",
                "HASH_MISMATCH": "⚠️ Tombol ini sudah tidak berlaku (isi berubah). Buka pesan approval terbaru.",
                "PAYLOAD_TAMPERED": "⛔ Isi approval tidak cocok dengan hash. Ditolak demi keamanan; hubungi admin.",
                "NOTE_REQUIRED": "Catatan revisi wajib diisi.",
                "NOT_FOUND": "Approval tidak ditemukan."}.get(e.error or "", "⚠️ Server bermasalah, coba lagi.")
    if isinstance(e, httpx.HTTPError):
        return "⚠️ Server tidak bisa dihubungi. Keputusan BELUM tersimpan."
    raise e


async def handle_callback(api: "ApiClient", tg: int, data: str, user_data: dict) -> tuple[str, Rows | None]:
    parts = data.split("|")
    if len(parts) != 4 or not parts[1].isdigit():
        return "Tombol tidak dikenal.", None
    kind, aid, action, h = parts[0], int(parts[1]), parts[2], parts[3]
    try:
        if kind == "apd" and action in ("approve", "reject"):
            v = await api.decide(tg, aid, action, h)
            return approval_message(v)
        if action == "view":
            user_data.pop("revise", None)
        v = await api.approval(tg, aid)
        if v["status"] != "PENDING" or action == "view":
            return approval_message(v)
        text, _ = approval_message(v)
        if action == "ok":
            return (f"{text}\n\nYakin SETUJUI konten ini? Setelah disetujui, konten masuk antrean posting.",
                    [[("✅ Ya, setujui", f"apd|{aid}|approve|{h}"), ("⬅️ Kembali", f"apv|{aid}|view|{h}")]])
        if action == "no":
            return (f"{text}\n\nYakin TOLAK konten ini?",
                    [[("❌ Ya, tolak", f"apd|{aid}|reject|{h}"), ("⬅️ Kembali", f"apv|{aid}|view|{h}")]])
        if action == "rev":
            user_data["revise"] = (aid, h)
            return (f"{text}\n\n✏️ Ketik catatan revisi sebagai balasan berikutnya (mis. \"lebih singkat, tambahkan "
                    "promo konsultasi gratis\"). Kirim /batal untuk membatalkan.",
                    [[("⬅️ Batal revisi", f"apv|{aid}|view|{h}")]])
    except Exception as e:  # noqa: BLE001 — diterjemahkan ke pesan yang jelas
        return _err(e, tg), None
    return "Tombol tidak dikenal.", None


async def handle_text(api: "ApiClient", tg: int, text: str, user_data: dict) -> str | None:
    """Pesan teks biasa: dipakai sebagai catatan revisi bila user sedang di mode revisi."""
    pending = user_data.pop("revise", None)
    if pending is None:
        return None
    aid, h = pending
    try:
        await api.decide(tg, aid, "revise", h, note=text)
    except Exception as e:  # noqa: BLE001
        return _err(e, tg)
    return f"✏️ Revisi untuk approval #{aid} dikirim. AI menulis ulang; versi baru akan muncul di sini."
