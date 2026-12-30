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


# ------------------------------------------------------------------ /gambar: gambar dibuat AI (MEDIA_ARCHITECTURE §5)
IMG_PROMPT = ("A modern Indonesian small cafe owner using a tablet point-of-sale at a wooden counter, warm natural "
              "light, clean professional photo style, no text, no logos")
DRAFT_IMG = dict(DRAFT, image_prompt=IMG_PROMPT)


class ImageLLM(FakeLLM):
    """FakeLLM + endpoint gambar cost-gateway palsu (mencatat media_jobs seperti cost-gateway)."""

    def __init__(self, db, image_results=None, **queues):
        super().__init__(**queues)
        self.db, self.image_calls = db, []
        self.image_results = list(image_results or [])

    def image(self, prompt, *, size, content_id=None, run_id=None):
        import base64
        import hashlib
        self.image_calls.append((prompt, size, content_id))
        if self.image_results:
            item = self.image_results.pop(0)
            if isinstance(item, Exception):
                raise item
        jid = self.db.execute(
            "INSERT INTO media_jobs (kind, provider, model, content_id, run_id, status, prompt_hash, cost_idr) "
            "VALUES ('image','fake','fake-image',%s,%s,'SUCCEEDED',%s,570) RETURNING id",
            (content_id, run_id, hashlib.sha256(prompt.encode()).hexdigest())).fetchone()[0]
        from app.cost_gateway.media import fake_png
        return {"job_id": jid, "images_b64": [base64.b64encode(fake_png(prompt)).decode()], "cost_idr": 570}


@pytest.fixture()
def image_brief(seed, db):
    return db.execute("INSERT INTO briefs (brand_id, goal, audience, source, media_kind) VALUES "
                      "(%s,'promosi aplikasi kasir','UMKM kuliner','telegram','image') RETURNING id",
                      (seed["brand"],)).fetchone()[0]


def _run_img(as_role, brief_id, llm, tmp_path, pub=None):
    from app.core.media import DirMediaStore
    conn = as_role("app_worker")
    rid, cid = start_run(conn, brief_id)
    ctx = make_ctx(conn, llm, pub, knowledge="KNOWLEDGE DUMMY", hmac_key=KEY, media=DirMediaStore(tmp_path))
    return conn, ctx, rid, cid


def test_image_brief_generates_image_and_attaches_to_approval(image_brief, db, as_role, tmp_path):
    llm = ImageLLM(db, analis=[ANALYSIS], penulis=[DRAFT_IMG], qa=[OK])
    _conn, ctx, rid, cid = _run_img(as_role, image_brief, llm, tmp_path)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    assert llm.image_calls == [(IMG_PROMPT, "1080x1350", cid)]
    payload, flags = db.execute("SELECT payload_json, risk_flags FROM approvals").fetchone()
    assert len(payload["asset_keys"]) == 1 and "gambar_ai" in flags
    key = payload["asset_keys"][0]
    assert ctx.media.get_bytes(key).startswith(b"\x89PNG")
    assert db.execute("SELECT result_keys FROM media_jobs").fetchone()[0] == [key]
    # penulis diminta image_prompt; QA ikut memeriksa prompt gambar
    pen_sys = [c for c in llm.calls if c[0] == "penulis"][0]
    qa_user = [c for c in llm.calls if c[0] == "qa"][0][1]
    assert "IMAGE PROMPT:" in qa_user and IMG_PROMPT in qa_user
    assert db.execute("SELECT status FROM content_items WHERE id=%s", (cid,)).fetchone()[0] == "AWAITING_APPROVAL"
    assert pen_sys is not None


def test_image_prompt_missing_forces_rewrite(image_brief, db, as_role, tmp_path):
    llm = ImageLLM(db, analis=[ANALYSIS], penulis=[DRAFT, DRAFT_IMG], qa=[OK, OK])
    _conn, ctx, rid, _cid = _run_img(as_role, image_brief, llm, tmp_path)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    assert [c[0] for c in llm.calls].count("penulis") == 2 and len(llm.image_calls) == 1


def test_image_budget_blocked_resumes_from_image_step(image_brief, db, as_role, tmp_path):
    llm = ImageLLM(db, image_results=[BudgetBlocked("409 BUDGET_EXCEEDED")], analis=[ANALYSIS], penulis=[DRAFT_IMG],
                   qa=[OK])
    _conn, ctx, rid, cid = _run_img(as_role, image_brief, llm, tmp_path)
    assert resume_run(ctx, rid) == "BLOCKED_BUDGET"
    assert db.execute("SELECT blocked_step FROM pipeline_runs WHERE id=%s", (rid,)).fetchone()[0] == "IMAGE_GENERATING"
    text_calls = len(llm.calls)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"       # lanjut dari langkah gambar
    assert len(llm.calls) == text_calls and len(llm.image_calls) == 2


def test_same_image_prompt_is_reused_not_paid_twice(image_brief, db, as_role, tmp_path):
    from app.engine.content_pipeline import _generate_image
    llm = ImageLLM(db, analis=[ANALYSIS], penulis=[DRAFT_IMG], qa=[OK])
    _conn, ctx, rid, cid = _run_img(as_role, image_brief, llm, tmp_path)
    assert resume_run(ctx, rid) == "AWAITING_APPROVAL"
    db.execute("UPDATE approvals SET status='SUPERSEDED'")
    assert _generate_image(ctx, rid, cid, "feed", "caption baru", [], DRAFT_IMG, []) == "AWAITING_APPROVAL"
    assert len(llm.image_calls) == 1          # prompt sama → gambar lama dipakai ulang


def test_image_generator_error_fails_run(image_brief, db, as_role, tmp_path):
    llm = ImageLLM(db, image_results=[LLMError("502 PROVIDER_REJECTED: moderasi")], analis=[ANALYSIS],
                   penulis=[DRAFT_IMG], qa=[OK])
    pub = ListPublisher()
    _conn, ctx, rid, _cid = _run_img(as_role, image_brief, llm, tmp_path, pub)
    assert resume_run(ctx, rid) == "FAILED"
    assert pub.events[-1]["kind"] == "content_failed" and "moderasi" in pub.events[-1]["reason"]
