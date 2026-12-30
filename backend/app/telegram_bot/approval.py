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

import re
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import httpx

from .formatting import not_registered, rupiah

if TYPE_CHECKING:
    from .main import ApiClient

Rows = list[list[tuple[str, str]]]
RISK_LABEL = {
    "klaim_terlarang": "⚠️ Draf mengandung KLAIM TERLARANG brand — edit sebelum disetujui.",
    "terlalu_panjang": "⚠️ Draf dipotong karena melebihi batas panjang — periksa akhir kalimat.",
    "eskalasi_sales": "📞 Lead potensial / perlu tindak lanjut SALES (demo, penawaran, keluhan).",
    "angka_tidak_dikenal": "⚠️ Ada ANGKA yang tidak ada di knowledge — cek harga/jumlah sebelum disetujui.",
    "tautan_tidak_dikenal": "⚠️ Ada TAUTAN yang tidak ada di knowledge — cek sebelum disetujui.",
    "di_luar_knowledge": "❓ Pertanyaan di luar knowledge — perlu jawaban dari tim/sales.",
    "verifikasi_gagal": "⚠️ Pemeriksa fakta menemukan klaim yang tidak didukung knowledge.",
    "risiko_tinggi": "⚠️ Percakapan berisiko (negosiasi/sensitif) — perlu penilaian manusia.",
    "batas_autopilot": "ℹ️ Batas balasan otomatis harian untuk customer ini tercapai.",
    "mode_tes": "🧪 MODE TES: draf dibuat model koma (bukan Claude). Hanya untuk akun tim — jangan untuk customer asli.",
    "foto_nama_terlihat": "⚠️ Foto memperlihatkan NAMA ORANG — blur/crop sebelum diposting (caption sudah disamarkan).",
    "foto_data_internal": "⚠️ Foto memperlihatkan DATA INTERNAL (angka bisnis/staf) — blur/crop atau pakai data demo.",
    "video_ai": "🎬 Video dengan presenter AI — tonton dulu: cek ucapan, angka, dan logo sebelum menyetujui.",
    "gambar_ai": "🎨 Gambar dibuat AI — periksa teks/logo/wajah yang aneh sebelum menyetujui; label AI dipasang di Instagram.",
}
STATUS_LABEL = {"APPROVED": "✅ Disetujui", "REJECTED": "❌ Ditolak", "REVISION": "✏️ Diminta revisi",
                "STALE": "⚠️ Kedaluwarsa (knowledge berubah)", "SUPERSEDED": "↪️ Digantikan versi baru",
                "EXPIRED": "⌛ Lewat batas waktu"}


INTENT_LABEL = {"tanya_harga": "tanya harga", "minta_demo": "minta demo/penawaran", "tanya_layanan": "tanya layanan",
                "keluhan": "keluhan", "spam": "spam", "lainnya": "umum"}


def _reply_text(v: dict[str, Any], exp: datetime) -> str:
    """Approval balasan lead: siapa, pesan customer terakhir, draf, dan sisa waktu jendela balasan."""
    p, ctx = v["payload"], v.get("context") or {}
    channel = "DM" if p.get("action") == "send_dm" else "balasan komentar publik"
    who = f"@{ctx['username']}" if ctx.get("username") else f"lead #{ctx.get('lead_id', '?')}"
    lines = [f"💬 Draf {channel} untuk {who} (approval #{v['id']})"]
    if ctx.get("intent"):
        lines.append(f"Kategori: {INTENT_LABEL.get(ctx['intent'], ctx['intent'])} · skor {ctx.get('score', '-')}")
    convo = list(ctx.get("messages") or [])[-4:]
    if convo:
        lines += ["", "Percakapan terakhir:"]
        lines += [f"{'👤' if m['direction'] == 'in' else '🏢'} {m['text']}" for m in convo]
    lines += ["", "✍️ Draf balasan:", p.get("text") or ""]
    left = (exp - datetime.now(exp.tzinfo)).total_seconds() / 3600
    lines += ["", f"Batas kirim: {exp:%d-%m-%Y %H:%M} WIB" + (f" (sisa ±{left:.0f} jam)" if 0 < left < 48 else "")]
    return "\n".join(lines)


