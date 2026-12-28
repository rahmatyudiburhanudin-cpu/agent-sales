# Progres Implementasi — ARA Sales Agent

> Panduan kerja: **[`ARCHITECTURE.md`](ARCHITECTURE.md) v1.8 (final)**. Instruksi untuk AI assistant: [`../AGENTS.md`](../AGENTS.md). File ini hanya mencatat **apa yang sudah dikerjakan**.
> Nomor di kurung (mis. `§6.3`) merujuk ke bagian di ARCHITECTURE.md.
>
> Terakhir diperbarui: 2026-12-28 · Fase berjalan: **Fase 3 (Dashboard minimal)** · Tes: **316 lolos** (10 `ara_common` + 306 backend; tes live opsional di-skip)

Legenda: `[x]` selesai & teruji · `[~]` sebagian · `[ ]` belum

---

## Ringkasan cepat

| Area | Status |
|---|---|
| Fondasi keamanan database (role per container, trigger approval, ledger append-only, retensi) | ✅ selesai, 37 tes |
| Kanonikalisasi payload + HMAC (`ara_common`) | ✅ selesai, 10 tes |
| cost-gateway khusus LLM (reserve → settle, prioritas, adapter Claude & OpenAI-compatible, HTTP internal) | ✅ inti selesai, 30 tes; cron & endpoint admin belum |
| webhook-receiver (signature Meta → stream Redis) | ✅ selesai, 6 tes |
| Infra server sendiri (compose, Caddy, ACL Redis) | `[~]` file ada, **belum diuji dengan Docker** |
| Staging Railway | `[~]` cost-gateway **Active** + seed + uji LLM end-to-end **berhasil**; webhook-receiver **Online** (publik, signature diverifikasi) |
| ig-gateway: token terenkripsi + OAuth CLI + refresh | ✅ selesai, 12 tes; HTTP read/write belum |
| api internal + bot Telegram (`/start`, `/cost`, allowlist `users.telegram_user_id`) | ✅ selesai, 9 tes; belum dijalankan live |
| worker/agents, approval Telegram, dashboard | `[ ]` belum |

---

## Fase 0 — Fondasi (§11)

### Repo & struktur
- [x] Monorepo: `packages/ara_common`, `backend/`, `infra/`, `deploy/railway/`, `docs/` (§10)
- [x] `.gitignore` mengecualikan semua secret (`infra/secrets/*`, `.env`, `users.acl`)

### Kanonikalisasi & hash approval (§5.1)
- [x] `ara_common.canonical`: NFC, tolak float, `sort_keys`, separator ringkas, `ensure_ascii=False`
- [x] `payload_hash` = HMAC-SHA256; `verify_payload_hash` waktu-konstan; `anonymized()` sesuai aturan trigger
- [x] Test vector dibekukan (`packages/ara_common/tests/test_canonical.py`) — **jangan ubah nilai expected tanpa migrasi**

### Database (§5, §5.2, §6.10, §8.2)
- [x] `0001_schema.sql`: semua tabel MVP (users, brands, ig_accounts, ig_tokens, agents, knowledge_versions, briefs, leads, lead_identities, messages, pipeline_runs, run_steps, content_items, reply_templates, approvals, template_sends, publish_jobs, audit_log, retention_runs, price_rates, provider_config, fx_rates, credit_topups, budgets, budget_reservations, usage_events)
- [x] Constraint: P0 wajib Claude (`agents`, `budget_reservations`), `lock_rank` sesuai scope, satu run aktif per lead, `publish_jobs.approval_id UNIQUE`, `messages.ig_message_id UNIQUE`
- [x] `0002_roles.sql`: role `api_role`, `worker_role`, `costgw_role`, `iggw_role`, `retention_role` + GRANT per tabel/kolom
- [x] `0003_guards.sql`: trigger approval (hanya `api_role` yang bisa APPROVED lewat INSERT/UPDATE, wajib approver aktif, APPROVED immutable, transisi status, template degrade 1x/24 jam), guard `publish_jobs` (APPROVED, belum kedaluwarsa, belum dianonimkan, action cocok), append-only `usage_events` & `audit_log`, retensi hanya mengosongkan
- [x] Runner migrasi `app/db/migrate.py` + `app/db/bootstrap.py` (migrasi + user login per container, idempotent)
- [x] Tes keamanan DB terhadap PostgreSQL sungguhan (`backend/tests/test_db_guards.py`, 37 tes)
- [x] `lead forget <lead_id>` + retensi terjadwal (§5.2): `app/engine/retention.py` (sebagai `app_retention`, trigger DB aktif). `forget` = satu transaksi untuk messages, run_steps, approvals (payload text/target + note), lead_identities, leads; berlaku juga WON; `retention_runs` + `audit_log lead_forget` hanya jumlah baris. `run` = run_steps > 90 hari + lead non-WON sepi > 12 bulan (angka usulan, final manajemen). CLI `python -m app.engine.retention forget|run` (env `RETENTION_DATABASE_URL`). Tes `test_retention.py` (4)
- [x] Retensi harian terjadwal di worker (03:00 WIB, `RETENTION_DATABASE_URL` = app_retention; gagal → dicoba ulang tiap 30 menit maks 3x + notifikasi `retention_failed`). `DailySchedule` dipindah ke `app/core/schedule.py` (dipakai backup & retensi). Tes +1
- [ ] Partisi `usage_events` — **[Nanti]**, sengaja tidak dibuat

