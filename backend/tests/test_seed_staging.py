"""deploy/railway/seed_staging.sql harus jalan di skema terbaru dan aman dijalankan ulang."""
from pathlib import Path

SEED = Path(__file__).resolve().parents[2] / "deploy/railway/seed_staging.sql"


def test_seed_runs_twice_and_configures_costs(db):
    sql = SEED.read_text(encoding="utf-8")
    db.execute(sql)
    db.execute(sql)  # idempotent
    scopes = {r[0] for r in db.execute("SELECT scope FROM budgets").fetchall()}
    assert scopes == {"total", "deepseek", "claude", "image", "video", "lead_cap"}
    agents = dict(db.execute("SELECT role, provider FROM agents").fetchall())
    assert agents == {"analis": "deepseek", "penulis": "deepseek", "qa": "deepseek", "pembaca_foto": "deepseek",
                      "lead_classifier": "claude", "lead_responder": "claude", "lead_verifier": "claude",
                      "lead_classifier_test": "deepseek", "lead_responder_test": "deepseek",
                      "lead_verifier_test": "deepseek"}
    # konten & mode TES memakai nama model koma, dan tarifnya ada (cost-gateway menolak model tanpa tarif)
    models = {r[0] for r in db.execute("SELECT DISTINCT model FROM agents WHERE provider='deepseek' "
                                       "AND role <> 'pembaca_foto'").fetchall()}
    assert models == {"deepseek/deepseek-v4.1-flash"}
    units = {r[0] for r in db.execute("SELECT unit FROM price_rates WHERE model='deepseek/deepseek-v4.1-flash'")}
    assert units == {"input_token", "output_token"}
    # P0 lead tetap Claude
    assert db.execute("SELECT provider FROM agents WHERE role='lead_classifier'").fetchone()[0] == "claude"
    assert db.execute("SELECT count(*) FROM fx_rates").fetchone()[0] == 1
