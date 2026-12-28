# Instruksi untuk AI coding assistant

Kamu melanjutkan proyek **ARA Sales Agent**. Sebelum menulis kode apa pun:

1. Baca **`docs/PROGRESS.md`** — status terkini, item mana yang `[x]` selesai dan `[ ]` belum.
2. Baca bagian **`docs/ARCHITECTURE.md`** yang dirujuk item yang akan dikerjakan (mis. `§4.4`). ARCHITECTURE.md v1.8 adalah **keputusan final**; jangan mengubah desainnya tanpa persetujuan user.
3. Jalankan tes untuk memastikan kondisi awal hijau (lihat "Tes" di bawah).

## Cara kerja
- Kerjakan item `[ ]` **berikutnya** di PROGRESS.md sesuai urutan fase. Satu item kecil per langkah.
- Setiap item selesai harus punya **tes** (pola: `backend/tests/`, PostgreSQL sungguhan lewat cluster sementara di `conftest.py`).
- Setelah selesai: centang item di `docs/PROGRESS.md`, perbarui jumlah tes, catat temuan penting di bagian "Catatan teknis".
- Bahasa komunikasi dengan user: **Bahasa Indonesia**.
- Commit/push hanya bila user meminta. Sebelum commit, pastikan tidak ada secret di diff.

## Aturan yang tidak boleh dilanggar (dijaga juga oleh constraint/trigger DB)
- **Human-in-the-loop wajib.** Tidak ada aksi keluar (post, DM, balas komentar) tanpa approval `APPROVED`. Hanya `api_role` yang boleh menulis status APPROVED/REJECTED. Pengecualian yang disetujui user (2026-12-17): **autopilot balasan lead** untuk pertanyaan umum — tetap lewat api_role atas nama user sistem "Autopilot" dengan pemeriksaan ulang di api (`app/api/autopilot.py`); lead penting tetap ke manusia. Perluasan yang disetujui user (2026-12-28): **komentar IG dibalas otomatis di kolom komentar dengan TEMPLATE** (tanpa AI penulis, hemat token; AI hanya klasifikasi) tanpa approval Telegram — umum: `reply_policy.COMMENT_TEMPLATE_TEXT`; penting/berisiko: ajakan DM `reply_policy.HANDOFF_TEXT` + notifikasi sales; api menolak teks selain template (`COMMENT_NOT_TEMPLATE`); spam diabaikan; sakelar darurat `autopilot_settings.comments_auto` (`/autopilot komentar off`). **DM: dua jalur** — lead potensial/penting → approval manual Telegram; pertanyaan umum → autopilot (menyala sejak migrasi 0014 bila admin belum pernah mengubahnya). Hapus/batal postingan (2026-12-28): cukup 1 admin/approver menekan konfirmasi, hanya konten buatan sistem. Jangan memperluas cakupannya lagi tanpa persetujuan user.
- **ig-gateway satu-satunya yang bisa membuka token Instagram; cost-gateway satu-satunya pemegang API key LLM berbayar.** Kedua container itu **tidak pernah** punya route publik.
- **Semua panggilan LLM lewat cost-gateway** (reserve → panggil → settle). Jangan memanggil provider langsung dari worker/api.
- **Balasan lead (P0, data customer) selalu Claude.** DeepSeek/kenari hanya untuk konten. kenari = reseller pihak ketiga → **tidak boleh menerima data customer atau rahasia internal**; knowledge publik perusahaan (`knowledge/`, dari website + portofolio) boleh.
- Budget: kunci baris dengan `SELECT … FOR UPDATE ORDER BY lock_rank`. Jangan `UPDATE … WHERE id IN (…)`.
- `usage_events` dan `audit_log` append-only. `audit_log` tidak boleh berisi teks pesan/data pribadi (hanya ID & hash).
- Hash approval hanya lewat `ara_common.payload_hash` (jangan menyalin logika kanonikalisasi).
- Repo ini **privat** (sejak 2026-12-15), tapi tetap: jangan commit secret atau data customer.

## Tes
```bash
python -m venv .venv
.venv/Scripts/pip install -e packages/ara_common -e "backend[test]"   # Linux/macOS: .venv/bin/pip
.venv/Scripts/python -m pytest packages/ara_common
cd backend && ../.venv/Scripts/python -m pytest
```
Butuh binary PostgreSQL 16+ (`initdb`, `pg_ctl`) di PATH. Docker tidak diperlukan untuk tes.
Tes live (panggil provider sungguhan) hanya dengan `ARA_LIVE=1` (Claude) / `ARA_LIVE_KENARI=1`.

## Secret
Tidak ada di repo. Buat ulang di `infra/secrets/` (lihat `infra/secrets/README.md`) atau sebagai env var.
