# Arsitektur Generate Gambar & Video — ARA Sales Agent

> Status: **disetujui** (2026-12-30). Melengkapi `ARCHITECTURE.md` §4.3 (video) dan §6 (Cost Gateway).
> Permintaan: pipeline konten sampai generate **video** dan **gambar**; perintah Telegram `/gambar` dan `/video`;
> dashboard menampilkan pemakaian/biaya **gambar dan video terpisah** dari LLM. Token provider belum ada →
> dikembangkan & dites dengan **provider palsu** (bagian 9); provider asli tinggal diaktifkan lewat env.

## 1. Prinsip (tidak berubah dari ARCHITECTURE.md)
1. **Semua panggilan berbayar lewat cost-gateway** (reserve → panggil → settle, ledger append-only). Worker,
   bot, dan api tidak pernah memegang key gambar/video.
2. **Tidak ada posting tanpa approval manusia.** Gambar/video baru jadi aset draf; posting tetap lewat approval
   `APPROVED` → ig-gateway (write-ahead, cek hash).
3. **Mahal = konfirmasi dulu.** Video (Seedance) jauh lebih mahal dari teks → **naskah wajib disetujui** sebelum
   video dibuat (§4.3, `SCRIPT_APPROVAL`). Gambar murah → langsung dibuat setelah QA teks.
4. **Budget terpisah**: scope baru `image` dan `video` (pengganti nama tampilan `seedance`), masing-masing punya
   limit bulanan sendiri di bawah `total`. Habis → `BLOCKED_BUDGET`, dilanjutkan dari langkah yang sama.
5. **Aset immutable**: hasil disalin ke storage (key = sha256 isi) segera setelah jadi (URL provider kedaluwarsa).

## 2. Provider
| Jenis | Provider (rekomendasi) | Alasan | Unit biaya |
|---|---|---|---|
| Video | **Seedance 2.5** (BytePlus ModelArk), sesuai §4.3 | Sudah diputuskan; audio bahasa Indonesia bawaan, 4–30 dtk, 9:16 | `video_token` (≈21.600 token/dtk @720p) |
| Gambar | **Seedream** (BytePlus ModelArk) | Satu akun & satu key dengan Seedance, satu tagihan, satu adapter HTTP | `image` (per gambar) |

Adapter dibuat **berbasis antarmuka** (`ImageProvider`, `VideoProvider`), jadi provider lain (mis. OpenAI
gpt-image, Google Imagen) bisa ditambah tanpa mengubah pipeline. Endpoint/harga final diverifikasi saat token ada
(spike), dicatat lewat `admin_cli price`.

## 3. Komponen & aliran

```
Telegram /gambar | /video  ──►  api (/internal/telegram/brief, media_kind)  ──►  briefs
                                                                                   │
worker (pipeline konten) ── Analis → Penulis → QA teks ─┬─ gambar ─► IMAGE_GENERATING ─► AWAITING_APPROVAL
                                                         │                (cost-gateway /v1/media/image)
                                                         └─ video ──► SCRIPT_APPROVAL (Telegram/web)
                                                                        └► VIDEO_GENERATING (submit + poll)
                                                                             └► COMPOSING (FFmpeg) ─► AWAITING_APPROVAL
approval APPROVED ─► worker ─► ig-gateway ─► Instagram (feed IMAGE / REELS)
```

