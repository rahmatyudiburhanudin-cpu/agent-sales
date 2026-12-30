"""Menu bertombol bot (fungsi murni: kembalikan teks + baris tombol; mudah dites tanpa Telegram).

Callback data (≤ 64 byte):
    menu|home  menu|cost  menu|limit  menu|help
    lim_s|<scope>              → pilih nominal
    lim_p|<scope>|<nominal>    → layar konfirmasi
    lim|<scope>|<nominal>      → eksekusi (role dicek ulang oleh api)   ·   lim|cancel
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import httpx

from .formatting import SCOPE_LABEL, format_cost, not_registered, rupiah

if TYPE_CHECKING:
    from .main import ApiClient

Rows = list[list[tuple[str, str]]]

LIMIT_SCOPES = ["total", "claude", "deepseek", "image", "video", "lead_cap"]
PRESETS = [100_000, 300_000, 500_000, 1_000_000, 2_000_000, 5_000_000]

COMMANDS = [  # untuk tombol "Menu" bawaan Telegram (set_my_commands)
    ("menu", "Buka menu bertombol"),
    ("brief", "Minta AI membuat konten, mis. /brief promosi website UMKM"),
    ("gambar", "Konten + gambar dibuat AI, mis. /gambar promosi aplikasi kasir"),
    ("video", "Video Reels presenter AI (naskah disetujui dulu), mis. /video kenalkan jasa aplikasi"),
    ("hapus", "Batalkan posting terjadwal / hapus postingan, mis. /hapus 12"),
    ("cost", "Pemakaian & sisa budget AI bulan ini"),
    ("setlimit", "Ubah limit budget (admin), mis. /setlimit total 500rb"),
    ("autopilot", "Balasan DM otomatis: status / on / off (darurat)"),
    ("help", "Penjelasan semua fitur"),
]

HELP_TEXT = """❓ Panduan bot ARA Sales Agent

Bot ini adalah panel kontrol AI Sales Agent. Semua aksi keluar (posting, balas DM/komentar) nantinya WAJIB disetujui manusia lewat bot ini.

📝 Buat konten  (/brief)
Ketik /brief diikuti isi brief, mis. /brief Promosi jasa website untuk UMKM, tekankan konsultasi gratis.
Dengan foto: kirim foto/album (maks 10) dengan CAPTION diawali:
• /brief … — foto ditempel, caption dari brief (hemat)
• /briefbaca … — AI membaca isi foto dulu, caption menyesuaikan foto
Jangan kirim foto berisi data customer. Foto ikut dipratinjau saat approval.

🎨 Konten + gambar AI  (/gambar, alias /image)
Ketik /gambar diikuti isi brief: AI menulis caption DAN membuat gambarnya. Pratinjau gambar dikirim bersama draf.
Biaya gambar masuk budget Gambar (lihat /cost).

🎬 Video Reels presenter AI  (/video)
Ketik /video diikuti isi brief. Alurnya: AI menulis naskah + caption → kamu SETUJUI NASKAH dulu (tombol "Buat video",
tampil estimasi biaya) → video dibuat (±2–10 menit) → pratinjau video dikirim untuk approval akhir → posting Reels.
Biaya video masuk budget Video.
Tim AI bekerja berurutan: Analis (menentukan sudut konten) → Penulis (caption + hashtag) → QA (cek fakta,
klaim terlarang, CTA; maks. 2x perbaikan). Draf lalu dikirim ke sini dengan tombol:
• ✅ Setujui — konten masuk antrean posting (posting ke Instagram aktif setelah integrasi Meta)
• ✏️ Revisi — bot mengirim pesan permintaan; BALAS (reply) pesan itu dengan catatanmu, AI menulis ulang lalu draf baru dikirim lagi
• 📝 Edit & Setujui — BALAS (reply) pesan permintaan dengan caption versimu, cek pratinjau, lalu tekan Kirim teks ini
• ❌ Tolak — konten dibatalkan
Setujui/Tolak selalu minta konfirmasi. Tidak ada yang diposting tanpa persetujuan manusia.

💰 Biaya AI  (/cost)
Melihat pemakaian AI bulan ini dibanding budget:
• Total — batas seluruh pemakaian AI
• Claude / DeepSeek — batas per penyedia AI
• Lead (P0) — jatah khusus balasan ke calon customer, supaya balasan lead tetap jalan walau budget konten habis
Tanda ⚠️ = sudah 80%, ⛔ = habis (panggilan AI di scope itu ditolak otomatis, tidak ada biaya yang lolos).

🗑 Batalkan / hapus postingan  (/hapus) — admin & approver
/hapus <nomor konten> atau /hapus <media id>. Konten terjadwal → dibatalkan; konten yang sudah terbit → dihapus permanen dari Instagram (perlu tekan konfirmasi). Hanya postingan buatan sistem.

⚙️ Ubah limit  (/setlimit) — khusus admin
Mengatur batas budget per bulan. Lewat tombol: pilih scope → pilih nominal → konfirmasi. Atau ketik langsung, mis. /setlimit total 500rb (format: 500000, 500rb, 1jt, 1,5jt). Setiap perubahan tercatat di audit log.

🧾 Perintah admin biaya
• /markup 3% — ubah markup kurs USD→IDR (maks 20%)
• /adjust <claude|deepseek> <USD> <catatan> — catat selisih tagihan provider (rekonsiliasi)
• /topup <claude|deepseek> <USD> <Rp> [ref] — catat top-up kredit (dasar estimasi saldo & alert saldo menipis)

