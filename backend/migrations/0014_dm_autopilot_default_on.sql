-- 0014_dm_autopilot_default_on.sql — keputusan user 2026-12-28:
--   Komentar → dibalas otomatis DI KOLOM KOMENTAR (comments_auto, 0013).
--   DM → dua jalur: lead potensial/penting = approval manual di Telegram; pertanyaan umum = otomatis (autopilot).
-- Autopilot DM dinyalakan SEKALI, hanya bila belum pernah diubah manual oleh admin (updated_by IS NULL), supaya
-- pilihan admin (mis. /autopilot off saat darurat) tidak ditimpa migrasi.
UPDATE autopilot_settings SET enabled = true, updated_at = now() WHERE id = 1 AND updated_by IS NULL;
