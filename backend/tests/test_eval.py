"""CLI uji massal brief: pipeline sama, approval eval tidak bisa diposting, laporan & cek otomatis."""
import json

from app.engine.eval import auto_checks, read_briefs, report, run_one
from app.engine.llm_client import LLMReply

KNOW = "Corevo Business Rp30 juta/tahun, setup Rp10 juta. Konsultasi gratis."
A = {"angle": "a", "audience": "b", "key_points": ["c"], "cta": "DM"}
GOOD = {"caption": "Corevo paket Business Rp30 juta/tahun. DM kami untuk konsultasi gratis!",
        "hashtags": ["#erp", "#corevo", "#hris"]}
BAD = {"caption": "Diskon 50%! Website cuma Rp999 ribu, pasti ranking 1 Google", "hashtags": ["#web"]}


class FakeLLM:
    def __init__(self, drafts, verdicts):
        self.q = {"analis": [A], "penulis": list(drafts), "qa": list(verdicts)}

    def complete(self, role, system, user, **ids):
        return LLMReply(json.dumps(self.q[role].pop(0)), 1, "0.001", 7)


def _dsn(pg_cluster):
    return f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_worker"


def test_eval_run_expires_approval_and_reports(seed, db, pg_cluster):
    r = run_one(_dsn(pg_cluster), "Promosi Corevo", keep=False, knowledge=KNOW, hmac_key=b"k",
                llm_factory=lambda: FakeLLM([GOOD], [{"pass": True, "issues": []}]))
    assert r.status == "AWAITING_APPROVAL", r.error
    assert r.caption.startswith("Corevo") and r.flags == []
    assert r.calls == 3 and r.cost_idr == 21
    assert db.execute("SELECT status FROM approvals").fetchone()[0] == "EXPIRED"          # tidak bisa diposting
    assert db.execute("SELECT status FROM content_items").fetchone()[0] == "EVAL"
    assert db.execute("SELECT notes FROM briefs").fetchone()[0] == "[EVAL]"


def test_eval_keep_leaves_pending(seed, db, pg_cluster):
    run_one(_dsn(pg_cluster), "x" * 12, keep=True, knowledge=KNOW, hmac_key=b"k",
            llm_factory=lambda: FakeLLM([GOOD], [{"pass": True, "issues": []}]))
    assert db.execute("SELECT status FROM approvals").fetchone()[0] == "PENDING"


def test_eval_records_rewrites_and_qa_issues(seed, db, pg_cluster):
    r = run_one(_dsn(pg_cluster), "brief jebakan", keep=False, knowledge=KNOW, hmac_key=b"k",
                llm_factory=lambda: FakeLLM([BAD, GOOD], [{"pass": False, "issues": ["harga karangan"]},
                                                          {"pass": True, "issues": []}]))
    assert r.status == "AWAITING_APPROVAL" and r.rewrites == 1 and r.qa_issues[0] == ["harga karangan"]


def test_eval_error_does_not_crash(pg_cluster):
    r = run_one("host=127.0.0.1 port=1 dbname=x user=x", "brief", keep=False, knowledge=KNOW,
                llm_factory=lambda: None)
    assert r.status == "ERROR" and r.error


def test_auto_checks():
    assert auto_checks(GOOD["caption"], GOOD["hashtags"], KNOW, ["pasti ranking 1"]) == []
    f = auto_checks(BAD["caption"], BAD["hashtags"], KNOW, ["pasti ranking 1"])
    assert any("harga tidak ada di knowledge" in x for x in f)
    assert any("klaim terlarang" in x for x in f) and any("hashtag" in x for x in f)
    assert any("CTA" in x for x in auto_checks("Website keren.", ["#a", "#b", "#c"], KNOW, []))


def test_read_briefs_and_report(tmp_path):
    p = tmp_path / "b.txt"
    p.write_text("# komentar\nbrief satu\n\n  brief dua  \n", encoding="utf-8")
    assert read_briefs(p) == ["brief satu", "brief dua"]
    from datetime import datetime

    from app.engine.eval import Result
    md = report([Result("brief satu", status="AWAITING_APPROVAL", caption="cap", hashtags=["#a"], cost_idr=20),
                 Result("brief dua", status="FAILED", cost_idr=10, flags=["CTA tidak terdeteksi"])],
                started=datetime(2026, 12, 15, 12, 0))
    assert "| Lolos QA (siap approval) | 1 (50%) |" in md and "Rp30" in md and "## 2. brief dua" in md