| Komponen | Tambahan |
|---|---|
| **cost-gateway** | **Media adapter**: `POST /v1/media/image` (sinkron: reserve → generate → simpan → settle), `POST /v1/media/video/submit` (reserve + submit, simpan `provider_job_id`), `POST /v1/media/video/poll` (cek status; `succeeded` → salin ke storage → settle dari `completion_tokens`). Satu-satunya pemegang key `BYTEPLUS_API_KEY`. |
| **worker** | State baru di pipeline konten: `IMAGE_GENERATING`, `SCRIPT_APPROVAL`, `VIDEO_GENERATING`, `COMPOSING`. Polling video tiap tick (tanpa POST ulang — Seedance tidak punya idempotency). |
| **video-worker** (proses di image yang sama, butuh FFmpeg) | Compose Reels: normalisasi 1080×1920, logo ARA, end-card CTA, encode H.264/AAC 30 fps, validasi `ffprobe`. **AUDIO_CHECK (Whisper) = fase berikut** (CPU berat; bagian 10). |
| **ig-gateway** | Publish **REELS** (`media_type=REELS`, `video_url` presigned, polling status container lebih lama). Feed gambar memakai jalur publish yang sudah ada. |
| **api + bot** | `/gambar <brief>` dan `/video <brief>`; approval naskah video; pratinjau gambar (foto) & video di Telegram; `/cost` menampilkan LLM, gambar, video terpisah. |
| **web** | Halaman **Usage**: biaya & jumlah per jenis (teks/LLM · gambar · video), budget per scope; Content menampilkan jenis & aset; approval naskah video. |

## 4. Model data (migrasi baru)
- `budgets.scope` + `'image'`, `'video'` (lock_rank 2). `seedance` tetap valid untuk data lama.
- `price_rates.service` + `'image'` (dan `'seedance'` sudah ada untuk video). `unit` `image` / `video_token` sudah ada.
- `briefs.media_kind` `text` (`none` | `image` | `video`, default `none` = perilaku sekarang: foto dari user).
- **`media_jobs`** (ditulis `costgw_role`, dibaca worker/api):
  `id, kind(image|video), provider, model, content_id, run_id, reservation_id, provider_job_id, status
  (SUBMITTED|RUNNING|SUCCEEDED|FAILED|UNKNOWN), prompt_hash, params_json, result_keys[], cost_idr, error,
  created_at, finished_at`. Satu baris per panggilan provider (audit & rekonsiliasi).
- `content_items.format` sudah punya `reel`; `video_asset_id` & `script`/`script_hash` sudah ada (dipakai).
- `approvals.subject_type='script'` sudah ada → approval naskah video.

## 5. Alur gambar (`/gambar <brief>`)
1. Brief `media_kind=image` → Analis → Penulis (caption **+ `image_prompt`**) → QA teks (caption & prompt:
   tanpa wajah orang asli, tanpa teks/angka karangan di gambar, tanpa logo pihak lain).
2. `IMAGE_GENERATING`: worker → cost-gateway `/v1/media/image` (1:1 atau 4:5, 1 gambar; maks 1 ulang bila gagal).
   Hasil → storage (`media/<sha256>.png`) → `content_items.asset_keys`.
3. `AWAITING_APPROVAL`: approval berisi caption + `asset_keys` (hash) → Telegram mengirim **pratinjau gambar**;
   web menampilkan gambar. Revisi → tulis ulang caption/prompt → gambar baru (biaya baru, tercatat).
4. Disetujui → publish feed (jalur sekarang).

## 6. Alur video (`/video <brief>`)
1. Brief `media_kind=video` → Analis → Penulis (**naskah ≤ 30 dtk** + caption) → QA naskah.
2. `SCRIPT_APPROVAL`: approval `subject_type='script'` (+ estimasi biaya video di pesan). **Belum ada biaya video.**
3. Disetujui → `VideoSpec` (prompt Seedance: karakter presenter AI, 9:16, 720p, `generate_audio`) →
   `VIDEO_GENERATING`: cost-gateway submit → simpan `provider_job_id` → worker poll tiap tick → `succeeded`:
   salin ke storage, settle biaya aktual. `failed`/`expired` → 1x ulang (approval naskah tetap berlaku),
   lalu FAILED + notifikasi. Crash setelah POST sebelum ID tersimpan → `UNKNOWN` (cek manual, tidak POST ulang).
