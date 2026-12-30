# infra/secrets

File di folder ini **tidak pernah di-commit** (lihat `.gitignore`). Satu file = satu secret, isinya nilai mentah tanpa newline.
Docker Compose me-mount setiap file **hanya** ke container pemiliknya (ARCHITECTURE.md bagian 5 dan 8).

| File | Dipakai oleh | Cara membuat |
|---|---|---|
| `anthropic_api_key` | cost-gateway | Console Anthropic → API Keys. Pasang batas pengeluaran di console |
| `deepseek_api_key` | cost-gateway | Platform DeepSeek (hanya untuk pipeline konten) |
| `meta_app_secret` | webhook-receiver | Meta App → Settings → Basic → App Secret |
| `meta_verify_token` | webhook-receiver | String acak, didaftarkan juga di konfigurasi webhook Meta |
| `ig_fernet_keys` | ig-gateway | `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` (beberapa kunci dipisah koma, kunci aktif di depan) |
| `payload_hmac_key` | api, worker, ig-gateway | `python -c "import secrets; print(secrets.token_hex(32))"` |
| `telegram_bot_token` | telegram-bot | @BotFather |
| `api_service_token` | api, telegram-bot | `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `costgw_admin_token` | api, cost-gateway | sama seperti di atas (terpisah dari token LLM; worker tidak memegangnya) |
| `db_password_app_backup` | backup | `python -c "import secrets; print(secrets.token_urlsafe(24))"` (role `app_backup` = pg_read_all_data) |
| `jwt_signing_key` | api | `python -c "import secrets; print(secrets.token_hex(32))"` |
| `byteplus_api_key` | cost-gateway (env `BYTEPLUS_API_KEY`) | BytePlus ModelArk → API Key. Gambar (Seedream) & video (Seedance). Hanya bila `MEDIA_PROVIDER=byteplus`; uji tanpa token: `MEDIA_PROVIDER=fake` |
| `bff_token` | api + web (env `BFF_TOKEN`) | **Hanya bila web di luar jaringan privat (Vercel).** `python -c "import secrets; print(secrets.token_urlsafe(36))"` — nilai sama di kedua sisi |
| `db_password_<role>` | container pemilik role | `python -c "import secrets; print(secrets.token_urlsafe(24))"` |
| `redis_password_<user>` | container pemilik user | sama seperti di atas |

Kalau sebuah secret bocor: buat nilai baru, ganti file, restart container terkait, lalu cabut nilai lama di sisi penyedia.
