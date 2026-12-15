"""Pipeline konten (§4.1) dengan LLM palsu, sebagai worker_role (GRANT + trigger aktif)."""
import json

import pytest
from ara_common import verify_payload_hash

from app.core.notify import ListPublisher
from app.engine.content_pipeline import make_ctx, resume_run, start_run
from app.engine.knowledge import build_pack
from app.engine.llm_client import BudgetBlocked, LLMError, LLMReply, parse_json

KEY = b"hmac-test"


class FakeLLM:
    """Antrean jawaban per agent; item Exception akan di-raise."""

    def __init__(self, **queues):
        self.q = {k: list(v) for k, v in queues.items()}
        self.calls = []

    def complete(self, agent_role, system, user, **ids):
        self.calls.append((agent_role, user, ids))
        item = self.q[agent_role].pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMReply(item if isinstance(item, str) else json.dumps(item), 1, "0.0001")


ANALYSIS = {"angle": "website cepat untuk UMKM", "audience": "pemilik UMKM", "key_points": ["konsultasi gratis"],
            "cta": "DM kami"}
DRAFT = {"caption": "Usahamu belum punya website? Yuk konsultasi gratis, DM kami sekarang!", "hashtags": ["#umkm", "#website"]}
OK = {"pass": True, "issues": []}
BAD = {"pass": False, "issues": ["CTA kurang jelas"]}


@pytest.fixture()
def brief(seed, db):
    db.execute("UPDATE brands SET voice_profile='ramah', banned_claims='{\"pasti ranking 1\"}' WHERE id=%s",
               (seed["brand"],))
    return db.execute("INSERT INTO briefs (brand_id, goal, audience, source, image_keys) VALUES "
                      "(%s,'promosi jasa website','UMKM','telegram','{\"sha256/abc.jpg\"}') RETURNING id",
                      (seed["brand"],)).fetchone()[0]


def _run(as_role, brief, llm, pub=None):
    conn = as_role("app_worker")
    rid, cid = start_run(conn, brief)
    ctx = make_ctx(conn, llm, pub, knowledge="KNOWLEDGE DUMMY", hmac_key=KEY)
    return conn, ctx, rid, cid


def test_happy_path_creates_pending_approval_with_valid_hash(brief, db, as_role):
    pub = ListPublisher()
    llm = FakeLLM(analis=[ANALYSIS], penulis=[DRAFT], qa=[OK])
    conn, ctx, rid, cid = _run(as_role, brief, llm, pub)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    payload, h, status, subj = db.execute(
        "SELECT payload_json, payload_hash, status, subject_id FROM approvals").fetchone()
    assert status == "PENDING" and subj == cid
    assert payload["action"] == "publish_post" and payload["ig_account_id"] == "17841400000000001"
    assert payload["text"].endswith("#umkm #website") and payload["asset_keys"] == ["sha256/abc.jpg"]
    assert verify_payload_hash(payload, h, KEY)
    assert db.execute("SELECT status, caption FROM content_items WHERE id=%s", (cid,)).fetchone() == \
        ("AWAITING_APPROVAL", DRAFT["caption"])
    assert [r[0] for r in db.execute("SELECT agent_role FROM run_steps ORDER BY id")] == ["analis", "penulis", "qa"]
    assert pub.events == [{"kind": "approval_request", "audience": "approver", "approval_id": 1,
                           "subject_type": "content", "content_id": cid}]
    # knowledge & brief masuk prompt; id run/step/content diteruskan ke cost-gateway
    role, user, ids = llm.calls[1]
    assert "promosi jasa website" in user and "angle" in user and set(ids) == {"run_id", "step_id", "content_id"}


def test_qa_feedback_goes_to_rewrite_then_passes(brief, db, as_role):
    llm = FakeLLM(analis=[ANALYSIS], penulis=[DRAFT, DRAFT], qa=[BAD, OK])
    conn, ctx, rid, cid = _run(as_role, brief, llm)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    assert "CTA kurang jelas" in llm.calls[3][1]                       # tulis ulang membawa catatan QA


def test_fails_after_two_rewrites_and_notifies(brief, db, as_role):
    pub = ListPublisher()
    llm = FakeLLM(analis=[ANALYSIS], penulis=[DRAFT] * 3, qa=[BAD] * 3)
    conn, ctx, rid, cid = _run(as_role, brief, llm, pub)
    assert resume_run(ctx, rid) == "FAILED"
    assert sum(1 for c in llm.calls if c[0] == "penulis") == 3          # 1 + 2 perbaikan
    assert db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0
    assert pub.events[0]["kind"] == "content_failed"


