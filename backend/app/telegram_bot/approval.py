"""Approval konten lewat Telegram (§5, §7): Setujui / Revisi / Tolak, dengan konfirmasi.

Callback data (≤ 64 byte), h = 16 hex pertama payload_hash (tombol lama/dipalsukan ditolak api):
    apv|<id>|view|<h>    tampilkan ulang
    apv|<id>|ok|<h>      layar konfirmasi setujui        apd|<id>|approve|<h>   eksekusi
    apv|<id>|no|<h>      layar konfirmasi tolak          apd|<id>|reject|<h>    eksekusi
    apv|<id>|rev|<h>     minta catatan revisi (pesan berikutnya dari user = catatan)
    apv|<id>|edit|<h>    Edit & Setujui: pesan berikutnya = teks baru → pratinjau → apd|<id>|edit|<h> eksekusi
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
    return text, [[("✅ Setujui", f"apv|{i}|ok|{h}"), ("✏️ Revisi (AI)", f"apv|{i}|rev|{h}")],
                  [("📝 Edit & Setujui", f"apv|{i}|edit|{h}"), ("❌ Tolak", f"apv|{i}|no|{h}")]]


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
                "BANNED_CLAIM": "⛔ Teks mengandung klaim terlarang brand. Ubah lalu kirim ulang.",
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
        if kind == "apd" and action == "edit":
            pending = user_data.pop("edit_text", None)
            if not pending or pending[0] != aid:
                return "Teks edit tidak ditemukan. Tekan 📝 Edit & Setujui lagi.", None
            v = await api.edit_approve(tg, aid, h, pending[1])
            text, _ = approval_message(v)
            return text.replace("menunggu persetujuan", "diedit manusia") + "\n(Versi lama digantikan.)", None
        if action == "view":
            for k in ("revise", "edit", "edit_text"):
                user_data.pop(k, None)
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
        if action == "edit":
            user_data.pop("revise", None)
            user_data["edit"] = (aid, h)
            return (f"{text}\n\n📝 Ketik/tempel caption lengkap versi kamu (termasuk hashtag) sebagai balasan berikutnya. "
                    "Kamu akan melihat pratinjau sebelum disetujui. Kirim /batal untuk membatalkan.",
                    [[("⬅️ Batal edit", f"apv|{aid}|view|{h}")]])
        if action == "rev":
            user_data.pop("edit", None)
            user_data["revise"] = (aid, h)
            return (f"{text}\n\n✏️ Ketik catatan revisi sebagai balasan berikutnya (mis. \"lebih singkat, tambahkan "
                    "promo konsultasi gratis\"). Kirim /batal untuk membatalkan.",
                    [[("⬅️ Batal revisi", f"apv|{aid}|view|{h}")]])
    except Exception as e:  # noqa: BLE001 — diterjemahkan ke pesan yang jelas
        return _err(e, tg), None
    return "Tombol tidak dikenal.", None


async def handle_text(api: "ApiClient", tg: int, text: str, user_data: dict) -> tuple[str, Rows | None] | None:
    """Pesan teks biasa: catatan revisi (mode revisi) atau teks baru (mode Edit & Setujui)."""
    if "edit" in user_data:
        aid, h = user_data.pop("edit")
        body = text.strip()
        if not body:
            return "Teks kosong.", None
        if len(body) > 2200:
            return f"Teks terlalu panjang ({len(body)} karakter, maks 2.200). Tekan 📝 Edit & Setujui lagi.", None
        user_data["edit_text"] = (aid, body)
        return (f"Pratinjau caption baru untuk approval #{aid}:\n\n{body}\n\nSetujui teks ini persis seperti di atas?",
                [[("✅ Kirim teks ini", f"apd|{aid}|edit|{h}"), ("⬅️ Batal", f"apv|{aid}|view|{h}")]])
    pending = user_data.pop("revise", None)
    if pending is None:
        return None
    aid, h = pending
    try:
        await api.decide(tg, aid, "revise", h, note=text)
    except Exception as e:  # noqa: BLE001
        return _err(e, tg), None
    return f"✏️ Revisi untuk approval #{aid} dikirim. AI menulis ulang; versi baru akan muncul di sini.", None
