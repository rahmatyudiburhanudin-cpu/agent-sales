-- 0015_media.sql — fondasi generate GAMBAR & VIDEO (docs/MEDIA_ARCHITECTURE.md, disetujui user 2026-12-30).
-- Service ledger: 'seedream' (gambar, BytePlus) → budget scope 'image'; 'seedance' (video) → budget scope 'video'.
-- Provider palsu (tes tanpa token) memakai service yang sama dengan model 'fake-image' / 'fake-video'.

-- budget: scope baru image & video (lock_rank 2, setara claude/deepseek)
ALTER TABLE budgets DROP CONSTRAINT IF EXISTS budgets_scope_check;
ALTER TABLE budgets ADD CONSTRAINT budgets_scope_check
    CHECK (scope IN ('total', 'claude', 'deepseek', 'seedance', 'image', 'video', 'lead_cap'));
ALTER TABLE budgets DROP CONSTRAINT IF EXISTS lock_rank_matches_scope;
ALTER TABLE budgets ADD CONSTRAINT lock_rank_matches_scope CHECK (
    (scope = 'total' AND lock_rank = 1) OR
    (scope IN ('claude', 'deepseek', 'seedance', 'image', 'video') AND lock_rank = 2) OR
    (scope = 'lead_cap' AND lock_rank = 3));

-- tarif: service gambar
ALTER TABLE price_rates DROP CONSTRAINT IF EXISTS price_rates_service_check;
ALTER TABLE price_rates ADD CONSTRAINT price_rates_service_check
    CHECK (service IN ('claude', 'deepseek', 'seedance', 'seedream'));

-- brief: jenis media yang diminta (/gambar, /video). 'none' = perilaku lama (foto dari user / tanpa gambar)
ALTER TABLE briefs ADD COLUMN IF NOT EXISTS media_kind text NOT NULL DEFAULT 'none'
    CHECK (media_kind IN ('none', 'image', 'video'));

-- satu baris per panggilan provider gambar/video (audit, polling video, rekonsiliasi). Ditulis cost-gateway.
CREATE TABLE media_jobs (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind            text NOT NULL CHECK (kind IN ('image', 'video')),
    provider        text NOT NULL,                 -- 'seedream' | 'seedance' | 'fake'
    model           text NOT NULL,
    content_id      bigint REFERENCES content_items(id),
    run_id          bigint REFERENCES pipeline_runs(id),
    reservation_id  bigint REFERENCES budget_reservations(id),
    provider_job_id text,                          -- id task video (Seedance) — disimpan SEGERA setelah submit
    status          text NOT NULL CHECK (status IN ('SUBMITTED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'UNKNOWN')),
    prompt_hash     text NOT NULL,
    params_json     jsonb NOT NULL DEFAULT '{}',
    result_keys     text[] NOT NULL DEFAULT '{}',  -- object key storage (diisi worker setelah menyalin hasil)
    cost_idr        bigint,
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz
);
CREATE INDEX media_jobs_content ON media_jobs (content_id);
CREATE INDEX media_jobs_open ON media_jobs (status) WHERE status IN ('SUBMITTED', 'RUNNING');

GRANT SELECT, INSERT, UPDATE ON media_jobs TO costgw_role;
GRANT SELECT ON media_jobs TO worker_role, api_role, iggw_role;
GRANT UPDATE (result_keys) ON media_jobs TO worker_role;
