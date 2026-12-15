-- 0006_indexes.sql — indeks untuk query worker/pipeline/retensi (diukur: ops/perf/explain_queries.py,
-- docs/perf/2026-12-15-query.md). Tanpa ini, cek approval worker (tiap 5 dtk) & retensi memindai seluruh tabel.

-- approval terbaru per konten (JOIN LATERAL ... ORDER BY id DESC LIMIT 1) & lookup approval per subjek
CREATE INDEX IF NOT EXISTS approvals_subject ON approvals (subject_type, subject_id, id DESC);
-- run konten per content_item, dan run per status (BLOCKED_BUDGET, dsb.)
CREATE INDEX IF NOT EXISTS pipeline_runs_ref ON pipeline_runs (kind, ref_id);
CREATE INDEX IF NOT EXISTS pipeline_runs_status ON pipeline_runs (kind, status);
-- konten per status (AWAITING_APPROVAL) dan per brief (brief baru tanpa konten)
CREATE INDEX IF NOT EXISTS content_items_status ON content_items (status);
CREATE INDEX IF NOT EXISTS content_items_brief ON content_items (brief_id);
CREATE INDEX IF NOT EXISTS briefs_created ON briefs (created_at);
-- langkah per run (output terakhir per agent)
CREATE INDEX IF NOT EXISTS run_steps_run ON run_steps (run_id, agent_role, id DESC);
-- pesan per lead: retensi (pesan terakhir) & lead forget
CREATE INDEX IF NOT EXISTS messages_lead ON messages (lead_id, created_at DESC);
CREATE INDEX IF NOT EXISTS lead_identities_lead ON lead_identities (lead_id);
