"""kb sync (§6.6): versi naik saat knowledge berubah, material → STALE → worker QA ulang → approval baru."""
import json
from pathlib import Path

import pytest

from app.core.notify import ListPublisher
from app.engine import worker
from app.engine.content_pipeline import make_ctx
from app.engine.knowledge import KnowledgeError, PRICING_FILE, sync
from app.engine.llm_client import LLMReply

A = {"angle": "a", "audience": "b", "key_points": ["c"], "cta": "DM"}
D = {"caption": "Corevo Rp30 juta/tahun. DM kami!", "hashtags": ["#a", "#b", "#c"]}
OK = {"pass": True, "issues": []}


class FakeLLM:
    def __init__(self, **q):
        self.q = {k: list(v) for k, v in q.items()}
        self.calls = []

    def complete(self, role, system, user, **ids):
        self.calls.append((role, user))
        return LLMReply(json.dumps(self.q[role].pop(0)), 1, "0")


def _kdir(tmp_path: Path, price: str = "Rp30 juta") -> Path:
    (tmp_path / "01-profil.md").write_text("Profil ARA", encoding="utf-8")
    (tmp_path / PRICING_FILE).write_text(f"Corevo Business {price}/tahun", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def wconn(seed, db, as_role):
    db.execute("DELETE FROM knowledge_versions WHERE version = 1")   # seed membuat v1 tanpa hash
    return as_role("app_worker")


def test_versions_and_minor_rules(wconn, tmp_path):
    d = _kdir(tmp_path)
    assert sync(wconn, directory=d) == {"changed": True, "version": 1, "change_class": "material",
                                         "stale": {"approvals": 0, "content": 0}}
    assert sync(wconn, directory=d)["changed"] is False                              # tidak ada perubahan
    (d / "01-profil.md").write_text("Profil ARA (typo diperbaiki)", encoding="utf-8")
    assert sync(wconn, directory=d, minor=True)["change_class"] == "minor"
    (d / PRICING_FILE).write_text("Corevo Business Rp35 juta/tahun", encoding="utf-8")
    with pytest.raises(KnowledgeError):
        sync(wconn, directory=d, minor=True)                                          # harga selalu material
    assert sync(wconn, directory=d)["change_class"] == "material"


def test_material_change_restales_and_requeues(wconn, db, tmp_path):
    d = _kdir(tmp_path)
    sync(wconn, directory=d)
    pub = ListPublisher()
    llm = FakeLLM(analis=[A], penulis=[D], qa=[OK, OK])
    ctx = make_ctx(wconn, llm, pub, knowledge="K v1", hmac_key=b"k")
    db.execute("INSERT INTO briefs (brand_id, goal, source) SELECT id, 'promosi corevo', 'web' FROM brands")
    worker.tick(ctx)
    first = pub.events[-1]["approval_id"]

    (d / PRICING_FILE).write_text("Corevo Business Rp35 juta/tahun", encoding="utf-8")     # harga naik
    r = sync(wconn, directory=d)
    assert r["version"] == 2 and r["stale"] == {"approvals": 1, "content": 1}
    assert db.execute("SELECT status FROM approvals WHERE id=%s", (first,)).fetchone()[0] == "STALE"

    done = worker.tick(ctx)
    assert done["stale"] == ["AWAITING_APPROVAL"]
    assert llm.calls[-1][0] == "qa" and "Corevo Rp30 juta" in llm.calls[-1][1]       # QA ulang caption lama
    new = pub.events[-1]["approval_id"]
    assert new != first
    kv = db.execute("SELECT a.knowledge_version, c.knowledge_version FROM approvals a JOIN content_items c "
                    "ON c.id = a.subject_id WHERE a.id=%s", (new,)).fetchone()
    assert kv == (2, 2)


def test_minor_change_does_not_stale(wconn, db, tmp_path):
    d = _kdir(tmp_path)
    sync(wconn, directory=d)
    pub = ListPublisher()
    ctx = make_ctx(wconn, FakeLLM(analis=[A], penulis=[D], qa=[OK]), pub, knowledge="K", hmac_key=b"k")
    db.execute("INSERT INTO briefs (brand_id, goal, source) SELECT id, 'brief minor', 'web' FROM brands")
    worker.tick(ctx)
    (d / "01-profil.md").write_text("Profil ARA.", encoding="utf-8")
    assert sync(wconn, directory=d, minor=True)["stale"] == {"approvals": 0, "content": 0}
    assert db.execute("SELECT status FROM content_items").fetchone()[0] == "AWAITING_APPROVAL"


def test_knowledge_sync_job_reports_failure(pg_cluster):
    from app.engine.worker import knowledge_sync_job
    assert knowledge_sync_job("host=127.0.0.1 port=1 dbname=x user=x", None) is False
