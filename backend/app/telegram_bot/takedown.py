"""/hapus <nomor konten | media id> — batalkan posting terjadwal atau hapus postingan dari Instagram.

Hanya konten buatan sistem; cukup 1 admin/approver yang menekan konfirmasi (keputusan user 2026-12-28).
Fungsi murni (teks + tombol) agar mudah dites tanpa Telegram. Role & status dicek ulang oleh api.

Callback data:
    cnt|<id>|cancel   eksekusi batal (konten SCHEDULED)
    cnt|<id>|delete   eksekusi hapus (konten PUBLISHED)
    cnt|<id>|x        tutup tanpa aksi
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from .formatting import not_registered

if TYPE_CHECKING:
    from .main import ApiClient

Rows = list[list[tuple[str, str]]]

USAGE = ("Format: /hapus <nomor konten> atau /hapus <media id Instagram>\n"
         "Contoh: /hapus 12  ·  /hapus 18115317002387390\n\n"
         "• Konten TERJADWAL → dibatalkan (tidak jadi diposting).\n"
         "• Konten yang SUDAH TERBIT → dihapus permanen dari Instagram.\n"
         "Hanya postingan yang dibuat lewat sistem ini; postingan manual tidak bisa dihapus dari sini.")

STATUS_TEXT = {"SCHEDULED": "terjadwal", "PUBLISHED": "sudah terbit", "PUBLISHING": "sedang diposting",
               "DELETING": "sedang dihapus", "DELETED": "sudah dihapus", "CANCELLED": "sudah dibatalkan",
               "AWAITING_APPROVAL": "menunggu approval", "PUBLISH_FAILED": "gagal diposting"}

ERRORS = {
    "NOT_SYSTEM_CONTENT": "Media itu tidak tercatat sebagai postingan buatan sistem (mungkin diposting manual). "
                          "Postingan manual tidak bisa dihapus dari bot.",
    "NOT_FOUND": "Konten dengan nomor itu tidak ada.",
    "BAD_REF": USAGE,
    "NOT_CANCELLABLE": "Konten ini sudah tidak terjadwal (mungkin sedang/sudah diposting). Coba /hapus lagi untuk "
                       "melihat status terbaru.",
    "NOT_DELETABLE": "Konten ini belum/tidak berstatus terbit, jadi tidak ada yang dihapus di Instagram.",
    "ALREADY_DELETING": "Permintaan hapus untuk konten ini sedang diproses.",
    "NO_PUBLISH_RECORD": "Catatan posting konten ini tidak ditemukan; hapus manual lewat aplikasi Instagram.",
    "FORBIDDEN_ROLE": "Hanya admin/approver yang bisa membatalkan atau menghapus postingan.",
}


def _err(e: Exception) -> str:
    code = getattr(e, "error", None)
    if getattr(e, "status", None) == 403 and code == "NOT_REGISTERED":
        return not_registered()
    return ERRORS.get(code or "", f"Gagal: {code or e}")


def _summary(v: dict[str, Any]) -> str:
    cap = (v.get("caption") or "").strip()
    cap = (cap[:280] + "…") if len(cap) > 280 else cap
    media = f" · media id {v['ig_media_id']}" if v.get("ig_media_id") else ""
    return f"Konten #{v['id']} ({STATUS_TEXT.get(v['status'], v['status'])}{media})\n\n{cap or '(tanpa caption)'}"


def view_message(v: dict[str, Any]) -> tuple[str, Rows | None]:
    if v.get("allowed") == "cancel":
        return (f"🚫 {_summary(v)}\n\nBatalkan posting terjadwal ini? Konten tidak akan diposting.",
                [[("🚫 Ya, batalkan posting", f"cnt|{v['id']}|cancel")], [("Tutup", f"cnt|{v['id']}|x")]])
    if v.get("allowed") == "delete":
        return (f"🗑 {_summary(v)}\n\nHapus PERMANEN dari Instagram? Tidak bisa dikembalikan; like & komentar ikut hilang.",
                [[("🗑 Ya, hapus dari Instagram", f"cnt|{v['id']}|delete")], [("Tutup", f"cnt|{v['id']}|x")]])
    return f"ℹ️ {_summary(v)}\n\nTidak ada aksi yang bisa dilakukan untuk status ini.", None


async def handle_command(api: ApiClient, telegram_user_id: int, args: list[str]) -> tuple[str, Rows | None]:
    if len(args) != 1:
        return USAGE, None
    try:
        return view_message(await api.content(telegram_user_id, args[0]))
    except (httpx.HTTPError,) as e:
        return f"Server tidak bisa dihubungi ({type(e).__name__}). Coba lagi sebentar.", None
    except Exception as e:  # noqa: BLE001 — ApiError
        return _err(e), None


async def handle_callback(api: ApiClient, telegram_user_id: int, data: str) -> tuple[str, Rows | None]:
    try:
        _, cid, action = data.split("|")
        content_id = int(cid)
    except ValueError:
        return "Tombol tidak dikenal.", None
    if action == "x":
        return "Ditutup, tidak ada yang diubah.", None
    try:
        if action == "cancel":
            await api.content_cancel(telegram_user_id, content_id)
            return f"✅ Posting konten #{content_id} dibatalkan. Konten tidak akan diposting.", None
        if action == "delete":
            await api.content_delete(telegram_user_id, content_id)
            return (f"⏳ Permintaan hapus konten #{content_id} diterima. Sistem menghapusnya dari Instagram dalam "
                    "beberapa detik; notifikasi hasilnya menyusul.", None)
    except httpx.HTTPError as e:
        return f"Server tidak bisa dihubungi ({type(e).__name__}). Coba lagi sebentar.", None
    except Exception as e:  # noqa: BLE001 — ApiError
        return _err(e), None
    return "Tombol tidak dikenal.", None
