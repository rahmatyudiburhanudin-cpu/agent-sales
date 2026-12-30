# Runbook operasional — ARA Sales Agent

Panduan singkat saat ada masalah. Semua perintah `python -m ...` dijalankan **di dalam container** (Railway:
`railway ssh --service api -- <perintah>`; di Git Bash Windows set `MSYS_NO_PATHCONV=1` dulu).

## 1. Monitor & CI (GitHub Actions)

| Workflow | Kapan | Isi |
|---|---|---|
| **CI** (`ci.yml`) | setiap push/PR | Semua tes (PostgreSQL sungguhan + Redis), termasuk e2e bot → api → worker |
| **Monitor staging** (`monitor.yml`) | tiap 10 menit | `GET /status` (DB, cost-gateway, heartbeat worker & bot) + webhook `/health`. Gagal → dicek ulang 60 dtk → alert Telegram |
| **E2E staging** (`e2e-staging.yml`) | setelah CI sukses di main (tunggu deploy 4 menit), harian 08:00 WIB, manual | Kesehatan + keamanan route publik: endpoint internal 404, `/docs` 404, webhook tanpa signature 401, verify token salah 403 / benar → challenge, halaman privacy |

**Setelan di GitHub** (Settings → Secrets and variables → Actions):
- Secrets: `TG_BOT_TOKEN` (token bot), `TG_CHAT_ID` (Telegram ID admin), `META_VERIFY_TOKEN` (sama dengan Railway).
- Variables (opsional): `STAGING_API_URL`, `STAGING_WEBHOOK_URL` (default: domain Railway staging).
- Jalankan manual: tab **Actions** → pilih workflow → **Run workflow**.
- Cek lokal: `python ops/staging_check.py --mode full`.

`/status` publik dan aman dibuka: `{"status":"ok","checks":{"database":"ok","cost_gateway":"ok","worker":"ok","telegram_bot":"ok"}}`.
Heartbeat worker/bot dianggap mati bila > 10 menit tidak diperbarui.

## 2. Backup database

- Otomatis **tiap hari 02:00 WIB** (gagal → dicoba ulang tiap 30 menit, maks. 3x per hari; jeda 5 menit setelah start), retensi **30 hari** (`app/ops/backup.py`), sebagai role `app_backup`
  (`pg_read_all_data`: hanya baca). Setiap backup diverifikasi (`pg_restore --list`) sebelum diunggah.
- Staging Railway: bucket **`ara-backups`** (region Singapura, prefix `postgres/`). Backup bawaan Railway butuh plan Pro.
- Produksi (Docker Compose): service `backup` → volume `backups`. **Salin volume ini ke lokasi lain** secara rutin
  (CloudPanel backup / rclone), atau set `BACKUP_S3_*` ke S3 di luar server.
- Gagal → notifikasi Telegram "🚨 Backup database GAGAL".

```bash
python -m app.ops.backup once                      # backup sekarang
python -m app.ops.backup list                      # daftar backup
python -m app.ops.backup download postgres/ara-20261216-020000.dump /tmp/db.dump
```

### Restore (latihan minimal sebulan sekali)
1. Unduh backup (perintah di atas) ke mesin yang bisa mengakses database tujuan.
2. Restore ke **database baru** dulu, jangan langsung menimpa produksi:
   `createdb ara_restore && pg_restore --no-owner --no-privileges -d "<DSN ke ara_restore>" /tmp/db.dump`
3. Cek data (jumlah baris tabel utama), lalu alihkan aplikasi atau salin data yang dibutuhkan.
4. Restore penuh menimpa: `pg_restore --clean --if-exists -d "<DSN superuser>" /tmp/db.dump`, lalu jalankan
   `python -m app.db.bootstrap` agar user login & password sinkron.

## 3. Masalah umum

