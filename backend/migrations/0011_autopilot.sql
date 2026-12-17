-- 0011_autopilot.sql — Autopilot balasan lead (keputusan user 2026-12-17, ARCHITECTURE §4.2 "auto-approve"):
-- pertanyaan umum (salam, layanan, lokasi/jam, portofolio, harga dari knowledge) dikirim otomatis setelah jeda
-- pembatalan; lead penting (keluhan, demo/penawaran, di luar knowledge, tertangkap pengaman) tetap ke sales.
-- Keputusan otomatis TETAP lewat api_role (trigger approvals_guard tidak dilonggarkan) atas nama user sistem
-- "Autopilot" dengan decided_via = 'auto_policy'; api memeriksa ulang kebijakan secara independen dari worker.

ALTER TABLE approvals DROP CONSTRAINT IF EXISTS approvals_decided_via_check;
ALTER TABLE approvals ADD CONSTRAINT approvals_decided_via_check
    CHECK (decided_via IN ('web', 'telegram', 'auto_template', 'auto_policy'));

CREATE TABLE autopilot_settings (
    id                 integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    enabled            boolean NOT NULL DEFAULT false,
    delay_s            integer NOT NULL DEFAULT 90 CHECK (delay_s BETWEEN 30 AND 900),
    daily_cap_per_lead integer NOT NULL DEFAULT 3 CHECK (daily_cap_per_lead BETWEEN 1 AND 20),
    updated_by         bigint REFERENCES users(id),
    updated_at         timestamptz NOT NULL DEFAULT now()
);
INSERT INTO autopilot_settings (id) VALUES (1) ON CONFLICT DO NOTHING;

-- "Ambil alih": approver menekan tombol → autopilot tidak boleh menyetujui approval ini
CREATE TABLE autopilot_holds (
    approval_id bigint PRIMARY KEY REFERENCES approvals(id),
    held_by     bigint REFERENCES users(id),
    held_at     timestamptz NOT NULL DEFAULT now()
);

-- user sistem: tidak bisa login (password_hash bukan hash scrypt), tanpa Telegram
INSERT INTO users (name, email, password_hash, role)
VALUES ('Autopilot', 'autopilot@system.local', '!', 'approver') ON CONFLICT (email) DO NOTHING;

GRANT SELECT, UPDATE ON autopilot_settings TO api_role;
GRANT SELECT, INSERT ON autopilot_holds TO api_role;
GRANT SELECT ON autopilot_settings, autopilot_holds TO worker_role;