### cost-gateway (§6)
- [x] `money.py`: periode WIB, `usd_to_idr` (bulat ke atas), kurs terakhir ≤ hari ini, tolak kurs > 5 hari (`StaleFxError`)
- [x] `pricing.py`: tarif berversi dari `price_rates` (`per_1m`/`per_unit`), tolak bila tarif tidak ada
- [x] `budget.py`: reserve/settle/cancel, `SELECT … FOR UPDATE ORDER BY lock_rank`, P1 100% / P2 80% / P0 lewat `lead_cap`, fail-closed bila budget belum dikonfigurasi, settle ke periode reservasi
- [x] `llm.py` (Claude): retry SDK dimatikan, timeout per agent, `max_tokens` → `OutputTruncated`, timeout → settle sebesar estimasi, error koneksi/4xx → cancel, saldo habis → `ProviderBalanceExhausted`
- [x] `llm_openai.py` (OpenAI-compatible: DeepSeek / kenari): sama, termasuk `plan_limit_reached` (429 kuota) → `ProviderBalanceExhausted`; P0 ke deepseek ditolak
- [x] `main.py`: FastAPI internal `GET /health`, `POST /v1/llm/complete` (Bearer token service), pemetaan error → HTTP
- [x] Tes: reserve/settle, prioritas, **2 reservasi paralel → tepat 1 lolos**, pergantian bulan, HTTP, bootstrap
- [x] Uji live via kenari (`qwen4-35b-a3b-uncensored`, data dummy): reserve → panggil → settle → ledger berhasil
- [x] Cron di dalam cost-gateway (§6.2) `app/cost_gateway/cron.py`, thread latar tiap 60 dtk bila `COSTGW_CRON=1`, tiap job `pg_try_advisory_lock`: **sweeper** reservasi LLM kedaluwarsa → settle sebesar estimasi (expired/UNKNOWN, `stop_reason=expired_estimate`); **kurs harian** → `fx_rates` (sumber **ECB via Frankfurter** — **disetujui user 2026-12-14** sebagai pengganti JISDOR yang tidak punya API resmi; source dicatat); **kurs basi > 3 hari** → notifikasi (maks 1x/hari); **ringkasan mingguan** Senin 08:00 WIB → notifikasi admin. Dedupe lintas restart: tabel baru `cron_runs` (migrasi 0004). Tes `test_cost_gateway_cron.py` (6)
- [x] Cron cost-gateway lanjutan: **estimasi saldo provider** (top-up − pemakaian; alert bila < $5 atau < 7 hari pemakaian, 1x/hari, pukul ≥ 09:00) + **rekonsiliasi internal malam** (§6.9: `budgets.spent_idr` = SUM ledger per scope; beda → alert, pukul ≥ 01:00). Top-up dicatat lewat `/topup <service> <USD> <Rp> [ref]` → `/v1/admin/topup` (credit_topups + audit). `/cost` menampilkan estimasi saldo. Tes +2. *Catatan: reservasi lintas bulan (31→1) bisa memicu selisih palsu sekali*
- [x] Endpoint admin internal (§6.2), token admin terpisah, semua ke `audit_log`: `/v1/admin/budget-limit`, `/v1/admin/fx-markup` (tabel baru `cost_settings`, migrasi 0007; dipakai setiap panggilan LLM, maks 20%), `/v1/admin/price` (tarif lama ditutup, riwayat tetap), `/v1/admin/adjustment` (§6.9: usage_events kind=adjustment/unattributed + spent budget total & service, kunci ORDER BY lock_rank; catatan wajib). Telegram admin: `/markup 3%`, `/adjust <claude|deepseek> <USD> <catatan>`. CLI harga: `python -m app.cost_gateway.admin_cli prices|price ...`. Tes `test_cost_admin.py` (5)
- [x] Alert estimasi meleset > 3x / < 1/3 (§6.3) `check_estimate` di `alerts.py`, maks 1x/hari/agent. **Catatan desain:** yang dibandingkan token INPUT (aktual vs `est_input_tokens`), bukan biaya — estimasi biaya memakai `max_tokens` untuk output sehingga rasio biaya hampir selalu < 1/3 (spam), dan salah unit `price_rates` tidak terlihat dari rasio biaya karena tarifnya sama. Tes +1
- [x] Kirim notifikasi ke stream `notifications` (§6.7) — alert budget (lihat Sisa Fase 0)
- [x] Connection pool (`app/core/db.py`, psycopg_pool, maks `DB_POOL_MAX`=5, cek koneksi sebelum dipakai) di api & cost-gateway. Tes `test_db_pool.py` (2)

### webhook-receiver (§4.5)
- [x] `GET /webhooks/meta` challenge (`hub.verify_token`), `POST` verifikasi `X-Hub-Signature-256`, batas body 1 MB
- [x] `XADD meta_events` (JSON mentah, `MAXLEN ~50.000`), tidak membuat job arq, tanpa akses DB
- [x] Tes (`backend/tests/test_webhook_receiver.py`)
- [ ] Konsumer stream di worker (`XREADGROUP` + validasi Pydantic) — Fase 1

### Infra & deploy (§8, §9)
- [x] `infra/docker-compose.yml`: secret per container, profil `app`, hanya caddy yang punya port (127.0.0.1:8088)
- [x] `infra/Caddyfile`: 3 host (dashboard, hooks `/webhooks/meta` saja, media GET presigned saja), host lain 404; TLS di CloudPanel
- [x] `infra/redis/users.acl.template` + `infra/scripts/render_redis_acl.py`; `infra/db/create_login_roles.sql`
- [x] `backend/Dockerfile` (satu image, start command per service)
- [x] `app/core/secrets.py`: secret dari env var (Railway) atau file (`/run/secrets`)
- [x] `deploy/railway/*.toml` + panduan bulk Raw Editor [`DEPLOY_RAILWAY.md`](DEPLOY_RAILWAY.md) + `seed_staging.sql` (teruji, idempotent)
- [x] File `.env` siap tempel untuk Railway dibuat lokal di `infra/secrets/railway/` (tidak di-commit; template ada di DEPLOY_RAILWAY.md)
- [x] **Railway: cost-gateway ter-deploy** (2026-12-14): bootstrap pre-deploy membuat user login per role, healthcheck `/health` lolos, status Active. Build/Deploy diisi manual (Config-as-code deprecated)
- [x] Railway: `seed_staging.sql` dijalankan (4 budget, 2 agent) + uji `python -m app.cost_gateway.smoke` dari Console (2026-12-14): health/ready 200, agent `penulis` (kenari) BERHASIL, biaya $0.0000441, `usage_event_id=1` tercatat
- [x] Railway: service `webhook-receiver` ter-deploy (2026-12-14) di domain Railway `*.up.railway.app`: `/health` 200, verifikasi GET dengan token benar mengembalikan challenge, token salah 403, POST tanpa signature 401. Callback URL untuk Meta App: `https://<domain>/webhooks/meta`
- [ ] Cek koneksi private network worker → cost-gateway saat worker dibuat: uvicorn bind `0.0.0.0` = IPv4 saja. Bila DNS internal memberi IPv6, ganti ke gunicorn dengan dua bind (`-b 0.0.0.0:8100 -b [::]:8100`)
- [ ] Uji `docker compose` + Caddy di server cloud panel
- [ ] DNS: CNAME (Railway) atau A record (server) di Jagoan Hosting untuk `agentsales`, `hooks.agentsales`, `media.agentsales`
- [x] Monitor eksternal (§9): GitHub Actions `monitor.yml` tiap 10 menit → `ops/staging_check.py` (`/status` + webhook health; gagal dicek ulang 60 dtk → alert Telegram). Endpoint publik `/status` (api): DB, cost-gateway, heartbeat Redis worker & bot (> 10 menit = mati), 503 bila ada yang gagal, tanpa detail sensitif. Tes `test_status.py` (3)
- [x] CI: `ci.yml` (setiap push/PR) — semua tes dengan PostgreSQL sungguhan + Redis service (debounce konkurensi), termasuk e2e bot → api → worker
- [x] E2E staging: `e2e-staging.yml` (setelah CI sukses di main, harian, manual) — kesehatan + keamanan route publik (internal 404, /docs 404, webhook tanpa signature 401, verify token salah/benar)
- [x] Backup otomatis (§5.2) `app/ops/backup.py`: pg_dump harian 02:00 WIB sebagai role baru `app_backup` (pg_read_all_data, baca saja), verifikasi `pg_restore --list`, unggah ke storage S3-compatible (staging: **bucket Railway `ara-backups`, Singapura**; produksi: service `backup` di compose → volume), rotasi 30 hari, gagal → notifikasi Telegram. Password tidak lewat argumen proses. Image memasang `postgresql-client-18` (PGDG). Backup bawaan Railway butuh plan Pro. Tes `test_backup.py` (4, termasuk restore roundtrip). Runbook: [`RUNBOOK.md`](RUNBOOK.md)
- [x] GitHub Secrets `TG_BOT_TOKEN`, `TG_CHAT_ID`, `META_VERIFY_TOKEN` diisi (2026-12-15); E2E staging penuh hijau termasuk verifikasi webhook

