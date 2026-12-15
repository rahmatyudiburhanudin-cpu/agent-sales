-- 0005_worker_briefs.sql — worker/scheduler boleh membuat brief (§4.1: brief "dari jadwal", dan uji massal
-- `python -m app.engine.eval`). Hanya INSERT; mengubah/menghapus brief tetap milik api.
GRANT INSERT ON briefs TO worker_role;