def approval_message(v: dict[str, Any]) -> tuple[str, Rows | None]:
    p = v["payload"]
    exp = datetime.fromisoformat(v["expires_at"]).astimezone(ZoneInfo("Asia/Jakarta"))
    if v.get("subject_type") == "script":
        est = v.get("video_estimate") or {}
        cost = f"±{rupiah(est['est_cost_idr'])}" if est.get("est_cost_idr") else "(tarif video belum diisi)"
        text = (f"🎬 Naskah video Reels — konten #{v['subject_id']} (approval #{v['id']})\n\n"
                f"🗣 Ucapan presenter AI (±{p.get('seconds', '?')} detik):\n{p.get('text') or ''}\n\n"
                f"📝 Caption:\n{p.get('caption') or ''}\n\n"
                f"💰 Estimasi biaya video: {cost} (budget Video)\n"
                f"Berlaku s/d {exp:%d-%m-%Y %H:%M} WIB\n"
                "Setujui = sistem MEMBUAT VIDEO (biaya terpakai). Video jadi akan dikirim lagi untuk approval akhir.")
    elif v.get("subject_type") == "reply":
        text = _reply_text(v, exp)
    else:
        head = f"📝 Konten #{v['subject_id']} menunggu persetujuan (approval #{v['id']})"
        meta = (f"Format: {p.get('format', '-')} · Foto: {len(p.get('asset_keys') or [])} · "
                f"Berlaku s/d {exp:%d-%m-%Y %H:%M} WIB")
        text = f"{head}\n\n{p.get('text') or ''}\n\n{meta}"
    warn = [RISK_LABEL[f] for f in v.get("risk_flags") or [] if f in RISK_LABEL]
    if warn:
        text += "\n\n" + "\n".join(warn)
    if v["status"] != "PENDING":
        who = f" oleh {v['decided_by']}" if v.get("decided_by") else ""
        return f"{text}\n\n{STATUS_LABEL.get(v['status'], v['status'])}{who}", None
    h, i = v["hash_prefix"], v["id"]
    ap = v.get("autopilot") or {}
    if ap and ap.get("enabled") and not ap.get("held"):
        at = datetime.fromisoformat(ap["send_at"]).astimezone(ZoneInfo("Asia/Jakarta"))
        text += (f"\n\n🤖 AUTOPILOT: terkirim otomatis ±{at:%H:%M} WIB bila tidak diambil alih "
                 "(lolos pemeriksa fakta & aturan).")
        return text, [[("✋ Ambil alih", f"apv|{i}|hold|{h}"), ("✅ Kirim sekarang", f"apv|{i}|ok|{h}")],
                      [("📝 Edit & Setujui", f"apv|{i}|edit|{h}"), ("❌ Tolak", f"apv|{i}|no|{h}")]]
    if ap.get("held"):
        text += "\n\n✋ Diambil alih manusia — autopilot tidak mengirim draf ini."
    if v.get("subject_type") == "script":   # naskah terikat ke prompt video → tanpa Edit manual (pakai Revisi AI)
        return text, [[("🎬 Buat video", f"apv|{i}|ok|{h}"), ("✏️ Revisi (AI)", f"apv|{i}|rev|{h}")],
                      [("❌ Tolak", f"apv|{i}|no|{h}")]]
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
                "TOO_LONG": "⛔ Balasan DM maksimal 1000 karakter. Persingkat lalu kirim ulang.",
                "NOT_FOUND": "Approval tidak ditemukan."}.get(e.error or "", "⚠️ Server bermasalah, coba lagi.")
    if isinstance(e, httpx.HTTPError):
        return "⚠️ Server tidak bisa dihubungi. Keputusan BELUM tersimpan."
    raise e


PREVIEW_HEAD = "Pratinjau caption baru untuk approval #"
PREVIEW_TAIL = "Setujui teks ini persis seperti di atas?"
_REF = re.compile(r"\[ref:(rev|edit)-(\d+)-([0-9a-f]{16})\]")


def prompt_message(kind: str, aid: int, h: str) -> str:
    """Pesan ForceReply. Penanda [ref:...] membuat balasan user bisa diproses walau bot restart (tanpa state memori)."""
    if kind == "rev":
        body = ("✏️ Tulis catatan revisi untuk approval #{aid} dengan MEMBALAS (reply) pesan ini.\n"
                "Contoh: \"lebih singkat, tambahkan ajakan konsultasi gratis\".")
    else:
        body = ("📝 Tempel caption lengkap versi kamu (termasuk hashtag) untuk approval #{aid} dengan MEMBALAS (reply) "
                "pesan ini. Kamu akan melihat pratinjau sebelum disetujui.")
    return body.format(aid=aid) + f"\n\n[ref:{kind}-{aid}-{h}]"


def parse_ref(text: str | None) -> tuple[str, int, str] | None:
    m = _REF.search(text or "")
    return (m.group(1), int(m.group(2)), m.group(3)) if m else None


def preview_body(message_text: str | None, aid: int) -> str | None:
    """Ambil caption dari pesan pratinjau milik bot (sumber teks saat tombol 'Kirim teks ini' ditekan)."""
    t = message_text or ""
    head = f"{PREVIEW_HEAD}{aid}:"
    if not t.startswith(head) or not t.rstrip().endswith(PREVIEW_TAIL):
        return None
    body = t[len(head):t.rstrip().rfind(PREVIEW_TAIL)].strip()
    return body or None