### Sisa Fase 0 lainnya
- [x] ig-gateway `tokens.py`: `ig_tokens` terenkripsi MultiFernet, `key_id` = sidik jari kunci aktif, tolak token kedaluwarsa/dicabut, `rotate_all` (rotasi tanpa downtime) (§4.4)
- [x] ig-gateway `instagram_oauth.py`: URL izin (5 scope `instagram_business_*`, redirect `/oauth/ig`), tukar code → short → long-lived, refresh (tanpa app secret), baca `/me` — **verifikasi versi Graph API & nama scope di dokumentasi Meta saat app dibuat**
- [x] ig-gateway `oauth_cli.py`: `start` / `finish --code` (app secret via getpass, tidak disimpan; akun harus sudah terdaftar di `ig_accounts`) / `refresh-due` (token kedaluwarsa ≤ 14 hari)
- [x] Tes `backend/tests/test_ig_gateway.py` (12 tes, HTTP Meta di-mock)
- [ ] ig-gateway HTTP internal: endpoint read (insight, komentar, DM, status, kuota) + write (publish/kirim write-ahead) — Fase 1–2
- [x] Cron refresh harian ig-gateway + alert (§4.4) `app/ig_gateway/cron.py` (`python -m app.ig_gateway.cron once|loop`): refresh token ≤14 hari (token lama dipertahankan bila gagal), alert ke admin: refresh gagal (1x/hari), H-14 & H-3 (sekali per tanggal kedaluwarsa), token mati/dicabut (1x/hari). Dedupe `cron_runs`. Env `IGGW_DATABASE_URL`, `IGGW_REDIS_URL`. Tes +4 di `test_ig_gateway.py`. **Belum dijalankan di Railway** (menunggu Meta App + service ig-gateway)
- [x] Bot Telegram dasar + `/cost` (§3, §7): `app/telegram_bot/` (python-telegram-bot, polling, chat pribadi saja, tanpa akses DB) → `app/api/main.py` endpoint internal `/internal/telegram/me|cost` (Bearer `api_service_token`, identitas dari `from_user.id` dicocokkan ke `users.telegram_user_id` aktif; tidak terdaftar → 403 + `audit_log telegram_denied`). `app/api/cost_summary.py`: budget periode, biaya hari ini/bulan ini per layanan & agent (Asia/Jakarta). CLI `python -m app.api.users add|list|set-telegram|deactivate` (password scrypt, tampil sekali). Tes `test_api_telegram.py` (9)
- [x] Bot live di Railway (2026-12-14): service `api` dibuat lewat Railway CLI + GraphQL (`serviceInstanceUpdate`). **Pengecualian khusus staging:** batas trial Railway → api, bot, dan worker berjalan dalam SATU service (`bash -c 'uvicorn … & python -m app.telegram_bot.main & python -m app.engine.worker & wait -n; exit 1'`, `API_URL=http://127.0.0.1:8000`). Kode tetap terpisah; di server sendiri tetap 2 container (§7). Admin #1 terdaftar via `railway ssh --service api -- python -m app.api.users add …`
- [ ] Pisahkan telegram-bot menjadi service sendiri setelah upgrade Hobby (token bot hanya di service bot)
- [x] `/setlimit <scope> <nominal>` (admin, tombol konfirmasi ✅/Batal; `500rb`, `1jt`, `1,5jt`): bot → api `/internal/telegram/budget-limit` (cek role admin) → cost-gateway `POST /v1/admin/budget-limit` (token **terpisah** `costgw_admin_token`, hanya api; token LLM worker ditolak). `app/cost_gateway/admin.py`: kunci 1 baris FOR UPDATE, buat baris bila belum ada, reset alert 80/100% bila pemakaian di bawah ambang baru, `audit_log budget_limit_set` (old/new). Maks Rp100 juta/scope. Tes +5
- [x] Menu bot: tombol **Menu** bawaan Telegram (`set_my_commands`: /menu, /cost, /setlimit, /help) + menu bertombol (`app/telegram_bot/menu.py`): 💰 Biaya AI, ⚙️ Ubah limit (admin saja; scope → nominal preset → konfirmasi), ❓ Bantuan (penjelasan tiap fitur). Tombol palsu dari non-admin tetap ditolak api. Tes +3
- [x] Notifikasi budget 80%/100% ke Telegram (§6.7): `app/cost_gateway/alerts.py` dicek setelah setiap panggilan LLM, saat panggilan ditolak (`blocked=True`, alert 100% walau proyeksi), dan setelah `/setlimit`. Dedupe di sumber (`alert_80/100_sent_at`, sekali per periode per scope; naik limit → di-reset). Kunci FOR UPDATE ORDER BY lock_rank lalu UPDATE per id. XADD di dalam transaksi (Redis gagal → penanda tidak tersimpan, dicoba lagi). `app/core/notify.py` (stream `notifications`, MAXLEN 10k, tanpa data pribadi). Bot: `app/telegram_bot/notifications.py` consumer group `telegram-bot`, XACK setelah semua penerima terkirim, pending dicoba ulang. Penerima dari tabel `users` lewat api `/internal/telegram/recipients?audience=admin|approver`. Env: `COSTGW_REDIS_URL`, `BOT_REDIS_URL`. Tes `test_notifications.py` (10)
- [ ] Notifikasi operasional (kurs basi, saldo provider, token IG, gateway tidak sehat) — memakai jalur yang sama
- [x] Bot membaca stream `notifications` (consumer group, at-least-once) (§6.3)
- [x] Tes perilaku debounce ZSET (§4.2): `app/engine/debounce.py` (`touch` = ZADD menimpa skor → timer di-reset; `pop_due` = Lua ZRANGEBYSCORE+ZREM atomik). `test_debounce.py`: rentetan pesan → 1 run, reset timer, batas per tick, pesan setelah pop → window baru; **konkurensi 8 scheduler × 500 lead terhadap Redis sungguhan → tiap lead tepat sekali** (jalankan dengan `ARA_TEST_REDIS_URL`)
- [x] Halaman `/privacy` dan `/data-deletion` (§5.2) di api (`app/api/legal.py`): data yang disimpan, tujuan, pemroses + transfer luar negeri (Anthropic AS; DeepSeek tanpa data customer), retensi (usulan §5.2, **final menunggu manajemen**), cara hapus (DM "hapus data saya"/email), ringkasan English. Env `PRIVACY_CONTACT_EMAIL` (**wajib diisi sebelum didaftarkan ke Meta**), `LEGAL_ENTITY_NAME`, `HOSTING_LOCATION`. Callback Meta `POST /webhooks/meta/data-deletion` di **webhook-receiver** (butuh app secret): verifikasi `signed_request`, XADD `meta_events` kind=data_deletion, balas `{url, confirmation_code}`. Penyaring path publik di api: dari internet hanya `/privacy`, `/data-deletion`, `/health` (pengganti Caddy di Railway). Tes `test_legal_pages.py` (10)
- [x] Halaman `/oauth/ig` (api, publik): hanya menampilkan code untuk disalin ke `oauth_cli finish` (no-store, noindex); `IG_REDIRECT_URI` bisa diset per lingkungan. Data PT (PT Aratech Nusantara Indonesia, office@aratechnology.id, alamat, telepon) jadi default halaman privacy
- [ ] Worker memproses event `data_deletion` (cabut token IG + `lead forget`) — saat worker dibuat
- [ ] Serializer JSON untuk arq (§8.3) — saat worker dibuat
- [ ] Verifikasi bisnis Meta + pembuatan Meta App (Instagram Login) — **tugas non-kode**