4. `COMPOSING` (FFmpeg) → video final → `AWAITING_APPROVAL` dengan **pratinjau video** di Telegram & web.
5. Disetujui → ig-gateway publish **Reels**.

## 7. Telegram
| Perintah | Fungsi |
|---|---|
| `/gambar <brief>` (alias `/image`) | Konten feed dengan gambar dibuat AI |
| `/video <brief>` | Konten Reels: naskah → approval naskah → video → approval akhir |
| tombol approval naskah | ✅ Buat video (tampil estimasi biaya) / ✏️ Revisi / ❌ Tolak |
| `/cost` | Biaya bulan ini dipisah: **Teks (LLM) · Gambar · Video**, sisa budget per scope |

Pratinjau: gambar dikirim sebagai foto; video sebagai `sendVideo` (≤ 50 MB batas Bot API; Reels 30 dtk ≈ 10–20 MB).

## 8. Dashboard web
- **Usage** (baru): kartu per jenis — Teks (LLM), Gambar, Video: biaya bulan ini, jumlah panggilan,
  token/unit (LLM: token input/output; gambar: jumlah gambar; video: detik & `video_token`), budget & sisa.
  Tabel riwayat `media_jobs` (status, biaya, durasi). Endpoint `GET /v1/usage` (semua role baca).
- **Content**: label jenis (feed / gambar AI / reel), pratinjau gambar & video (presigned GET pendek).
- **Approvals**: jenis "Naskah video" dengan tombol Buat video / Revisi / Tolak.

## 9. Pengujian tanpa token
- **Provider palsu** (`MEDIA_PROVIDER=fake` di cost-gateway): gambar PNG deterministik (dibuat Python murni),
  video MP4 kecil (FFmpeg bila ada; bila tidak, byte placeholder yang ditandai `fake`), status async disimulasikan
  (`queued` → `running` → `succeeded`), biaya dihitung dengan tarif uji → seluruh pipeline, ledger, budget,
  Telegram & dashboard bisa dites end-to-end di staging tanpa key.
- **Tes kontrak HTTP**: klien Seedream/Seedance asli dites dengan `httpx.MockTransport` memakai bentuk respons
  dari dokumentasi (create/status/succeeded/failed/expired, `usage.completion_tokens`).
- **Tes live** hanya dengan `ARA_LIVE_MEDIA=1` + key (sekali saat token ada).
- Aset palsu **tidak pernah dipublish**: ig-gateway menolak aset bertanda `fake` (`FAKE_ASSET`).

## 10. Tahapan
| Tahap | Isi | Butuh token? |
|---|---|---|
| **M1** | Migrasi (scope `image`/`video`, `media_jobs`, `briefs.media_kind`), Media adapter + provider palsu + klien asli (MockTransport), `/v1/usage` + `/cost` terpisah + halaman Usage | Tidak |
| **M2** | Pipeline gambar + `/gambar` + pratinjau Telegram/web | Tidak (palsu) |
| **M3** | Pipeline video: `/video`, approval naskah, submit/poll, compose FFmpeg, pratinjau, publish Reels | Tidak (palsu); FFmpeg di image Docker |
| **M4** | Spike live Seedream & Seedance (endpoint, harga, `bill_on_failure`), lalu aktifkan | **Ya** |
| **M5** | AUDIO_CHECK (faster-whisper) + subtitle dari transkrip | Tidak (CPU; cek kapasitas server) |

## 11. Keputusan (disetujui user 2026-12-30)
1. Provider gambar: **Seedream (BytePlus ModelArk)** — satu akun & key dengan Seedance.
2. Limit budget awal: **`image` Rp200.000/bulan, `video` Rp1.000.000/bulan** (ubah lewat `/setlimit`).
3. Video: **approval naskah wajib** sebelum video dibuat; AUDIO_CHECK/subtitle (Whisper) di M5.
4. Perintah Telegram: `/gambar` (+ alias `/image`) dan `/video`.
