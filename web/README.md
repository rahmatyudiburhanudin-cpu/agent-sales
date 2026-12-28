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
| `API_URL` | Alamat api di jaringan internal. Railway: `http://${{api.RAILWAY_PRIVATE_DOMAIN}}:8000`; server: `http://api:8000` |

Akun dashboard dibuat lewat CLI di service api: `python -m app.api.users add --name … --email … --role admin|approver|viewer`
(password ditampilkan sekali). Service api butuh secret `jwt_signing_key` (env `JWT_SIGNING_KEY`, min. 32 karakter).
