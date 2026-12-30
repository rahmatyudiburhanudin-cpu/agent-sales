-- seed_staging.sql — konfigurasi awal biaya untuk staging Railway (aman dijalankan ulang).
-- Jalankan SETELAH deploy pertama cost-gateway berhasil (tabel dibuat oleh pre-deploy bootstrap).
-- Tempat menjalankan: Railway → service Postgres → tab "Data" → "Query" (atau `railway connect Postgres`).
-- Tidak berisi secret.

-- 1) Kurs USD→IDR (ganti dengan JISDOR terbaru dari bi.go.id)
INSERT INTO fx_rates (date, usd_idr, source)
VALUES ((now() AT TIME ZONE 'Asia/Jakarta')::date, 18420, 'JISDOR')
ON CONFLICT (date) DO UPDATE SET usd_idr = EXCLUDED.usd_idr;

-- 2) Tarif per 1 juta token. SEMENTARA untuk kenari (tarif asli belum diketahui) — ganti bila sudah tahu.
INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) VALUES
  ('deepseek', 'deepseek-v4-1-flash',      'input_token',  'per_1m', 0.15,  now()),
  ('deepseek', 'deepseek-v4-1-flash',      'cache_read',   'per_1m', 0.003, now()),
  ('deepseek', 'deepseek-v4-1-flash',      'output_token', 'per_1m', 0.60,  now()),
  -- Claude (tabel harga Anthropic): Haiku 5.5 dan Sonnet 5.5
  ('claude',   'claude-haiku-5-5',         'input_token',  'per_1m', 0.10,  now()),
  ('claude',   'claude-haiku-5-5',         'output_token', 'per_1m', 0.50,  now()),
  ('claude',   'claude-haiku-5-5',         'cache_read',   'per_1m', 0.01,  now()),
  ('claude',   'claude-haiku-5-5',         'cache_write',  'per_1m', 0.125, now()),
  ('claude',   'claude-sonnet-5-5',        'input_token',  'per_1m', 2.00,  now()),
  ('claude',   'claude-sonnet-5-5',        'output_token', 'per_1m', 10.00, now()),
  ('claude',   'claude-sonnet-5-5',        'cache_read',   'per_1m', 0.10,  now()),
  ('claude',   'claude-sonnet-5-5',        'cache_write',  'per_1m', 2.50,  now())
ON CONFLICT (service, model, unit, variant, effective_from) DO NOTHING;

-- 3) Budget bulan berjalan (WIB). Staging: total Rp 1,8 jt (teks 600 rb + gambar 200 rb + video 1 jt),
--    deepseek Rp 300 rb, claude Rp 300 rb, image Rp 200 rb, video Rp 1 jt (keputusan user 2026-12-30), lead_cap Rp 100 rb
INSERT INTO budgets (scope, lock_rank, period, limit_idr)
SELECT scope, rank, to_char(now() AT TIME ZONE 'Asia/Jakarta', 'YYYY-MM'), lim
FROM (VALUES ('total', 1, 1800000), ('deepseek', 2, 300000), ('claude', 2, 300000), ('image', 2, 200000),
             ('video', 2, 1000000), ('lead_cap', 3, 100000))
     AS v(scope, rank, lim)
ON CONFLICT (scope, period) DO NOTHING;

-- 3b) Tarif gambar & video. SEMENTARA sampai spike dengan token asli (M4) → ganti via admin_cli price.
--     fake-* = provider palsu (MEDIA_PROVIDER=fake) dengan tarif sama agar biaya di dashboard realistis.
INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) VALUES
  ('seedream', 'seedream-4-0-250828',        'image',       'per_unit', 0.03, '2026-12-30T00:00:00+07'),
  ('seedream', 'fake-image',                 'image',       'per_unit', 0.03, '2026-12-30T00:00:00+07'),
  ('seedance', 'doubao-seedance-2-5-260628', 'video_token', 'per_1m',   2.50, '2026-12-30T00:00:00+07'),
  ('seedance', 'fake-video',                 'video_token', 'per_1m',   2.50, '2026-12-30T00:00:00+07')