🔒 Keamanan
Hanya akun Telegram yang didaftarkan admin yang bisa memakai bot. Akun lain ditolak dan percobaannya dicatat.

🔔 Notifikasi otomatis
Budget 80%/100%, konten gagal/terhenti, kurs basi, token Instagram, ringkasan biaya mingguan (Senin).

🔜 Segera hadir
• Foto lampiran untuk brief
• Posting ke Instagram & balasan DM/komentar (setelah integrasi Meta)"""


def main_menu(role: str) -> tuple[str, Rows]:
    rows: Rows = [[("📝 Buat konten", "menu|brief"), ("💰 Biaya AI", "menu|cost")]]
    if role == "admin":
        rows.append([("⚙️ Ubah limit budget", "menu|limit")])
    rows.append([("❓ Bantuan & penjelasan fitur", "menu|help")])
    text = ("📋 Menu ARA Sales Agent\n\n"
            "📝 Buat konten — kirim brief, AI menyusun caption untuk disetujui\n"
            "💰 Biaya AI — pemakaian & sisa budget bulan ini\n"
            + ("⚙️ Ubah limit — atur batas budget per bulan\n" if role == "admin" else "")
            + "❓ Bantuan — penjelasan tiap fitur\n\nPilih menu di bawah:")
    return text, rows


BACK: Rows = [[("⬅️ Kembali ke menu", "menu|home")]]


def scope_picker() -> tuple[str, Rows]:
    rows: Rows = [[(SCOPE_LABEL[s], f"lim_s|{s}") for s in LIMIT_SCOPES[i:i + 2]]
                  for i in range(0, len(LIMIT_SCOPES), 2)]
    return ("⚙️ Ubah limit budget\nPilih scope yang mau diubah:\n\n"
            "• Total — batas semua pemakaian AI\n• Claude / DeepSeek — batas per penyedia teks\n"
            "• Gambar / Video — batas generate gambar & video\n"
            "• Lead (P0) — jatah balasan calon customer"), rows + BACK


def amount_picker(scope: str) -> tuple[str, Rows]:
    btn = [(rupiah(a), f"lim_p|{scope}|{a}") for a in PRESETS]
    rows: Rows = [btn[0:3], btn[3:6], [("⬅️ Pilih scope lain", "menu|limit")]]
    return (f"Limit baru untuk {SCOPE_LABEL.get(scope, scope)} per bulan?\n"
            f"Nominal lain: ketik /setlimit {scope.replace('_cap', '')} <nominal>, mis. 750rb"), rows


def confirm_screen(scope: str, amount: int) -> tuple[str, Rows]:
    return (f"Ubah limit {SCOPE_LABEL.get(scope, scope)} bulan ini menjadi {rupiah(amount)}?",
            [[("✅ Ya, ubah", f"lim|{scope}|{amount}"), ("Batal", "lim|cancel")]])


async def handle_callback(api: "ApiClient", telegram_user_id: int, data: str) -> tuple[str, Rows | None]:
    from .main import ApiError, setlimit_confirm  # hindari import melingkar

    parts = data.split("|")
    kind = parts[0]
    try:
        if kind == "lim":
            if len(parts) == 3 and parts[1] in SCOPE_LABEL and parts[2].isdigit():
                return await setlimit_confirm(api, telegram_user_id, parts[1], int(parts[2])), BACK
            return "Dibatalkan. Limit tidak diubah.", BACK
        if kind == "menu" and parts[1:] == ["brief"]:
            return ("📝 Buat konten\nKetik /brief lalu isi brief-nya, contoh:\n"
                    "/brief Promosi jasa website untuk UMKM, tekankan konsultasi gratis dan garansi 3 bulan\n\n"
                    "AI (Analis → Penulis → QA) menyusun caption, lalu draf dikirim ke sini dengan tombol "
                    "Setujui / Revisi / Edit & Setujui / Tolak."), BACK
        if kind == "menu" and parts[1:] == ["help"]:
            return HELP_TEXT, BACK
        u = await api.me(telegram_user_id)  # semua layar lain butuh user terdaftar
        if kind == "menu" and parts[1:] == ["cost"]:
            return format_cost(await api.cost(telegram_user_id)), BACK
        if (kind == "menu" and parts[1:] == ["limit"]) or kind in ("lim_s", "lim_p"):
            if u["role"] != "admin":
                return "⛔ Hanya admin yang boleh mengubah limit.", BACK
            if kind == "menu":
                return scope_picker()
            if kind == "lim_s" and len(parts) == 2 and parts[1] in LIMIT_SCOPES:
                return amount_picker(parts[1])
            if kind == "lim_p" and len(parts) == 3 and parts[1] in LIMIT_SCOPES and parts[2].isdigit():
                return confirm_screen(parts[1], int(parts[2]))
        return main_menu(u["role"])
    except ApiError as e:
        if e.status == 403 and e.error == "NOT_REGISTERED":
            return not_registered(telegram_user_id), None
        return "⚠️ Server sedang bermasalah, coba lagi sebentar.", BACK
    except httpx.HTTPError:
        return "⚠️ Server tidak bisa dihubungi, coba lagi sebentar.", BACK
