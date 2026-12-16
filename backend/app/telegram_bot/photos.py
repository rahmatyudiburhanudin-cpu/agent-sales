"""Brief dengan foto (§4.1): kirim 1 foto atau album dengan caption `/brief <isi>`.

Telegram mengirim album sebagai beberapa pesan terpisah (media_group_id sama, caption hanya di salah satu),
jadi pesan dikumpulkan dulu ±2,5 detik lalu diproses sekali.
"""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

MAX_PHOTOS = 10
COLLECT_S = 2.5
PHOTO_HELP = ("📷 Brief dengan foto: kirim foto (boleh album, maks 10) dengan CAPTION diawali:\n"
              "• /brief … → caption ditulis dari brief, foto ditempel (lebih hemat)\n"
              "• /briefbaca … → AI membaca isi foto dulu, caption menyesuaikan foto\n"
              "Contoh: /briefbaca Promosi Corevo untuk perusahaan 30–100 karyawan\n"
              "Jangan kirim foto berisi data customer (KTP, chat, dokumen klien).")


def parse_caption(caption: str | None) -> tuple[str, bool] | None:
    """'/brief isi' → ('isi', False) = foto ditempel saja; '/briefbaca isi' → ('isi', True) = AI membaca foto.
    Mendukung '/brief@namabot'. Selain itu None."""
    if not caption:
        return None
    first, _, rest = caption.strip().partition(" ")
    cmd = first.lower().split("@")[0]
    if cmd not in ("/brief", "/briefbaca"):
        return None
    return rest.strip(), cmd == "/briefbaca"


def brief_text_from_caption(caption: str | None) -> str | None:
    parsed = parse_caption(caption)
    return parsed[0] if parsed else None


@dataclass
class Album:
    user_id: int
    chat_id: int
    caption: str | None = None
    file_ids: list[str] = field(default_factory=list)


class AlbumCollector:
    """Kumpulkan pesan foto per media_group_id; panggil `on_ready(album)` sekali setelah jeda."""

    def __init__(self, on_ready: Callable[[Album], Awaitable[None]], wait_s: float = COLLECT_S):
        self.on_ready, self.wait_s = on_ready, wait_s
        self._albums: dict[str, Album] = {}

    async def add(self, group_id: str | None, user_id: int, chat_id: int, file_id: str, caption: str | None) -> None:
        if group_id is None:  # foto tunggal
            await self.on_ready(Album(user_id, chat_id, caption, [file_id]))
            return
        album = self._albums.get(group_id)
        if album is None:
            album = self._albums[group_id] = Album(user_id, chat_id)
            asyncio.get_running_loop().call_later(
                self.wait_s, lambda: asyncio.ensure_future(self._flush(group_id)))
        album.file_ids.append(file_id)
        if caption and not album.caption:
            album.caption = caption

    async def _flush(self, group_id: str) -> None:
        album = self._albums.pop(group_id, None)
        if album is not None:
            await self.on_ready(album)


async def submit_album(api, album: Album, download: Callable[[str], Awaitable[bytes]]) -> str:
    """Unduh foto (resolusi terbesar) → api.brief(teks, foto). Kembalikan teks balasan untuk user."""
    from .main import ApiError
    from .formatting import not_registered
    parsed = parse_caption(album.caption)
    if parsed is None or len(parsed[0]) < 10:
        return PHOTO_HELP
    text, read_images = parsed
    if len(album.file_ids) > MAX_PHOTOS:
        return f"Maksimal {MAX_PHOTOS} foto per brief."
    try:
        images = [base64.b64encode(await download(fid)).decode() for fid in album.file_ids]
        r = await api.brief(album.user_id, text, images_b64=images, read_images=read_images)
    except ApiError as e:
        if e.error == "NOT_REGISTERED":
            return not_registered(album.user_id)
        if e.status == 403:
            return "⛔ Hanya approver/admin yang boleh mengirim brief."
        if e.error == "BAD_IMAGE":
            return "⚠️ Ada foto yang tidak didukung (hanya JPEG/PNG/WebP, maks 10 MB)."
        return "⚠️ Brief gagal disimpan, coba lagi."
    except Exception:  # noqa: BLE001 — gagal unduh dari Telegram / jaringan
        return "⚠️ Foto gagal diproses, brief BELUM tersimpan. Coba kirim ulang."
    mode = ("👁️ AI membaca isi foto dulu, lalu menulis caption yang sesuai" if r.get("read_images") else
            "📎 foto ditempel, caption ditulis dari brief (kirim dengan /briefbaca bila ingin AI membaca foto)")
    return (f"📥 Brief #{r['brief_id']} diterima dengan {r.get('images', 0)} foto — {mode}.\n"
            "Draf + pratinjau foto akan muncul di sini untuk disetujui.")