ON CONFLICT (service, model, unit, variant, effective_from) DO NOTHING;

-- 4) Agent untuk testing.
--    'penulis' (konten, P1) memakai kenari/deepseek. 'lead_classifier' (P0) WAJIB claude (dijaga constraint DB).
INSERT INTO agents (role, provider, model, prompt_version, effort, max_tokens, timeout_s, priority) VALUES
  ('analis',          'deepseek', 'deepseek-v4-1-flash', 'content-v3', NULL, 1500, 120, 'P1'),
  ('penulis',         'deepseek', 'deepseek-v4-1-flash', 'content-v3', NULL, 2000, 120, 'P1'),
  ('qa',              'deepseek', 'deepseek-v4-1-flash', 'content-v3', NULL, 1500, 120, 'P1'),
  ('pembaca_foto',    'deepseek', 'qwen/qwen3-vl-8b-instruct', 'content-v3', NULL, 800, 90, 'P1'),
  ('lead_classifier', 'claude',   'claude-haiku-5-5',    'lead-v2', 'low', 2048, 60,  'P0'),
  ('lead_responder',  'claude',   'claude-sonnet-5-5',   'lead-v2', 'low', 4000, 90,  'P0'),
  ('lead_verifier',   'claude',   'claude-haiku-5-5',    'lead-v2', 'low', 2048, 60,  'P0')
ON CONFLICT (role) DO NOTHING;

-- 5) Provider konten staging = koma.run (sejak 2026-12-15, DEEPSEEK_BASE_URL di cost-gateway).
--    Nama model di koma: 'deepseek/deepseek-v4.1-flash' ('deepseek-v4-1-flash' = nama kenari → 404 di koma).
--    effective_from tetap supaya aman dijalankan ulang.
INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) VALUES
  ('deepseek', 'deepseek/deepseek-v4.1-flash', 'input_token',  'per_1m', 0.05, '2026-12-15T00:00:00+07'),
  ('deepseek', 'deepseek/deepseek-v4.1-flash', 'output_token', 'per_1m', 0.48, '2026-12-15T00:00:00+07'),
  -- Pembaca Foto (/briefbaca). SEMENTARA, konservatif: tarif asli koma belum diketahui → ganti via admin_cli price.
  ('deepseek', 'qwen/qwen3-vl-8b-instruct',    'input_token',  'per_1m', 0.20, '2026-12-15T00:00:00+07'),
  ('deepseek', 'qwen/qwen3-vl-8b-instruct',    'output_token', 'per_1m', 1.00, '2026-12-15T00:00:00+07')
ON CONFLICT (service, model, unit, variant, effective_from) DO NOTHING;
UPDATE agents SET model = 'deepseek/deepseek-v4.1-flash' WHERE provider = 'deepseek' AND model = 'deepseek-v4-1-flash';

-- 6) Mode TES balasan lead (env LEAD_TEST_AGENTS_UNTIL di service api, RUNBOOK §6): agent *_test, P1, lewat koma.
--    Hanya untuk app Meta mode Development (pesan dari akun tim). Tanpa baris ini worker gagal mencari agent.
INSERT INTO agents (role, provider, model, prompt_version, effort, max_tokens, timeout_s, priority) VALUES
  ('lead_classifier_test', 'deepseek', 'deepseek/deepseek-v4.1-flash', 'lead-v2', NULL, 2048, 60, 'P1'),
  ('lead_responder_test',  'deepseek', 'deepseek/deepseek-v4.1-flash', 'lead-v2', NULL, 4000, 90, 'P1'),
  ('lead_verifier_test',   'deepseek', 'deepseek/deepseek-v4.1-flash', 'lead-v2', NULL, 2048, 60, 'P1')
ON CONFLICT (role) DO NOTHING;

-- Cek hasil
SELECT scope, period, limit_idr, spent_idr, reserved_idr FROM budgets ORDER BY lock_rank, scope;
SELECT role, provider, model, priority FROM agents;