| Gejala | Langkah |
|---|---|
| Alert monitor: `worker` gagal | Log service api (Railway) → cari `worker error`. Restart: `railway service restart --service api` |
| Alert: `cost_gateway` gagal | Log cost-gateway; cek `/ready` dari dalam container (`python -m app.cost_gateway.smoke`) |
| Bot tidak membalas | Log: `Conflict: terminated by other getUpdates` = ada instance bot lain (laptop?) — matikan. Sebentar saat redeploy itu normal |
| Konten berhenti "budget habis" | `/cost`, lalu `/setlimit <scope> <nominal>`; worker melanjutkan otomatis ≤ 10 menit |
| Kurs basi | Log cost-gateway `ambil kurs gagal`; isi manual: `INSERT INTO fx_rates (date, usd_idr, source) VALUES (current_date, <kurs>, 'manual')` |
| Permintaan hapus data customer | `RETENTION_DATABASE_URL=... python -m app.engine.retention forget <lead_id>` |

## 4. Rotasi secret (wajib setelah secret pernah tertulis di chat / bocor)
1. Buat nilai baru di penyedia (Anthropic console, kenari, @BotFather `/revoke`, Meta App Secret).
2. Ganti variable di Railway (atau file `infra/secrets/` di server) → service redeploy otomatis.
3. Password DB per role: ganti `DB_PASSWORD_APP_*` (shared + service), redeploy cost-gateway (bootstrap `ALTER ROLE`).
4. Password superuser Postgres Railway: ganti `POSTGRES_PASSWORD` di service Postgres **dan** pastikan `DATABASE_URL`
   pada cost-gateway ikut berubah (referensi `${{Postgres.DATABASE_URL}}`), lalu redeploy.
5. **Meta App "ARA Sales Agent" (App ID 942165575554779)**: App Secret sempat tertulis di chat (2026-12-16) → sebelum
   go-live: Meta → App settings → Basic → App secret → **Reset**, lalu set `META_APP_SECRET` baru di service **api** dan
   **webhook-receiver**. Token IG (system-user) tidak ikut berubah.
6. `IG_FERNET_KEYS` (api, staging): kunci enkripsi token IG. Bila hilang, token tidak bisa dibuka → cukup hubungkan
   ulang akun (`oauth_cli start/finish`). Rotasi: `NEW,OLD` lalu `rotate_all`, lalu buang OLD.

## 5. Menghubungkan akun Instagram (Unified login — Meta App baru)
Meta App baru tidak lagi punya "Instagram login"; dipakai Unified login (Configuration ID di `META_LOGIN_CONFIG_ID`).
1. `MSYS_NO_PATHCONV=1 railway ssh --service api -- python -m app.ig_gateway.oauth_cli start` → buka URL, login
   Facebook admin, pilih akun Instagram ARA → halaman `/oauth/ig` menampilkan code.
2. Dalam ±5 menit: `MSYS_NO_PATHCONV=1 railway ssh --service api -- python -m app.ig_gateway.oauth_cli finish --code <CODE>`
   → akun didaftarkan ke `ig_accounts` (login_path `facebook`), token tersimpan terenkripsi, tidak kedaluwarsa.
3. Publish otomatis baru aktif setelah `IG_GATEWAY_URL=http://127.0.0.1:8200` diset di service api (staging gabungan).
   Sejak itu SETIAP konten yang disetujui langsung diposting ke Instagram (tanpa jadwal = segera).

## 6. Mode TES balasan lead (koma) — staging saja
- Aktif bila env `LEAD_TEST_AGENTS_UNTIL` (service api) berisi tanggal ≤ 31 hari ke depan; lewat tanggal → otomatis kembali ke Claude.
- Matikan: `railway variables --service api --set LEAD_TEST_AGENTS_UNTIL=` (atau hapus variabel). **Wajib sebelum App Review / akun Meta Live.**


