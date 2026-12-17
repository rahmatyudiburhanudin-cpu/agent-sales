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

-- 3) Budget bulan berjalan (WIB). Contoh staging: total Rp 500 rb, deepseek Rp 300 rb, claude Rp 300 rb, lead_cap Rp 100 rb
INSERT INTO budgets (scope, lock_rank, period, limit_idr)
SELECT scope, rank, to_char(now() AT TIME ZONE 'Asia/Jakarta', 'YYYY-MM'), lim
FROM (VALUES ('total', 1, 500000), ('deepseek', 2, 300000), ('claude', 2, 300000), ('lead_cap', 3, 100000))
     AS v(scope, rank, lim)
ON CONFLICT (scope, period) DO NOTHING;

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

-- Cek hasil
SELECT scope, period, limit_idr, spent_idr, reserved_idr FROM budgets ORDER BY lock_rank, scope;
SELECT role, provider, model, priority FROM agents;