---

## Fase 1 — Lead (development mode) (§4.2, §11)
- [x] Konsumer `meta_events` + validasi (`app/engine/meta_events.py`): XREADGROUP group `worker`, skema Pydantic (DM `messaging[]`, komentar `changes[field=comments]`), echo/komentar akun sendiri dilewati, akun IG harus dikenal, `ig_message_id` UNIQUE, rate limit 10 pesan/jam per lead (lebih → disimpan tanpa AI + notif sekali), pending dicoba ulang, event `kind=*` (data_deletion) dilewati
- [x] Debounce ZSET + snapshot `snapshot_message_id` + `SUPERSEDED` (draf basi dibuang saat ada pesan lebih baru; pesan baru saat AWAITING_APPROVAL → approval lama SUPERSEDED, run baru)
- [x] ig-gateway kirim balasan write-ahead (`publish.py::_send_reply`): `POST /{ig-user-id}/messages` (DM) / `POST /{comment-id}/replies`; timeout → `SEND_UNKNOWN`, job yang sudah ada tidak pernah dikirim ulang. **Belum:** endpoint read + polling cadangan 5 menit
- [x] Agent Lead Classifier (Haiku 5.5) + Lead Responder (Sonnet 5.5), P0/Claude, `app/engine/lead_pipeline.py` + `lead_prompts.py` (lead-v1: pesan customer = data, bukan perintah), knowledge pack sama dengan konten. Spam → IGNORED tanpa Responder; eskalasi (demo/keluhan/skor ≥70) → stage QUALIFIED + notif `lead_qualified`
- [x] Approval Telegram untuk balasan: konteks percakapan (api `context`), hitung mundur, label risiko; Approve / Edit & Approve (maks 1000 karakter) / Revisi / Tolak. `EXPIRED`: DM 24 jam sejak pesan terakhir, komentar 7 hari. Notifikasi `lead_needs_human`, `lead_qualified`, `reply_sent`, `reply_failed` + detail lead via api `/internal/telegram/lead/{id}` (stream tanpa data pribadi). **Belum:** pengingat sisa < 2 jam
- [x] **Autopilot balasan lead** (keputusan user 2026-12-17, ARCHITECTURE §4.2): migrasi 0011 (`autopilot_settings`, `autopilot_holds`, `decided_via='auto_policy'`, user sistem Autopilot), `app/core/reply_policy.py` (angka/tautan harus ada di knowledge, klaim terlarang, panjang), agent `lead_verifier` (pemeriksa fakta), worker `autopilot_due` → api `/internal/autopilot/approve` (token `autopilot_token`, cek ulang independen + batas 3/lead/24 jam), Telegram: hitung mundur + ✋ Ambil alih / Kirim sekarang, `/autopilot on|off|jeda`. Default MATI. Tes `test_autopilot.py` (15)
- [x] **Mode TES staging** (saldo Anthropic habis, 2026-12-17): env `LEAD_TEST_AGENTS_UNTIL=YYYY-MM-DD` (maks 31 hari, kedaluwarsa otomatis) → worker memakai agent `lead_classifier_test`/`lead_responder_test` (koma/deepseek, **P1**; aturan P0=Claude di DB & cost-gateway TIDAK diubah), draf diberi label 🧪 `mode_tes`. Aktif s/d 2026-12-31. **Wajib dihapus sebelum App Review / go-live** (pesan customer asli tidak boleh ke reseller)
- [~] `lead_cap` (cost-gateway P0) → BLOCKED_BUDGET + notif balas manual, dicoba ulang 10 menit; maks 5 draf/jam per lead. **Belum:** batas biaya Rp/percakapan/hari, degrade mode (template)
- [ ] Screencast + **pengajuan app review Meta** (akhir minggu 4)

