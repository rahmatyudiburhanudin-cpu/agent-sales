# ARA Sales Agent

Multi-agent AI untuk tim sales **PT Aratech Nusantara Indonesia (ARA Technology)**:
- **Konten Instagram** feed/carousel: brief → Analis → Penulis → QA → disetujui manusia → posting.
- **Balasan lead** dari DM dan komentar Instagram (Fase 1, menunggu Meta App).

Tiga prinsip yang dijaga di kode **dan** di database:
1. **Persetujuan manusia wajib.** Tidak ada posting atau balasan tanpa approval `APPROVED`, dan hanya `api` yang boleh menulisnya (dijaga trigger DB).
2. **Kontrol lewat Telegram.** Brief, approval, laporan biaya, dan notifikasi semuanya ada di bot. Dashboard dibuat minimal.
3. **Biaya AI terkendali per rupiah.** Semua panggilan AI lewat cost-gateway (reserve → panggil → settle), dengan budget per bulan dan berhenti otomatis kalau habis.

| Dokumen | Isi |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Desain final (v1.8): panduan kerja |
| **[`docs/PROGRESS.md`](docs/PROGRESS.md)** | **Ceklis yang sudah dan belum dikerjakan. Mulai dari sini saat melanjutkan** |
| [`docs/DEPLOY_RAILWAY.md`](docs/DEPLOY_RAILWAY.md) | Deploy staging di Railway |
| [`AGENTS.md`](AGENTS.md) | Instruksi untuk AI coding assistant |

---

## Status (Desember 2026)

| Bagian | Status |
|---|---|
| Keamanan DB: role per container, trigger approval, ledger append-only, retensi | ✅ |
| cost-gateway: budget berprioritas, Claude & DeepSeek/kenari, alert 80%/100%, cron kurs/sweeper/ringkasan mingguan | ✅ live di Railway |
| Bot Telegram: menu, `/cost`, `/setlimit`, `/brief`, approval konten, notifikasi | ✅ live di Railway |
| Pipeline konten: Analis → Penulis → QA → approval (Setujui / Revisi / Tolak) | ✅ live di Railway |
| webhook-receiver (signature Meta) + halaman privacy / penghapusan data / OAuth | ✅ live di Railway |
| ig-gateway: token terenkripsi, OAuth, refresh + alert token | ✅ kode siap, menunggu Meta App |
| Posting ke Instagram, pipeline lead (DM/komentar) | ⏳ menunggu Meta App |
| Edit & Setujui, foto lampiran brief, dashboard web | ⏳ berikutnya |

Detail lengkap ada di [`docs/PROGRESS.md`](docs/PROGRESS.md).

---

## Cara pakai (bot Telegram)

Hanya akun Telegram yang didaftarkan admin yang dilayani bot. Ketik `/menu`, atau tekan tombol **Menu** di sebelah kolom ketik.

| Perintah | Fungsi | Siapa |
|---|---|---|
| `/menu` | Menu bertombol (buat konten, biaya, ubah limit, bantuan) | semua |
| `/brief <isi>` | AI menyusun caption, lalu draf dikirim untuk disetujui | admin, approver |
| `/cost` | Pemakaian dan sisa budget AI bulan ini, per layanan dan per agent | semua |
| `/setlimit <scope> <nominal>` | Ubah limit budget, mis. `/setlimit total 500rb` (pakai konfirmasi, tercatat di audit) | admin |
| `/help` | Penjelasan semua fitur | semua |

**Alur konten:**
```
/brief  →  Analis (sudut konten)  →  Penulis (caption + hashtag)  →  QA (fakta, klaim terlarang, CTA; maks 2x perbaikan)
        →  draf dikirim ke Telegram:  ✅ Setujui  ·  ✏️ Revisi (ketik catatan → AI tulis ulang)  ·  ❌ Tolak
        →  disetujui = masuk antrean posting (posting ke IG aktif setelah Meta App siap)
```

**Notifikasi otomatis ke admin:** budget 80%/100%, panggilan AI ditolak karena budget, konten gagal atau terhenti, kurs basi, token Instagram hampir kedaluwarsa, estimasi token meleset, dan ringkasan biaya mingguan (Senin 08:00 WIB).

**Mendaftarkan user** (dari container api):
```bash
python -m app.api.users add --name "Nama" --email nama@aratechnology.id --role approver --telegram-id <ID dari @userinfobot>
```
Role: `admin` (semua, termasuk ubah limit), `approver` (brief dan approval), `viewer` (lihat biaya).

---

## Arsitektur singkat

```
Telegram ⇄ telegram-bot ──token service──► api ──(api_role)──► PostgreSQL ◄──(worker_role)── worker
                ▲                            │                     ▲                          │
                └── stream "notifications" ◄─┴──── Redis ◄─────────┼──── cost-gateway ◄──────┘
                                                                   │      (satu-satunya pemegang key AI)
Meta ──► webhook-receiver (verifikasi signature) ──► stream "meta_events"
         ig-gateway (satu-satunya pemegang token IG, terenkripsi) ──► Instagram Graph API
```

```
packages/ara_common/      kanonikalisasi payload approval + HMAC (test vector beku)
backend/
  migrations/             skema, role DB per container, trigger penjaga, cron_runs
  app/api/                endpoint internal bot, /privacy, /data-deletion, /oauth/ig, CLI user
  app/telegram_bot/       bot: menu, /cost, /setlimit, /brief, approval, pembaca notifikasi
  app/engine/             pipeline konten, worker, debounce lead, retensi / lead forget, knowledge pack
  app/cost_gateway/       reserve → settle, budget, adapter LLM, alert, cron, endpoint admin
  app/ig_gateway/         token IG terenkripsi, OAuth Instagram Login, cron refresh
  app/webhook_receiver/   signature Meta → stream Redis, callback penghapusan data
  app/core/               secret (env/file), stream notifications
  tests/                  tes terhadap PostgreSQL sungguhan (cluster sementara)
knowledge/                knowledge pack untuk agent (SAAT INI DUMMY, karena repo publik)
infra/                    docker-compose, Caddyfile, ACL Redis (server sendiri)
deploy/railway/           seed staging + referensi pengaturan Railway
```

---

## Menjalankan tes
Butuh Python 3.11+ dan binary PostgreSQL 16+ (`initdb`, `pg_ctl`) di PATH. Docker tidak diperlukan.
```bash
python -m venv .venv
.venv/Scripts/pip install -e packages/ara_common -e "backend[test]"     # Linux/macOS: .venv/bin/pip
.venv/Scripts/python -m pytest packages/ara_common
cd backend && ../.venv/Scripts/python -m pytest
```
- Tes yang memanggil provider sungguhan hanya jalan dengan `ARA_LIVE=1` (Claude) atau `ARA_LIVE_KENARI=1`.
- Tes konkurensi debounce terhadap Redis sungguhan: `ARA_TEST_REDIS_URL=redis://localhost:6379/15`.

## Secret dan data
- Secret **tidak pernah di-commit**. Di server: file di `infra/secrets/` (lihat README di sana). Di Railway: variable per service.
- **Repo ini publik.** Jangan commit data customer, atau knowledge dan harga ARA yang asli. Jadikan repo privat dulu sebelum mengisi `knowledge/` dengan dokumen asli.
- kenari.id (reseller DeepSeek) **hanya untuk data dummy**. Balasan ke customer (lead) selalu memakai Claude.
