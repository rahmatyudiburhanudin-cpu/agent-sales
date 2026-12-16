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
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Operasional: monitor, CI, backup/restore, rotasi secret |
| [`AGENTS.md`](AGENTS.md) | Instruksi untuk AI coding assistant |

---

## Status (Desember 2026)

| Bagian | Status |
|---|---|
| Keamanan DB: role per container, trigger approval, ledger append-only, retensi | ✅ |
| cost-gateway: budget berprioritas, Claude & DeepSeek/kenari, alert 80%/100%, cron kurs/sweeper/ringkasan mingguan | ✅ live di Railway |
| Bot Telegram: menu, `/cost`, `/setlimit`, `/brief`, approval konten, notifikasi | ✅ live di Railway |
| Pipeline konten: Analis → Penulis → QA → approval (Setujui / Revisi / Edit & Setujui / Tolak) | ✅ live di Railway |
| webhook-receiver (signature Meta) + halaman privacy / penghapusan data / OAuth | ✅ live di Railway |
| ig-gateway: token terenkripsi, OAuth, refresh + alert token | ✅ kode siap, menunggu Meta App |
| Posting ke Instagram, pipeline lead (DM/komentar) | ⏳ menunggu Meta App |
| Knowledge asli (website + portofolio), backup harian, monitor eksternal, CI, e2e staging | ✅ |
| Foto lampiran brief (album + pratinjau di approval) | ✅ |
| Dashboard web | ⏳ berikutnya |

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
        →  draf dikirim ke Telegram:  ✅ Setujui  ·  ✏️ Revisi (catatan → AI tulis ulang)  ·  📝 Edit & Setujui  ·  ❌ Tolak
        →  disetujui = masuk antrean posting (posting ke IG aktif setelah Meta App siap)
```

**Notifikasi otomatis ke admin:** budget 80%/100%, panggilan AI ditolak karena budget, konten gagal atau terhenti, kurs basi, token Instagram hampir kedaluwarsa, estimasi token meleset, dan ringkasan biaya mingguan (Senin 08:00 WIB).

**Mendaftarkan user** (dari container api):
```bash
python -m app.api.users add --name "Nama" --email nama@aratechnology.id --role approver --telegram-id <ID dari @userinfobot>
```
Role: `admin` (semua, termasuk ubah limit), `approver` (brief dan approval), `viewer` (lihat biaya).

---

## Arsitektur

> Ringkasan dari [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) v1.8 (final). Detail lengkap, alasan setiap keputusan,
> skema tabel, dan risiko terbuka ada di sana. Kalau ada perbedaan, **ARCHITECTURE.md yang berlaku**.

### Prinsip desain
1. **Satu otak.** Semua status task, approval, dan lead disimpan di satu backend dan satu PostgreSQL. Telegram dan dashboard hanya pintu masuk.
2. **AI tidak bisa posting sendiri, dan ini dijamin secara teknis, bukan hanya lewat prompt.** Hanya `ig-gateway` yang bisa membuka token Instagram. Gateway ini hanya mengeksekusi approval `APPROVED` setelah menghitung ulang hash isinya, dan status `APPROVED` hanya bisa ditulis oleh role DB milik `api`.
3. **Hak minimum per container** di jaringan, database, dan Redis. Container pemegang token atau key berbayar (`ig-gateway`, `cost-gateway`) **tidak pernah punya route publik**.
4. **Setiap rupiah tercatat dan dibatasi.** Semua layanan AI berbayar hanya lewat `cost-gateway`: reserve → panggil → settle → ledger append-only.
5. **Alur deterministik.** Pipeline konten dan lead adalah state machine di kode. Model dipanggil di setiap langkah dengan output terstruktur (JSON), tanpa framework orkestrasi berat.
6. **Mudah dibangun tim kecil.** FastAPI + PostgreSQL + Next.js, Docker Compose di server sendiri. Fitur yang belum dibutuhkan pilot ditandai **[Nanti]**.

### Gambaran besar
```mermaid
flowchart LR
  subgraph Internet
    USER[Admin / Approver / Sales]
    META[(Meta: Instagram Graph API + webhook)]
    PROV[(Claude · DeepSeek · Seedance)]
    TGAPI[(Telegram API)]
  end
  subgraph Publik["Route publik"]
    WEB[web · Next.js]
    API[api · FastAPI]
    WHR[webhook-receiver<br/>app secret saja]
    MEDIA[media · GET presigned]
  end
  subgraph Internal["Jaringan internal saja"]
    ENG[worker<br/>pipeline + agents]
    COST[cost-gateway<br/>key AI · reserve→settle]
    IGG[ig-gateway<br/>token IG · read + write]
    TGB[telegram-bot]
    Q[[Redis]]
    DB[(PostgreSQL)]
    S3[(Storage S3)]
  end
  USER --> WEB --> API
  META -- webhook --> WHR -- XADD --> Q
  API --> DB
  ENG -- LLM --> COST --> PROV
  ENG -- read / write (approval valid) --> IGG --> META
  META -- ambil file --> MEDIA --> S3
  TGB <--> TGAPI
  TGB -- brief & keputusan (token service) --> API
  Q -- notifications --> TGB
  ENG <--> DB
  COST <--> DB
  IGG <--> DB
