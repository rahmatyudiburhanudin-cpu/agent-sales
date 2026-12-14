# Deploy sementara ke Railway (staging) — cara bulk

> Status: **staging untuk testing dengan data dummy**, sebelum pindah ke server cloud panel (ARCHITECTURE.md §9).
> Waktu setup: ± 20 menit. Semua variable dimasukkan **sekaligus** lewat **Raw Editor**, bukan satu per satu.

## File yang kamu pakai

| File | Isi | Di-commit? |
|---|---|---|
| `infra/secrets/railway/1-shared.env` | password DB per role, token service, kunci HMAC (acak) | **Tidak** (lokal saja) |
| `infra/secrets/railway/2-cost-gateway.env` | variable service cost-gateway (termasuk API key) | **Tidak** |
| `infra/secrets/railway/3-webhook-receiver.env` | variable service webhook-receiver | **Tidak** |
| `deploy/railway/seed_staging.sql` | kurs, tarif, budget, agent awal | Ya (tanpa secret) |
| `deploy/railway/*.toml` | referensi nilai Build/Deploy (Config-as-code sudah deprecated untuk service baru) | Ya |

Di device lain, buat ulang ketiga file `.env` dengan format template di bagian paling bawah dokumen ini.

---

## Langkah 1 — Buat project + database
1. Buka [railway.com](https://railway.com) → **New Project** → **Empty Project**.
2. Project **Settings** → region **Southeast Asia (Singapore)**.
3. Di canvas project: **+ Create** → **Database** → **Add PostgreSQL**.
4. **+ Create** → **Database** → **Add Redis**.
5. Pastikan nama service-nya tetap **`Postgres`** dan **`Redis`** (dipakai oleh referensi `${{Postgres.…}}` dan `${{Redis.…}}`).

## Langkah 2 — Shared Variables (bulk)
1. Project **Settings** → **Shared Variables** → klik **Raw Editor**.
2. Buka `infra/secrets/railway/1-shared.env`, **salin seluruh isinya**, tempel, klik **Update Variables**.

## Langkah 3 — Service `cost-gateway`
> **Config-as-code Railway sudah deprecated**: service baru (dibuat setelah 2026-08-28) tidak bisa memakai file `deploy/railway/*.toml`. Pengaturan diisi manual di Settings. File `.toml` tetap disimpan sebagai referensi nilai.

1. **+ Create** → **GitHub Repo** → pilih `MattYudha/AGENT-SALES` (izinkan akses Railway ke repo bila diminta).
2. Klik judul service di panel kanan → ganti nama menjadi **`cost-gateway`**.
3. **Settings → Networking**: **JANGAN** klik *Generate Domain* (service ini internal saja).
4. **Settings → Build**:

   | Field | Isi |
   |---|---|
   | Builder | **Dockerfile** (bukan Railpack) |
   | Dockerfile Path | `backend/Dockerfile` (alternatif: variable `RAILWAY_DOCKERFILE_PATH=backend/Dockerfile`) |
   | Watch Paths | `/backend/**`, `/packages/**` |

5. **Settings → Deploy**:

   | Field | Isi |
   |---|---|
   | Pre-deploy Command | `python -m app.db.bootstrap` |
   | Custom Start Command | `uvicorn app.cost_gateway.main:app --host 0.0.0.0 --port 8100` |
   | Healthcheck Path | `/health` (timeout `60`) |
   | Restart Policy | On Failure, max retries `5` |

6. Tab **Variables** → **Raw Editor** → tempel seluruh isi `infra/secrets/railway/2-cost-gateway.env` → **Update Variables**.
   Di Shared Variables, `PAYLOAD_HMAC_KEY` boleh bertanda "!" (belum dipakai): cost-gateway memang tidak memerlukannya. Jangan share secret ke Postgres/Redis.
7. **Deploy**. Di log **Pre-deploy** harus muncul:
   ```
   migrasi diterapkan: 0001_schema
   migrasi diterapkan: 0002_roles
   migrasi diterapkan: 0003_guards
   create app_api ∈ api_role
   create app_worker ∈ worker_role
   create app_costgw ∈ costgw_role
   ...
   ```
   Lalu healthcheck `/health` hijau.

## Langkah 4 — Service `webhook-receiver`
1. **+ Create** → **GitHub Repo** → repo yang sama → ganti nama menjadi **`webhook-receiver`**.
2. **Settings → Build**: Builder **Dockerfile**, Dockerfile Path `backend/Dockerfile`, Watch Paths `/backend/**` (satu pola per baris; jangan menulis beberapa pola dalam satu baris).
   Region (Settings → Scale): **Southeast Asia (Singapore)**. Railway kadang memilih US West sebagai default.
3. **Settings → Deploy**: Custom Start Command
   `uvicorn app.webhook_receiver.main:app --host 0.0.0.0 --port 8080 --proxy-headers --forwarded-allow-ips=*`,
   Healthcheck Path `/health`. **Tanpa** pre-deploy command.
4. **Settings → Networking → Generate Domain** (port **8080**). Kamu akan dapat `xxx.up.railway.app`.
5. **Variables** → **Raw Editor** → tempel isi `infra/secrets/railway/3-webhook-receiver.env` → **Update Variables**.
6. Deploy, lalu cek di browser: `https://<domain>.up.railway.app/health` → `{"status":"ok"}`.
   Membuka `/` saja memang `{"detail":"Not Found"}` (tidak ada halaman utama, disengaja).
   Uji verifikasi: `/webhooks/meta?hub.mode=subscribe&hub.verify_token=<META_VERIFY_TOKEN>&hub.challenge=12345` → `12345` (token salah → 403).
   Bila Railway menolak dengan "Free plan resource provision limit exceeded": upgrade ke Hobby.

## Langkah 4b — Service `api` (+ bot Telegram, khusus staging)
Dibuat lewat CLI (`railway add --service api`, lalu `railway service source connect --repo MattYudha/AGENT-SALES --branch main --service api`).
- Dockerfile Path `/backend/Dockerfile` (variable `RAILWAY_DOCKERFILE_PATH=backend/Dockerfile`), Healthcheck `/health`, tanpa domain publik.
- Start command (api + bot satu service karena batas trial; pisahkan setelah Hobby):
  `bash -c 'uvicorn app.api.main:app --host 0.0.0.0 --port 8000 & python -m app.telegram_bot.main & wait -n; exit 1'`
- Variables: `PORT=8000`, `API_DATABASE_URL=postgresql://app_api:${{shared.DB_PASSWORD_APP_API}}@${{Postgres.PGHOST}}:${{Postgres.PGPORT}}/${{Postgres.PGDATABASE}}`, `API_SERVICE_TOKEN`, `TELEGRAM_BOT_TOKEN`, `API_URL=http://127.0.0.1:8000`.
- Daftarkan admin: `railway ssh --service api -- python -m app.api.users add --name … --email … --role admin --telegram-id <ID dari @userinfobot>`.
- Bot hanya boleh jalan di SATU tempat. Error `Conflict: terminated by other getUpdates request` = ada instance lain (mis. di laptop) yang masih polling.

## Langkah 5 — Isi konfigurasi biaya (sekali)
1. Klik service **Postgres** → tab **Data** → **Query** (atau di laptop: `railway connect Postgres`).
2. Salin seluruh isi `deploy/railway/seed_staging.sql`, jalankan.
3. Hasil akhir menampilkan 4 baris budget (`total`, `claude`, `deepseek`, `lead_cap`) dan 2 agent (`penulis`, `lead_classifier`).

## Langkah 6 — Custom domain (opsional, bisa nanti)
1. Service `webhook-receiver` → **Settings** → **Networking** → **Custom Domain** → `hooks.agentsales.aratechnology.id`.
2. Railway menampilkan target **CNAME**. Tambahkan record itu di **Jagoan Hosting** (Zone Editor `aratechnology.id`):
   - Nama: `hooks.agentsales` · Tipe: `CNAME` · Nilai: (target dari Railway)
3. Tunggu sampai Railway menandai domain **Active** (sertifikat TLS otomatis).

## Langkah 7 — Uji cost-gateway dari dalam Railway
cost-gateway tidak punya URL publik (disengaja).

**Cara cepat (tanpa CLI):** service `cost-gateway` → tab **Console** → klik area terminal → ketik
```bash
python -m app.cost_gateway.smoke            # agent penulis (kenari)
python -m app.cost_gateway.smoke lead_classifier   # agent Claude
```
Menempel di terminal browser: **Ctrl+Shift+V** atau klik kanan → Paste (Ctrl+V biasa sering tidak jalan).

**Alternatif dari laptop:**
```bash
npm i -g @railway/cli
railway login
railway link                 # pilih project ini
railway ssh --service cost-gateway
# di dalam container:
python - <<'PY'
import os, json, urllib.request
req = urllib.request.Request("http://localhost:8100/v1/llm/complete", method="POST",
    data=json.dumps({"agent_role": "penulis", "system": "Jawab singkat.",
                     "messages": [{"role": "user", "content": "Tulis 1 kalimat caption untuk ARA Technology"}]}).encode(),
    headers={"Authorization": "Bearer " + os.environ["COSTGW_SERVICE_TOKEN"], "Content-Type": "application/json"})
print(urllib.request.urlopen(req, timeout=120).read().decode())
PY
```
- `200` + teks caption → alur reserve → kenari → settle → ledger berjalan.
- `503 PROVIDER_BALANCE` → kuota kenari/saldo Claude habis (lihat PROGRESS.md "Status provider").
- `503 COST_CONFIG` → Langkah 5 belum dijalankan.

---

## Kalau ada masalah

| Gejala | Penyebab & solusi |
|---|---|
| Pre-deploy gagal `permission denied to create extension "pgcrypto"` | User Postgres Railway bukan superuser di template tertentu. Jalankan `CREATE EXTENSION IF NOT EXISTS pgcrypto;` sekali lewat tab Data, lalu redeploy |
| Healthcheck cost-gateway gagal, log `password authentication failed for user "app_costgw"` | Shared variable `DB_PASSWORD_APP_COSTGW` berubah setelah role dibuat. Redeploy (pre-deploy akan `ALTER ROLE` dengan password terbaru) |
| Variable tampil literal `${{shared.…}}` | Shared Variables (Langkah 2) belum diisi, atau nama berbeda |
| `${{Postgres.…}}` kosong | Nama service database bukan `Postgres`. Ganti nama service, atau ubah referensinya |
| Healthcheck gagal 5 menit (Build & Deploy sukses) | Start command memakai `--host ::` (Python = IPv6 saja). Pakai `--host 0.0.0.0`. Cek juga `/ready` untuk koneksi DB |
| webhook-receiver 502 | Port domain tidak 8080. Settings → Networking → ubah target port ke 8080 |

## Batasan yang disadari
- **kenari.id** adalah reseller pihak ketiga: **hanya data dummy**. Balasan lead (P0) tetap wajib Claude.
- Shared Variables bisa direferensikan semua service di project; isolasi tetap terjaga karena tiap service hanya mereferensikan yang ia butuhkan. Di server sendiri isolasinya lebih ketat (file secret per container).
- Railway Singapore = data di luar Indonesia: cantumkan di kebijakan privasi bila dipakai untuk data customer.
- Redis Railway memakai user `default` (belum ACL per container). Aman selama Redis hanya diakses lewat private network. ACL ditambahkan saat worker dibuat.
- Biaya Railway: Hobby plan + pemakaian. Matikan service yang tidak dipakai.

---

## Template (untuk membuat ulang file `.env` di device lain)
Ganti `<acak>` dengan `python -c "import secrets;print(secrets.token_urlsafe(32))"` (HMAC: `secrets.token_hex(32)`).

**1-shared.env**
```env
DB_PASSWORD_APP_API=<acak>
DB_PASSWORD_APP_WORKER=<acak>
DB_PASSWORD_APP_COSTGW=<acak>
DB_PASSWORD_APP_IGGW=<acak>
DB_PASSWORD_APP_RETENTION=<acak>
COSTGW_SERVICE_TOKEN=<acak>
API_SERVICE_TOKEN=<acak>
PAYLOAD_HMAC_KEY=<hex 64 karakter>
```

**2-cost-gateway.env**
```env
PORT=8100
DATABASE_URL=${{Postgres.DATABASE_URL}}
DB_PASSWORD_APP_API=${{shared.DB_PASSWORD_APP_API}}
DB_PASSWORD_APP_WORKER=${{shared.DB_PASSWORD_APP_WORKER}}
DB_PASSWORD_APP_COSTGW=${{shared.DB_PASSWORD_APP_COSTGW}}
DB_PASSWORD_APP_IGGW=${{shared.DB_PASSWORD_APP_IGGW}}
DB_PASSWORD_APP_RETENTION=${{shared.DB_PASSWORD_APP_RETENTION}}
COSTGW_DATABASE_URL=postgresql://app_costgw:${{shared.DB_PASSWORD_APP_COSTGW}}@${{Postgres.PGHOST}}:${{Postgres.PGPORT}}/${{Postgres.PGDATABASE}}
COSTGW_SERVICE_TOKEN=${{shared.COSTGW_SERVICE_TOKEN}}
ANTHROPIC_API_KEY=<key Claude>
DEEPSEEK_API_KEY=<key kenari>
DEEPSEEK_BASE_URL=https://kenari.id/v1
```

**3-webhook-receiver.env**
```env
PORT=8080
WEBHOOK_REDIS_URL=${{Redis.REDIS_URL}}
META_VERIFY_TOKEN=<acak>
META_APP_SECRET=<App Secret Meta; sementara boleh acak>
```