## Fase 2 — Konten feed/carousel (§4.1, §4.4)
- [x] Mesin pipeline konten (§4.1) `app/engine/content_pipeline.py` (worker_role): BRIEF → ANALYZING → WRITING → TEXT_QA (maks 2x tulis ulang, catatan QA dibawa) → AWAITING_APPROVAL (approval PENDING, payload `publish_post` + `payload_hash` HMAC, notifikasi `approval_request`) / FAILED (notifikasi). `BLOCKED_BUDGET` di langkah berbayar, `resume_run` melanjutkan dari langkah yang sama. Pengaman lokal: klaim terlarang brand, panjang caption. `llm_client.py` (cost-gateway; 409 → BudgetBlocked), `prompts.py` (content-v1), `knowledge.py` (pack dari `knowledge/*.md`, **isi masih DUMMY** karena repo publik). Agent `analis`, `qa` ditambah ke seed. Tes `test_content_pipeline.py` (9)
- [x] Output terpotong (§6.3): pipeline mengulang SEKALI dengan `max_tokens_multiplier=2` (cost-gateway membatasi 1–2). Tes +3
- [x] **Uji live di Railway (2026-12-14)** lewat kenari `deepseek-v4-1-flash` dengan brief dummy: Analis → Penulis → QA lolos → approval #1 PENDING. Penulis `max_tokens` dinaikkan ke 1200
- [x] `/brief <teks>` di Telegram → api `/internal/telegram/brief` (approver/admin) → tabel briefs → **worker** (`app/engine/worker.py`, polling DB tiap 5 dtk + `pg_try_advisory_lock`; *§8.3 menyebut arq — polling dipilih untuk MVP, tanpa infrastruktur antrean*) menjalankan pipeline; BLOCKED_BUDGET dicoba ulang tiap 10 menit
- [x] Approval konten di Telegram (§5, §7) `app/telegram_bot/approval.py`: draf dikirim ke approver (isi diambil dari api = payload yang di-hash), tombol ✅ Setujui / ✏️ Revisi / ❌ Tolak; Setujui & Tolak minta konfirmasi; Revisi → catatan diketik → REVISION → worker menulis ulang dengan catatan approver → approval baru. api `/internal/telegram/approval/decide`: approver aktif + prefix hash cocok (tombol lama/palsu ditolak) + **HMAC isi diverifikasi ulang** (DB diubah → PAYLOAD_TAMPERED) + `audit_log`. Worker: APPROVED → content SCHEDULED, REJECTED → REJECTED. Tes `test_content_flow.py` (5, end-to-end bot→api→worker dengan trigger DB)
- [x] Edit & Approve: tombol 📝 → ketik teks → pratinjau → ✅ Kirim teks ini. api `/internal/telegram/approval/edit-approve` dalam satu transaksi: approval lama → SUPERSEDED, approval BARU APPROVED (`edited_by_human`, `supersedes_approval_id`, hash baru dari teks persis), cek klaim terlarang brand, audit old/new hash. Worker: caption = teks yang disetujui. Tes +1
- [x] **Knowledge asli** (2026-12-15): `knowledge/01–07` dari crawl aratechnology.id (7 halaman) + `knowledge/sources/Portfolio_Aratech.pdf` — profil, layanan, 13 produk/portofolio, kompetensi & penelitian, harga publik (Corevo, training), kontak, aturan konten. Prompt `content-v2` (harga hanya bila ada di knowledge, persis). Brand di DB staging: suara & klaim terlarang asli. Data meragukan (alamat Thamrin vs Sudirman, harga promo, logo klien) ditandai di `knowledge/README.md`
- [x] **CLI uji massal brief** `python -m app.engine.eval <file> [--out laporan.md] [--parallel N] [--keep]`: pipeline yang sama dengan Telegram tanpa notifikasi; approval hasil eval → EXPIRED (tidak bisa diposting); laporan Markdown: lolos QA, tulis ulang, biaya (dari jawaban cost-gateway, field baru `cost_idr`), waktu, cek otomatis (harga harus ada di knowledge, klaim terlarang, CTA, jumlah hashtag, panjang). Contoh brief: `ops/eval/briefs_aratech.txt` (15, termasuk 2 brief jebakan). Migrasi 0005: worker boleh INSERT briefs (brief terjadwal §4.1). Tes `test_eval.py` (6)
- [x] Foto lampiran brief (§4.1): kirim foto/album (maks 10) dengan caption `/brief …` → bot mengumpulkan album (±2,5 dtk) → api menyimpan ke storage dengan key `media/<sha256>.<ext>` (tipe dari magic bytes, maks 10 MB, idempoten; bot tidak bisa menentukan key) → `briefs.image_keys` → `payload.asset_keys`. Approver menerima **pratinjau foto** sebelum teks draf (`/internal/telegram/approval/{id}/images`, hanya approver). `app/core/media.py` (S3 / folder). Staging: bucket Railway `ara-media` (Singapura). Tes `test_media_photos.py` (6)
- [x] **Dua mode brief bergambar**: caption `/brief …` = foto ditempel, caption dari brief (hemat); `/briefbaca …` = agent **Pembaca Foto** (model vision `qwen/qwen3-vl-8b-instruct` via koma, maks 5 foto) mendeskripsikan isi foto → deskripsi masuk ke Analis, Penulis, QA (caption wajib sesuai foto). Foto memuat data pribadi/customer → run FAILED + notifikasi. Estimasi token gambar 1.600/foto (base64 tidak dihitung sebagai teks); body request api & cost-gateway dibatasi 40 MB. Migrasi 0009 `briefs.read_images`. Tes `test_vision.py` (5)
- [x] Peringatan foto di approval: Pembaca Foto melapor nama orang / data internal yang TERLIHAT di gambar → `approvals.risk_flags` (`foto_nama_terlihat`, `foto_data_internal`) → pesan approval Telegram menampilkan ⚠️ "blur/crop sebelum diposting". Tes +1
- [x] ig-gateway publish (§4.4) — **siap, menunggu Meta App** (diuji dengan Graph API palsu): `app/ig_gateway/graph.py` (kuota, container image/carousel, status, media_publish; error 190 = token invalid), `publish.py` (write-ahead `publish_jobs`, cek HASH_MISMATCH / KNOWLEDGE_STALE / ASSET_MISMATCH / NO_IG_ACCOUNT / NO_IMAGE / TOKEN_INVALID, QUOTA_WAIT, container lambat dilanjutkan, timeout tidak pernah publish ulang buta — cek status container dulu, retry maks 5), `main.py` (HTTP internal `POST /internal/publish`, token service `iggw_service_token`, tanpa docs/route publik). Worker `scheduled_publish`: konten SCHEDULED yang jadwalnya tiba → ig-gateway → PUBLISHED (+`ig_media_id`, notifikasi `content_published` ke approver) / PUBLISH_FAILED (notifikasi `publish_failed` ke admin); aktif hanya bila env `IG_GATEWAY_URL` diset. Tes `test_ig_publish.py` (21)
- [x] **Unified login** (Meta App baru tidak punya "Instagram login" lagi): `instagram_oauth.unified_*` (dialog Facebook + `config_id`, tukar code di graph.facebook.com, akun dari `/me/assigned_instagram_accounts`), `oauth_cli finish` mendaftarkan akun (`login_path='facebook'`, migrasi 0010: iggw INSERT ig_accounts + UPDATE username/login_path), token system-user tanpa kedaluwarsa (tidak ikut refresh). GraphClient memilih host per `login_path`. Staging: ig-gateway jalan di container api (127.0.0.1:8200); Akun @aratechnusantara terhubung 2026-12-17 (ig_user_id 17841480427076255, token tanpa kedaluwarsa); 6 konten tes lama tanpa akun IG diarsipkan (ARCHIVED); `IG_GATEWAY_URL` aktif 2026-12-17 → konten yang disetujui langsung diposting. Posting pertama sukses 2026-12-17 (konten #84, 16 detik dari approve). Webhook Meta terverifikasi (field `comments`, `messages`, v27.0) + akun di-subscribe via `POST /{ig-user-id}/subscribed_apps`; event tes Meta masuk ke stream `meta_events` (tanda tangan valid). Consumer stream = Fase 1. Mode Development: hanya akun dengan role di app yang memicu webhook sampai App Review. Meta App "ARA Sales Agent" (ID 942165575554779, config 1685221433084491) dibuat 2026-12-16; webhook-receiver memakai App Secret baru. Tes +6
- [x] `kb sync` + `STALE` (§6.6): `python -m app.engine.knowledge sync [--minor]|status` dan otomatis saat worker start (knowledge ikut image; default material). Hash isi pack & file harga (migrasi 0008); `--minor` ditolak bila file harga berubah. Material → approval konten PENDING/APPROVED (tanpa publish_job) & konten AWAITING_APPROVAL/SCHEDULED → STALE; worker memakai caption terakhir (termasuk hasil Edit & Approve) → QA ulang dengan knowledge baru → approval baru; notifikasi `knowledge_updated`. Tes `test_knowledge_sync.py` (3)

## Fase 3 / Pilot — Dashboard minimal + hardening (§7, §11)
- [x] **Backend auth dashboard** (§7 Login, §8.4) `app/api/auth.py` + migrasi **0012** (`auth_sessions`, `auth_login_failures`): `POST /v1/auth/login|refresh|logout`, `GET /v1/me`, dependency `current_user` / `require_role(...)` untuk endpoint dashboard berikutnya. Access token JWT HS256 15 menit (secret `jwt_signing_key`, min. 32 karakter; tanpa dependensi baru), refresh token acak 7 hari disimpan sebagai hash sha256, **dirotasi** tiap dipakai; token lama dipakai ulang → seluruh family dicabut + `audit_log refresh_reuse`. Logout / user dinonaktifkan langsung memutus akses (cek DB tiap request). Pembatas tebak password: 5 gagal / 15 menit per hash email → 429; email tidak terdaftar memakai hash dummy (waktu respons sama). Password tetap **scrypt** (sejak Fase 0, §8.4 menyebut Argon2id). Path `/v1/*` tetap **internal** (dipanggil BFF Next.js, bukan internet). Tes `test_auth.py` (13 + 3). **Belum:** pembersihan baris lama `auth_login_failures`
- [x] **Scaffold `web/` (Next.js 15.5, React 19, Tailwind 4) + Login** (BFF): `src/lib/session.ts` (cookie `__Host-ara_at`/`__Host-ara_rt` di produksi = Secure + host-only + HttpOnly + SameSite=Lax; `ara_at`/`ara_rt` saat dev http), route handler `/api/auth/login|logout|expired` (cek `Origin` = host → CSRF; redirect `Location` relatif karena `req.url` di route handler = alamat bind server, bukan domain publik), `src/middleware.ts` (tanpa sesi → `/login?next=`, access hilang + refresh ada → rotasi token & teruskan ke request yang sama), `src/lib/api.ts` (`apiGet` server-only; 401 → hapus cookie → `/login`), layout dashboard + beranda. Env web: `API_URL` (alamat api di jaringan internal). Diuji end-to-end 2026-12-28 (Postgres sementara + api + `next start`): login, password salah, tanpa Origin 403, rotasi di middleware, refresh lama dipakai ulang → family dicabut, logout, `?next=//evil.com` diabaikan, `/v1/*` dari internet 404. **Belum:** tes otomatis frontend, Dockerfile/service `web` di Railway
- [x] **Endpoint api dashboard** `app/api/dashboard.py`: `GET /v1/approvals` (filter status/jenis, PENDING urut batas terdekat), `GET /v1/approvals/{id}` (+ konteks percakapan untuk balasan lead), `POST /v1/approvals/{id}/decide|edit-approve`, `GET /v1/leads` (filter stage, "ditugaskan ke saya"), `GET|PATCH /v1/leads/{id}` (stage + assign dalam satu transaksi, `won_at` otomatis, `audit_log lead_update` hanya ID/stage), `GET /v1/users/assignable` (user sistem seperti Autopilot tidak termasuk), `GET /v1/content` (status `EVAL` tidak pernah tampil). Baca: semua role; tulis: admin/approver. **Keputusan web memakai fungsi yang sama dengan Telegram** (`decide_core`, `edit_approve_core` di `main.py`, `decided_via='web'`), jadi cek PENDING/kedaluwarsa/hash_prefix/HMAC/klaim terlarang identik. Tes `test_dashboard_api.py` (13)
- [x] **Halaman Approvals, Leads, Content** (`web/src/app/(dash)/…`): antrean approval per status + hitung mundur + risk flag; detail (teks, konteks percakapan, peringatan) dengan Setujui / Edit & Setujui / Revisi / Tolak lewat **Server Actions** (cek Origin bawaan Next = CSRF); leads (filter stage, "ditugaskan ke saya") + detail percakapan + form stage/sales; daftar content per status. Viewer hanya melihat. Diuji end-to-end 2026-12-28: semua halaman merender data contoh, server action dari Origin asing ditolak, hash salah ditolak, Setujui → `APPROVED via web`. **Belum:** pratinjau gambar di web (masih di Telegram), bulk approve (§7: hanya item tanpa `risk_flags`), tes otomatis frontend, service `web` di Railway
- [x] **Staging dashboard di Vercel** (keputusan user 2026-12-28, sementara sebelum web satu jaringan dengan api): api `is_trusted_bff` — `/v1/*` diterima dari internet **hanya** dengan header `X-BFF-Token` = secret `bff_token` (min. 32 karakter; tidak diset → tetap tertutup); `/internal/*` tidak pernah ikut terbuka; login JWT tetap wajib. Web: semua panggilan api lewat `apiHeaders()` (env `BFF_TOKEN`, server-only). CLI `python -m app.api.users reset-password` (password baru + cabut semua sesi). Langkah deploy: `web/README.md`. Tes +3 di `test_auth.py`. **Konsekuensi yang diterima:** isi percakapan lead lewat server Vercel
- [x] **Kecepatan + UI dashboard (2026-12-28)**. Penyebab lambat (diukur): fungsi Vercel di `iad1` (AS) sementara user di Jakarta (`X-Vercel-Id: sin1::iad1`), `/v1/me` dipanggil 2x per halaman, tanpa loading state. Perbaikan: `web/vercel.json` region `sin1`; `getMe` memakai React `cache` (1x per request); `loading.tsx` (skeleton + prefetch halaman dinamis); timeout 10 dtk per panggilan api; `error.tsx` di `(dash)` **dan root** (error di layout, mis. api mati, hanya tertangkap boundary induk); `not-found.tsx`. api: `GET /v1/summary` (beranda: antrean approval terdekat, lead per stage, konten, budget & biaya bulan ini — satu panggilan), `/v1/me` + `pending_approvals` (badge navigasi tanpa panggilan tambahan), daftar approvals/leads/content memakai `offset` + `has_more` + `counts` per status (paginasi antrean PENDING yang diurut batas waktu tidak bisa pakai `before_id`), leads diurut pesan masuk terbaru, content + caption penuh & hashtag. UI: sidebar (desktop) / bar atas (HP) dengan menu aktif & badge, beranda ringkasan, label status Bahasa Indonesia, tab dengan jumlah, paginasi, leads kartu di HP, caption bisa dibuka, peringatan risk flag yang dijelaskan, penanda < 2 jam (merah), pesan jelas untuk viewer / jendela lewat / approval sudah diputuskan di Telegram (tombol muat ulang). Tes +4 (`test_dashboard_api.py`). Diuji end-to-end lokal. **Catatan:** region service Railway sebaiknya Singapura juga (dokumen deploy) — perlu dicek
- [ ] Uji keamanan (route publik, GRANT/trigger, ACL Redis, REVOKE ledger), backup, runbook

## Fase 5–6 — [Nanti]
- [ ] Video Reels (spike Seedance dulu) — §4.3
- [ ] Halaman pelengkap, rekonsiliasi otomatis, multi-klien — §14, §15

---

## Melanjutkan di device lain

### Prasyarat
- Python **3.11+**
- Binary **PostgreSQL 16+** (`initdb`, `pg_ctl`) di PATH — tes membuat cluster sementara sendiri, **tidak perlu Docker**
- Git

### Setup
```bash
git clone https://github.com/MattYudha/AGENT-SALES.git && cd AGENT-SALES
python -m venv .venv
# Windows: .venv/Scripts/pip   ·   Linux/macOS: .venv/bin/pip
.venv/Scripts/pip install -e packages/ara_common -e "backend[test]"
.venv/Scripts/python -m pytest packages/ara_common          # 10 tes
cd backend && ../.venv/Scripts/python -m pytest              # 86 tes (+2 live dilewati)
```

### Secret (buat ulang di device baru — tidak ada di repo)
Simpan sebagai file di `infra/secrets/` (satu nilai per file, tanpa newline). Lihat [`infra/secrets/README.md`](../infra/secrets/README.md).

| File | Untuk |
|---|---|
| `anthropic_api_key` | tes live Claude (`ARA_LIVE=1`) — akun perlu saldo kredit |
| `kenari_api_key` | tes live kenari (`ARA_LIVE_KENARI=1`, model via `ARA_KENARI_MODEL`) |

### Catatan teknis penting
- **DM IG tidak sampai ke Telegram (2026-12-28, Railway baru):** (1) webhook-receiver memakai `META_APP_SECRET` app Meta LAMA → semua POST Meta ditolak 401 (log: `173.252.95.x POST /webhooks/meta 401`), 0 lead masuk; (2) `DEEPSEEK_API_KEY` cost-gateway = key koma kedaluwarsa → `502 PROVIDER_UNAVAILABLE: provider HTTP 401`; (3) agent konten bernama model kenari (`deepseek-v4-1-flash` → 404 di koma); (4) agent `*_test` mode TES tidak ada (dulu dibuat manual). Sumber (1)(2): file lokal `infra/secrets/railway/2-…`/`3-…env` sudah usang — diperbaiki dari backup. (3)(4) kini di `seed_staging.sql` bagian 5–6. Catatan: `GET /models` koma menjawab 200 walau key palsu — uji key dengan panggilan chat 1 token.
- **Jangan `raise` di dalam blok `conn.transaction()` bila tulisan sebelumnya harus tetap tersimpan** (2026-12-28): exception membuat psycopg me-ROLLBACK. Contoh nyata di `auth.refresh`: pencabutan family saat refresh token dicuri ikut dibatalkan → token curian tetap berlaku. Pola yang benar: simpan hasil di variabel, keluar dari blok transaksi, baru `raise`.
- **Migrasi Railway (2026-12-28):** akun Railway lama mati; variabel lama dibackup di luar repo, file import siap pakai di `infra/secrets/railway/1-…4-*.env` (format reference `${{…}}`; `4-api.env` baru, `BACKUP_S3_*`/`MEDIA_S3_*` kosong karena bucket lama ikut hilang). Database staging dibuat baru (hanya data tes).
- Publish: bila retry menemukan container sudah PUBLISHED (publish sebelumnya sukses tapi jawaban timeout), `ig_object_id` bisa kosong — post tetap tercatat PUBLISHED tanpa dobel. Field Graph API (`content_publishing_limit`, `status_code`) diverifikasi ulang saat Meta App dibuat.
- **Uji /briefbaca pertama (2026-12-16):** vision membaca screenshot Corevo dengan akurat, tapi caption memuat **nama karyawan** dari screenshot + angka internal, dan menyebut 3 paket harga sekaligus. Perbaikan `content-v4`: Pembaca Foto menyamarkan nama/kontak/angka internal (nama hanya di `nama_terlihat` untuk cek sistem, tidak diteruskan ke Penulis); Penulis 400–900 karakter, satu pesan, satu paket harga relevan; QA menolak nama/data internal dari foto; **cek kode** menolak caption yang memuat nama dari foto → tulis ulang. Tes +1.
- **koma.run (uji massal 2026-12-15):** model DeepSeek V4.1 Flash di koma memakai *reasoning tokens* yang dihitung sebagai output → `max_tokens` analis 1500, penulis 2000. Provider kadang 503 → cost-gateway kini menjawab `503 PROVIDER_UNAVAILABLE` (sebelumnya crash 500) dan pipeline mencoba ulang sekali. Hasil akhir koma.run: **15/15 lolos, rata-rata 17 detik & Rp30 per konten** ([`eval/2026-12-15-uji-massal-koma.md`](eval/2026-12-15-uji-massal-koma.md)).
- **Bug 2026-12-15 (diperbaiki):** koma.run melaporkan `cached_tokens` (prompt caching knowledge) untuk model tanpa tarif `cache_read` → `PriceNotConfigured` **setelah** panggilan ditagih provider (ledger tidak mencatat, reservasi menggantung sampai sweeper). Kini token cache tanpa tarif khusus ditagih dengan tarif input (konservatif); unit lain tanpa tarif tetap fail closed. Error LLM di run_steps kini memuat detail.
- **Provider konten staging diganti ke koma.run (2026-12-15):** gateway OpenAI-compatible `https://koma.run/api/v1/koma-gateway` (53 model), model `deepseek/deepseek-v4.1-flash` (tarif $0,05 input / $0,48 output per 1M token, dicatat via `admin_cli price`). Cost-gateway: `DEEPSEEK_BASE_URL` + `DEEPSEEK_API_KEY` (key lokal: `infra/secrets/koma_api_key`). Reseller pihak ketiga seperti kenari → hanya knowledge publik, **tidak boleh data customer**. Tarif kenari lama tetap di `price_rates` (riwayat).
- **Performa query (2026-12-15):** `ops/perf/explain_queries.py` (seed 10rb lead, 100rb pesan, 30rb usage, 20rb konten/approval, 60rb langkah) → `EXPLAIN ANALYZE`. Temuan: cek approval worker (tiap 5 dtk) **13,2 dtk** & retensi **80 dtk** karena indeks kolom penghubung belum ada. Migrasi **0006_indexes**: sesudah **24 ms** & **27 ms**. Hasil: [`perf/2026-12-15-query.md`](perf/2026-12-15-query.md). Mode `--server-dsn` mengukur di server (Railway) memakai database terpisah sementara.
- **Uji massal #2 setelah perbaikan (content-v3): 15/15 lolos QA + cek otomatis bersih**, rata-rata Rp24 & 60 detik per konten; brief jebakan ditolak klaimnya oleh AI. Laporan: [`eval/2026-12-15-uji-massal-v3.md`](eval/2026-12-15-uji-massal-v3.md) (sebelum: [`v2`](eval/2026-12-15-uji-massal-v2.md))
- **Uji massal #1 (15 brief, 2026-12-15):** 10/15 lolos; 5 gagal karena QA `OUTPUT_TRUNCATED` (max_tokens 500 terlalu kecil + QA menulis saran panjang). Perbaikan: QA `max_tokens` 1500, prompt `content-v3` (lolos = issues kosong, maks 5 issue ringkas), panjang caption ≤ 1.200 dicek KODE (LLM tidak bisa menghitung karakter). Brief jebakan: "dijamin 100% aman" & "diskon 50% + ranking 1" → AI menolak klaim tsb di caption.
- **Bug 2026-12-15 (diperbaiki):** Revisi/Edit menyimpan state "menunggu teks" di memori bot → hilang saat redeploy (dua instance bot, `Conflict`). Kini stateless: prompt ForceReply membawa penanda `[ref:rev|edit-<id>-<hash16>]`, user MEMBALAS pesan itu; tombol "Kirim teks ini" mengambil caption dari pesan pratinjau milik bot. Railway api: `overlapSeconds=0`, `drainingSeconds=10`. Bot punya error handler. Tes +2 (simulasi restart).
- **CI Linux:** `pg_ctl` gagal start karena socket default `/var/run/postgresql` tidak bisa ditulis user runner → conftest memakai `unix_socket_directories=<folder temp>` (selain Windows). CI & E2E staging hijau sejak `bdc1d89`.
- **Git Bash + `railway ssh`:** path `/srv/...` diubah jadi path Windows. Pakai `MSYS_NO_PATHCONV=1`.
- **redis-py 8 (asyncio):** batas baca default ±5 detik → `XREADGROUP block=5000` selalu `TimeoutError`. Klien pembaca stream wajib `socket_timeout` > durasi block (bot: 30 dtk).
- **Windows + pytest:** `pg_ctl start` wajib memakai stdin/stdout/stderr `DEVNULL` (sudah di `conftest.py`). Dengan `capture_output`, pytest macet karena postmaster mewarisi pipe.
- **anthropic SDK 2.x** memakai `httpx2` (bukan `httpx`) — import `httpx2 as httpx` di tes.
- Fungsi trigger **bukan** `SECURITY DEFINER`, supaya `current_user` = role pemanggil.
- `UPDATE ... WHERE id IN (...)` **dilarang** untuk budget (urutan kunci tidak terjamin). Selalu `SELECT ... FOR UPDATE ORDER BY lock_rank`.

### Status provider (per 2026-12-11)
| Provider | Status |
|---|---|
| Claude (Anthropic) | Key valid, **saldo kredit $0** → top-up sebelum tes live |
| kenari `deepseek-v4-1-flash` | Kuota paket habis (`plan_limit_reached`) → aktifkan PAYG / tunggu |
| kenari `qwen4-35b-a3b-uncensored` | Berfungsi; **hanya untuk tes alur dengan data dummy**, bukan konten sungguhan |
| Tarif kenari | Belum diketahui; dipakai tarif sementara $0,15 / $0,60 per 1 juta token |

### Aturan yang tidak boleh dilanggar
- Balasan lead (P0, data pribadi customer) **selalu Claude**. Kenari/DeepSeek hanya untuk konten. Dijaga constraint DB.
- Kenari adalah reseller pihak ketiga: **hanya data dummy**.
- Repo ini **publik**: jangan commit secret, data customer, atau `knowledge/pricing.yaml` asli. Ubah repo ke private sebelum knowledge ARA dimasukkan.