```

### Komponen
| Komponen | Tanggung jawab | Secret yang dipegang | Publik |
|---|---|---|---|
| **api** | Endpoint internal bot, keputusan approval (satu-satunya penulis `APPROVED`), brief, user, halaman `/privacy` `/data-deletion` `/oauth/ig` | kunci HMAC payload | Ya (hanya path publik) |
| **telegram-bot** | Menu, `/brief`, `/cost`, `/setlimit`, tombol approval, membaca stream `notifications`. **Tanpa akses DB** | token bot | Tidak (polling) |
| **worker** | Pipeline konten dan lead, agent, retensi | kunci HMAC payload | Tidak |
| **cost-gateway** | Satu-satunya pemegang key AI. Budget berprioritas, ledger, alert, cron (sweeper, kurs, ringkasan mingguan) | key Claude, DeepSeek | **Tidak** |
| **ig-gateway** | Satu-satunya pemegang token IG (terenkripsi Fernet). Read insight/komentar/DM, write publish/kirim dengan approval valid, refresh token | kunci Fernet | **Tidak** |
| **webhook-receiver** | Verifikasi `X-Hub-Signature-256` → stream `meta_events`; callback penghapusan data Meta | app secret Meta | Ya (`/webhooks/meta`) |
| **postgres / redis** | Data utama dan ledger; stream `meta_events` dan `notifications`, ZSET debounce | — | Tidak |

### Tim agent
| Agent | Tugas | Model (staging) |
|---|---|---|
| **Analis** | Brief → sudut konten, audiens, poin kunci, CTA | DeepSeek V4.1 Flash (koma.run) |
| **Penulis** | Caption + hashtag sesuai gaya brand dan knowledge | DeepSeek V4.1 Flash (koma.run) |
| **Editor/QA** | Cek fakta di luar knowledge, klaim terlarang, harga, CTA (panjang dicek kode). Maks 2x perbaikan | DeepSeek V4.1 Flash (koma.run) |
| **Lead Classifier** | Intent DM/komentar, skor 0–100, saring spam | Claude Haiku |
| **Lead Responder** [Fase 1] | Draf balasan + perlu eskalasi ke sales? | Claude |

**Aturan tetap:** balasan lead (P0, berisi data pribadi customer) **selalu Claude**. Request P0 ke DeepSeek ditolak cost-gateway dan dibatasi juga oleh constraint DB. Knowledge ARA = file markdown di `knowledge/`, digabung menjadi knowledge pack di system prompt (tanpa vector DB).

### Alur konten (feed/carousel)
```mermaid
stateDiagram-v2
  [*] --> BRIEF: /brief di Telegram
  BRIEF --> ANALYZING: Analis
  ANALYZING --> WRITING: Penulis
  WRITING --> TEXT_QA: Editor/QA
  TEXT_QA --> WRITING: perlu perbaikan (maks 2x)
  TEXT_QA --> FAILED: masih gagal → notif
  TEXT_QA --> AWAITING_APPROVAL: lolos
  AWAITING_APPROVAL --> WRITING: Revisi (catatan approver)
  AWAITING_APPROVAL --> SCHEDULED: Setujui / Edit & Setujui
  AWAITING_APPROVAL --> REJECTED: Tolak
  AWAITING_APPROVAL --> STALE: knowledge berubah (material)
  SCHEDULED --> PUBLISHING: jadwal tiba (ig-gateway)
  PUBLISHING --> QUOTA_WAIT: kuota publish IG habis
  PUBLISHING --> PUBLISHED
