# web — dashboard ARA Sales Agent (Next.js 15)

Dashboard minimal (ARCHITECTURE.md §7): Login, Approvals, Leads, daftar Content. Next.js bertindak sebagai **BFF**:
token dari api disimpan di cookie HttpOnly milik web, dan api dipanggil lewat jaringan internal (path `/v1/*` di api
tidak bisa diakses dari internet).

```bash
npm install
API_URL=http://127.0.0.1:8000 npm run dev     # api lokal: uvicorn app.api.main:app --port 8000
npm run lint && npx tsc --noEmit && npm run build
```

| Env | Isi |
|---|---|
| `API_URL` | Alamat api. Satu jaringan privat (Railway/server): `http://${{api.RAILWAY_PRIVATE_DOMAIN}}:8000` / `http://api:8000`. Di Vercel: domain publik api (`https://api-production-….up.railway.app`) |
| `BFF_TOKEN` | **Hanya bila web di luar jaringan privat (Vercel).** Harus sama dengan env `BFF_TOKEN` di service api (min. 32 karakter). Tanpa token ini api menjawab 404 untuk `/v1/*` dari internet |

Akun dashboard dibuat lewat CLI di service api: `python -m app.api.users add --name … --email … --role admin|approver|viewer`
(password ditampilkan sekali; lupa → `python -m app.api.users reset-password --email …`). Service api butuh secret
`jwt_signing_key` (env `JWT_SIGNING_KEY`, min. 32 karakter).

## Deploy staging ke Vercel

1. Service **api** di Railway → Variables: tambah `JWT_SIGNING_KEY` dan `BFF_TOKEN` (nilai di `infra/secrets/railway/4-api.env`).
   Deploy ulang **cost-gateway** juga (pre-deploy `app.db.bootstrap` menerapkan migrasi `0012_auth_sessions`).
2. Vercel → Add New Project → import repo → **Root Directory: `web`** (framework Next.js terdeteksi otomatis).
3. Environment Variables: `API_URL` dan `BFF_TOKEN` (nilai di `infra/secrets/railway/5-vercel-web.env`) → Deploy.
4. Buka domain Vercel → login dengan akun dari CLI.

Catatan: dengan Vercel, isi percakapan lead lewat server Vercel, dan `/v1/*` di api terbuka ke internet (dijaga
`BFF_TOKEN` + login JWT). Ini untuk staging; target produksi tetap web di jaringan privat yang sama dengan api (§9).