async def handle_callback(api: "ApiClient", tg: int, data: str, user_data: dict,
                          message_text: str | None = None) -> tuple[str, Rows | None]:
    """Kembalikan (teks, tombol) untuk MENGGANTI pesan tempat tombol ditekan.
    Untuk Revisi / Edit, pemanggil juga mengirim prompt ForceReply (lihat needs_prompt)."""
    parts = data.split("|")
    if len(parts) != 4 or not parts[1].isdigit():
        return "Tombol tidak dikenal.", None
    kind, aid, action, h = parts[0], int(parts[1]), parts[2], parts[3]
    try:
        if kind == "apd" and action in ("approve", "reject"):
            v = await api.decide(tg, aid, action, h)
            return approval_message(v)
        if kind == "apd" and action == "edit":
            body = preview_body(message_text, aid)
            if body is None:  # cadangan: state memori (bot belum restart)
                pending = user_data.pop("edit_text", None)
                body = pending[1] if pending and pending[0] == aid else None
            if body is None:
                return "Teks edit tidak ditemukan. Tekan 📝 Edit & Setujui lagi.", None
            v = await api.edit_approve(tg, aid, h, body)
            text, _ = approval_message(v)
            return text.replace("menunggu persetujuan", "diedit manusia") + "\n(Versi lama digantikan.)", None
        if kind == "apv" and action == "hold":
            return approval_message(await api.hold(tg, aid))
        if action == "view":
            for k in ("revise", "edit", "edit_text"):
                user_data.pop(k, None)
        v = await api.approval(tg, aid)
        if v["status"] != "PENDING" or action == "view":
            return approval_message(v)
        text, rows = approval_message(v)
        if action == "ok" and v.get("subject_type") == "script":
            return (f"{text}\n\nYakin SETUJUI naskah ini? Sistem akan MEMBUAT VIDEO (biaya video terpakai).",
                    [[("🎬 Ya, buat video", f"apd|{aid}|approve|{h}"), ("⬅️ Kembali", f"apv|{aid}|view|{h}")]])
        if action == "ok":
            return (f"{text}\n\nYakin SETUJUI konten ini? Setelah disetujui, konten masuk antrean posting.",
                    [[("✅ Ya, setujui", f"apd|{aid}|approve|{h}"), ("⬅️ Kembali", f"apv|{aid}|view|{h}")]])
        if action == "no":
            return (f"{text}\n\nYakin TOLAK konten ini?",
                    [[("❌ Ya, tolak", f"apd|{aid}|reject|{h}"), ("⬅️ Kembali", f"apv|{aid}|view|{h}")]])
        if action in ("edit", "rev"):
            user_data.pop("revise" if action == "edit" else "edit", None)
            user_data["edit" if action == "edit" else "revise"] = (aid, h)
            label = "Edit & Setujui" if action == "edit" else "Revisi"
            return f"{text}\n\n⏳ Menunggu balasan {label} (lihat pesan di bawah).", rows
    except Exception as e:  # noqa: BLE001 — diterjemahkan ke pesan yang jelas
        return _err(e, tg), None
    return "Tombol tidak dikenal.", None


def needs_prompt(data: str) -> tuple[str, int, str] | None:
    """Tombol Revisi / Edit → (kind, approval_id, hash) untuk dikirim prompt ForceReply."""
    parts = data.split("|")
    if len(parts) == 4 and parts[0] == "apv" and parts[2] in ("rev", "edit") and parts[1].isdigit():
        return parts[2], int(parts[1]), parts[3]
    return None


async def handle_text(api: "ApiClient", tg: int, text: str, user_data: dict,
                      reply_to_text: str | None = None) -> tuple[str, Rows | None] | None:
    """Teks dari user: catatan revisi atau caption baru. Sumber konteks (urut): pesan yang di-reply
    (penanda [ref:...], tahan restart) → state memori. Tanpa keduanya → None (bukan untuk approval)."""
    ref = parse_ref(reply_to_text)
    if ref is not None:
        kind, aid, h = ref
        user_data.pop("revise", None)
        user_data.pop("edit", None)
    elif "edit" in user_data:
        kind, (aid, h) = "edit", user_data.pop("edit")
    elif "revise" in user_data:
        kind, (aid, h) = "rev", user_data.pop("revise")
    else:
        return None
    body = text.strip()
    if not body:
        return "Teks kosong.", None
    if kind == "edit":
        if len(body) > 2200:
            return f"Teks terlalu panjang ({len(body)} karakter, maks 2.200). Tekan 📝 Edit & Setujui lagi.", None
        user_data["edit_text"] = (aid, body)
        return (f"{PREVIEW_HEAD}{aid}:\n\n{body}\n\n{PREVIEW_TAIL}",
                [[("✅ Kirim teks ini", f"apd|{aid}|edit|{h}"), ("⬅️ Batal", f"apv|{aid}|view|{h}")]])
    try:
        await api.decide(tg, aid, "revise", h, note=body)
    except Exception as e:  # noqa: BLE001
        return _err(e, tg), None
    return f"✏️ Revisi untuk approval #{aid} dikirim. AI menulis ulang; versi baru akan muncul di sini (±1–3 menit).", None