```
Setiap langkah berbayar bisa berhenti di **`BLOCKED_BUDGET`**, lalu dilanjutkan dari langkah yang sama setelah budget dinaikkan.

### Alur lead (DM dan komentar) [Fase 1]
```mermaid
stateDiagram-v2
  [*] --> COLLECTING: pesan masuk
  COLLECTING --> COLLECTING: pesan baru (timer debounce 75 dtk diulang)
  COLLECTING --> CLASSIFYING: sepi
  CLASSIFYING --> IGNORED: spam
  CLASSIFYING --> DRAFTING: Lead Responder
  DRAFTING --> SUPERSEDED: ada pesan lebih baru → run baru
  DRAFTING --> AWAITING_APPROVAL
  AWAITING_APPROVAL --> SENDING: Setujui / Edit & Setujui
  AWAITING_APPROVAL --> EXPIRED: jendela balasan (DM 24 jam) lewat
  SENDING --> SENT
  SENDING --> SEND_UNKNOWN: timeout → cek lewat read API, tidak retry otomatis
```
Pipeline berjalan **per percakapan, bukan per pesan**: "halo" lalu "kak mau tanya harga" dijawab dengan satu balasan. Maksimal satu run aktif per lead.

### Keamanan: role database per container
| Role | Dipakai | Boleh | Tidak boleh |
|---|---|---|---|
| `api_role` | api | **Satu-satunya** penulis `APPROVED`/`REJECTED` (atas nama approver terdaftar + hash cocok); briefs, users | budgets, usage_events, ig_tokens |
| `worker_role` | worker | runs, steps, content, messages, leads; `INSERT approvals` hanya `PENDING` | `UPDATE approvals.status`, budgets, ledger, token |
| `costgw_role` | cost-gateway | budgets, reservasi, `INSERT usage_events` | approvals |
| `iggw_role` | ig-gateway | baca approvals; tulis publish_jobs, ig_tokens | approvals, budgets |
| `retention_role` | retensi / `lead forget` | **hanya** mengosongkan teks/identitas + `anonymized_at` | perubahan lain apa pun |

Dipaksa dengan **GRANT per tabel/kolom** ditambah **trigger yang mengecek `current_user`**. `usage_events` dan `audit_log` append-only, bahkan untuk owner. `audit_log` tidak pernah berisi teks pesan atau data pribadi (hanya ID dan hash). Hash approval = HMAC-SHA256 dari bentuk kanonik payload (`ara_common`, test vector beku).

### Biaya: budget berprioritas
| Prioritas | Pekerjaan | Berhenti saat |
|---|---|---|
| **P0** | Balasan lead | `lead_cap` habis (tetap jalan walau budget total 100%) |
| **P1** | Pipeline konten | budget 100% |
| **P2** | Eksperimen, laporan | budget 80% |

- Alur **reserve → panggil → settle**. Baris budget dikunci `SELECT … FOR UPDATE ORDER BY lock_rank` supaya tidak deadlock.
- Periode = bulan kalender WIB. Kurs harian USD→IDR (ECB) + markup 3%.
- **Fail closed:** tanpa budget, harga, atau kurs, panggilan ditolak.
- Reservasi menggantung di-settle sebesar estimasi oleh sweeper.
- Notifikasi 80%/100% sekali per periode per scope. Pengaman spam DM: debounce, rate limit per pengirim, saringan Classifier murah, batas per percakapan.

### Privasi dan retensi
- Data customer: isi DM/komentar dan username. Dipakai hanya untuk menjawab dan menindaklanjuti calon pelanggan. Pemroses: Anthropic (AS) untuk balasan lead. DeepSeek tidak pernah menerima data customer.
- Retensi (usulan, final menunggu manajemen): pesan 12 bulan sejak pesan terakhir, konteks agent 90 hari, backup 30 hari. Berjalan otomatis dengan `retention_role`.
- Permintaan hapus (DM, email, atau callback Meta) → `lead forget <id>` menganonimkan semua tempat dalam satu transaksi, termasuk customer WON.

### Deployment
| Lingkungan | Isi |
|---|---|
| **Staging (sekarang)** | Railway: Postgres, Redis, cost-gateway, webhook-receiver, api (+ bot + worker dalam satu service karena batas trial). Data dummy. Panduan: [`docs/DEPLOY_RAILWAY.md`](docs/DEPLOY_RAILWAY.md) |
| **Produksi (target)** | Server cloud panel ARA, Docker Compose + Caddy (TLS otomatis), satu container per komponen, file secret per container, ACL Redis per container. Domain `agentsales.aratechnology.id`, `hooks.agentsales…`, `media.agentsales…` |

### Tahapan
| Fase | Hasil | Status |
|---|---|---|
| **0. Fondasi** | Keamanan DB, `ara_common`, cost-gateway, webhook-receiver, ig-gateway (token/OAuth), bot dasar + `/cost`, privasi, retensi, debounce | ✅ (sisa: infra server, DNS, monitor) |
| **1. Lead** | Konsumer webhook, ig-gateway read/kirim, Classifier + Responder, approval balasan, degrade mode, **app review Meta** | ⏳ menunggu Meta App |
| **2. Konten** | Brief Telegram, Analis → Penulis → QA, approval (Setujui/Revisi/Edit/Tolak), publish IG | 🟡 approval selesai; foto & publish berikutnya |
| **Pilot** | Operasi nyata konten, dashboard minimal (Login, Approvals, Leads, Content), hardening keamanan, backup | — |
| **5. Video Reels** [Nanti] | Seedance, cek audio, compose, publish Reels | — |

**Jalur kritis:** app review Meta dan verifikasi bisnis. Pilot lead tidak dijadwalkan pada tanggal tetap.

### Struktur repo
```
packages/ara_common/      kanonikalisasi payload approval + HMAC (test vector beku)
backend/
  migrations/             skema, role DB per container, trigger penjaga, cron_runs
  app/api/                endpoint internal bot, approval, /privacy, /data-deletion, /oauth/ig, CLI user
  app/telegram_bot/       bot: menu, /cost, /setlimit, /brief, approval, pembaca notifikasi
  app/engine/             pipeline konten, worker, debounce lead, retensi / lead forget, knowledge pack
  app/cost_gateway/       reserve → settle, budget, adapter LLM, alert, cron, endpoint admin
  app/ig_gateway/         token IG terenkripsi, OAuth Instagram Login, cron refresh
  app/webhook_receiver/   signature Meta → stream Redis, callback penghapusan data
  app/core/               secret (env/file), stream notifications
  tests/                  tes terhadap PostgreSQL sungguhan (cluster sementara)
knowledge/                knowledge pack agent: profil, layanan, portofolio, harga publik, aturan konten
ops/                      staging_check.py (monitor eksternal + e2e staging)
.github/workflows/        CI, monitor tiap 10 menit, e2e staging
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
- Repo ini **privat**. Tetap jangan commit secret atau data customer.
- kenari.id / koma.run (reseller pihak ketiga) hanya untuk konten dari knowledge publik, **tidak pernah data customer**. Balasan ke customer (lead) selalu memakai Claude.
