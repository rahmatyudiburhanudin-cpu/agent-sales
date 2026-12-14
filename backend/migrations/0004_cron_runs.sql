-- 0004_cron_runs.sql — dedupe job terjadwal (ringkasan mingguan, alert harian) lintas restart/redeploy.
-- INSERT ... ON CONFLICT DO NOTHING RETURNING → hanya satu proses yang "menang" untuk (job, run_key).
CREATE TABLE cron_runs (
    job      text NOT NULL,
    run_key  text NOT NULL,          -- mis. '2026-W51' atau '2026-12-14'
    ran_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job, run_key)
);

GRANT SELECT, INSERT ON cron_runs TO costgw_role, iggw_role, worker_role;
