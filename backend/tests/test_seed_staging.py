"""deploy/railway/seed_staging.sql harus jalan di skema terbaru dan aman dijalankan ulang."""
from pathlib import Path

SEED = Path(__file__).resolve().parents[2] / "deploy/railway/seed_staging.sql"


def test_seed_runs_twice_and_configures_costs(db):
    sql = SEED.read_text(encoding="utf-8")
    db.execute(sql)
    db.execute(sql)  # idempotent
    scopes = {r[0] for r in db.execute("SELECT scope FROM budgets").fetchall()}
    assert scopes == {"total", "deepseek", "claude", "lead_cap"}
    agents = dict(db.execute("SELECT role, provider FROM agents").fetchall())
    assert agents == {"analis": "deepseek", "penulis": "deepseek", "qa": "deepseek", "pembaca_foto": "deepseek",
                      "lead_classifier": "claude", "lead_responder": "claude", "lead_verifier": "claude"}
    assert db.execute("SELECT count(*) FROM fx_rates").fetchone()[0] == 1