def test_banned_claim_caught_locally_even_if_qa_passes(brief, db, as_role):
    bad = dict(DRAFT, caption="Website kami bikin bisnismu PASTI RANKING 1 Google!")
    llm = FakeLLM(analis=[ANALYSIS], penulis=[bad, DRAFT], qa=[OK, OK])
    conn, ctx, rid, cid = _run(as_role, brief, llm)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    assert "klaim terlarang" in llm.calls[3][1]


def test_budget_blocked_then_resume_from_same_step(brief, db, as_role):
    pub = ListPublisher()
    llm = FakeLLM(analis=[ANALYSIS], penulis=[BudgetBlocked("409 BUDGET_EXCEEDED"), DRAFT], qa=[OK])
    conn, ctx, rid, cid = _run(as_role, brief, llm, pub)
    assert resume_run(ctx, rid) == "BLOCKED_BUDGET"
    assert db.execute("SELECT status, blocked_step FROM pipeline_runs WHERE id=%s", (rid,)).fetchone() == \
        ("BLOCKED_BUDGET", "WRITING")
    assert pub.events[0] == {"kind": "content_blocked", "audience": "admin", "run_id": rid, "content_id": cid,
                             "step": "WRITING"}
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    assert [c[0] for c in llm.calls] == ["analis", "penulis", "penulis", "qa"]   # analis tidak diulang


def test_llm_error_fails_run(brief, db, as_role):
    llm = FakeLLM(analis=[LLMError("422 MODEL_REFUSED")])
    conn, ctx, rid, cid = _run(as_role, brief, llm)
    assert resume_run(ctx, rid) == "FAILED"
    assert db.execute("SELECT status, error FROM run_steps").fetchone()[0] == "failed"


def test_finished_run_is_not_rerun(brief, db, as_role):
    llm = FakeLLM(analis=[ANALYSIS], penulis=[DRAFT], qa=[OK])
    conn, ctx, rid, cid = _run(as_role, brief, llm)
    resume_run(ctx, rid)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL" and len(llm.calls) == 3


def test_parse_json_variants():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Berikut hasilnya: {"a": {"b": 2}} semoga membantu') == {"a": {"b": 2}}
    with pytest.raises(LLMError):
        parse_json("tidak ada json")


def test_knowledge_pack_skips_readme(tmp_path):
    (tmp_path / "README.md").write_text("abaikan", encoding="utf-8")
    (tmp_path / "02-b.md").write_text("B", encoding="utf-8")
    (tmp_path / "01-a.md").write_text("A", encoding="utf-8")
    assert build_pack(tmp_path) == "A\n\nB"
    pack = build_pack()                                                  # knowledge/ asli
    assert "PT Aratech Nusantara Indonesia" in pack and "Corevo" in pack and "README" not in pack


def test_truncated_output_retried_once_with_double_tokens(brief, db, as_role):
    llm = FakeLLM(analis=[ANALYSIS], penulis=[LLMError("422 OUTPUT_TRUNCATED"), DRAFT], qa=[OK])
    conn, ctx, rid, cid = _run(as_role, brief, llm)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    assert llm.calls[2][2]["max_tokens_multiplier"] == 2 and "max_tokens_multiplier" not in llm.calls[1][2]


def test_truncated_twice_fails(brief, db, as_role):
    llm = FakeLLM(analis=[ANALYSIS], penulis=[LLMError("422 OUTPUT_TRUNCATED"), LLMError("422 OUTPUT_TRUNCATED")])
    conn, ctx, rid, cid = _run(as_role, brief, llm)
    assert resume_run(ctx, rid) == "FAILED"


def test_long_caption_enforced_by_code_not_llm(brief, db, as_role):
    long = dict(DRAFT, caption="Website untuk UMKM. " * 70)                      # ±1.400 karakter
    llm = FakeLLM(analis=[ANALYSIS], penulis=[long, DRAFT], qa=[OK, OK])         # QA LLM meloloskan yang panjang
    conn, ctx, rid, cid = _run(as_role, brief, llm)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    assert "maksimal 1200" in llm.calls[3][1]                                    # ditulis ulang karena cek kode


def test_provider_unavailable_retried_once(brief, db, as_role, monkeypatch):
    import app.engine.content_pipeline as cp
    from app.engine.llm_client import LLMUnavailable
    monkeypatch.setattr(cp, "RETRY_UNAVAILABLE_S", 0)
    llm = FakeLLM(analis=[LLMUnavailable("503 PROVIDER_UNAVAILABLE"), ANALYSIS], penulis=[DRAFT], qa=[OK])
    conn, ctx, rid, cid = _run(as_role, brief, llm)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL" and [c[0] for c in llm.calls][:2] == ["analis", "analis"]