## 7. Batalkan / hapus postingan (sejak 2026-12-28, migrasi 0013)
- Telegram: `/hapus <nomor konten>` atau `/hapus <media id>` → tombol konfirmasi. Dashboard: Content → buka konten → "Batalkan posting" / "Hapus dari Instagram". Admin/approver; cukup satu orang.
- Konten **Terjadwal** → Dibatalkan (tidak menyentuh Instagram). Konten **Terbit** → approval `delete_media` atas nama penekan tombol → worker → ig-gateway `DELETE /{media-id}` → status Dihapus + notifikasi. Gagal → status kembali Terbit + notifikasi alasan; boleh diulang.
- **Hanya postingan buatan sistem** (ada di `content_items`). Postingan manual → `NOT_SYSTEM_CONTENT`, hapus lewat aplikasi Instagram.
- **Prasyarat Meta (sekali):** Use cases → Instagram API → Permissions → tambah `instagram_manage_contents`; masukkan juga ke konfigurasi Facebook Login for Business (config `META_LOGIN_CONFIG_ID`); lalu login ulang `oauth_cli start/finish` agar token membawa izin baru. Tanpa ini hapus gagal dengan `NOT_DELETED` (Meta menjawab error 100, sama dengan "media tidak ada" — sengaja tidak dianggap sukses). Untuk akun Live, izin ini ikut App Review.

## 8. Alur balasan komentar & DM (sejak 2026-12-28)
- **Komentar** dibalas otomatis **di kolom komentar** dengan template tetap (tanpa AI penulis → hemat token; AI hanya menilai spam/umum/penting). Umum → template terima kasih; penting (minta demo/penawaran, keluhan, skor tinggi) → template ajakan DM + notifikasi "📞 Komentar penting" ke sales. Spam diabaikan.
- **DM**: lead potensial/penting → draf AI menunggu approval kamu di Telegram/dashboard; pertanyaan umum → terkirim otomatis setelah jeda (bisa diambil alih).
- Tombol darurat: `/autopilot komentar off` (komentar kembali draf AI + approval manual), `/autopilot off` (semua DM manual). `/autopilot` menampilkan status keduanya.
- Ubah teks template: `COMMENT_TEMPLATE_TEXT` / `HANDOFF_TEXT` di `backend/app/core/reply_policy.py` (lewat commit/review; maks 300 karakter, tanpa angka/tautan), lalu deploy.
- Meta mode Development: hanya akun ber-role di app yang memicu webhook.

## 9. Generate gambar & video (sejak 2026-12-30, docs/MEDIA_ARCHITECTURE.md)
- **Telegram:** `/gambar <brief>` (alias `/image`) → caption + gambar AI → approval (pratinjau foto). `/video <brief>` → naskah presenter AI → **approval naskah** ("🎬 Buat video", estimasi biaya) → video dibuat (±2–10 menit) → pratinjau video → approval akhir → posting Reels.
- **Biaya terpisah:** `/cost` (Teks · Gambar · Video), web **Usage & biaya**. Limit: `/setlimit gambar 200rb`, `/setlimit video 1jt`, dan pastikan `/setlimit total` ≥ jumlah semuanya (mis. 1,8jt).
- **Mode uji tanpa token (sekarang):** service **cost-gateway** → Variables → `MEDIA_PROVIDER=fake`. Gambar/video palsu (ditandai "uji" di Usage) mengalir lewat pipeline, ledger, budget, Telegram & dashboard; ig-gateway **menolak mempostingnya** (`FAKE_ASSET`). Jalankan ulang `deploy/railway/seed_staging.sql` (bagian 3b: tarif `fake-image`/`fake-video` + budget `image`/`video`).
- **Saat token BytePlus ada (M4):** cost-gateway → `MEDIA_PROVIDER=byteplus`, `BYTEPLUS_API_KEY`, opsional `BYTEPLUS_BASE_URL`, `SEEDREAM_MODEL`, `SEEDANCE_MODEL`. Spike: 1 gambar + 1 video 5 detik, cek endpoint/field & tagihan, lalu ganti tarif SEMENTARA via `admin_cli price`.
- **Video gagal "TIDAK PASTI" (MEDIA_UNKNOWN):** submit timeout; sistem TIDAK mengirim ulang (Seedance tanpa idempotency). Cek dashboard BytePlus; reservasi ditutup sweeper dengan biaya estimasi.
- **FFmpeg** terpasang di image Docker backend (compose 1080×1920 h264/aac + validasi ffprobe). Video palsu tidak di-compose.
