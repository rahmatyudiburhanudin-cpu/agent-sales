"""Pipeline video Reels (MEDIA_ARCHITECTURE §6): naskah → approval naskah → video (palsu) → compose → approval akhir."""
import base64
import hashlib
import json

import pytest

from app.core.media import DirMediaStore
from app.core.notify import ListPublisher
from app.cost_gateway.media import FAKE_MP4_MARK, fake_png
from app.engine import video_compose, worker
from app.engine.content_pipeline import make_ctx, resume_run, start_run
from app.engine.llm_client import BudgetBlocked, MediaUnknown
from test_content_pipeline import ANALYSIS, KEY, OK, FakeLLM

SCRIPT = "Mau aplikasi kasir sendiri untuk usaha kuliner? Tim ARA siap bantu dari konsultasi sampai jadi. DM kami sekarang!"
VPROMPT = ("A friendly Indonesian AI presenter in a modern office, business casual, medium shot, vertical 9:16, "
           f'soft camera push-in, speaks in Indonesian: "{SCRIPT}"')
DRAFT_VID = {"caption": "Usaha kuliner butuh kasir modern? DM kami!", "hashtags": ["#umkm"], "script": SCRIPT,
             "seconds": 15, "video_prompt": VPROMPT}


class VideoLLM(FakeLLM):
    """FakeLLM + endpoint video cost-gateway palsu (mencatat media_jobs seperti cost-gateway)."""

    def __init__(self, db, polls=None, submits=None, **queues):
        super().__init__(**queues)
        self.db, self.submits, self.polls = db, list(submits or []), list(polls or [])
        self.submit_calls, self.poll_calls = [], []

    def video_submit(self, prompt, *, seconds, content_id=None, run_id=None, reference_images=None):
        self.submit_calls.append((prompt, seconds, content_id))
        if self.submits:
            item = self.submits.pop(0)
            if isinstance(item, Exception):
                raise item
        jid = self.db.execute(
            "INSERT INTO media_jobs (kind, provider, model, content_id, run_id, status, prompt_hash, params_json) "
            "VALUES ('video','fake','fake-video',%s,%s,'RUNNING',%s,%s) RETURNING id",
            (content_id, run_id, hashlib.sha256(prompt.encode()).hexdigest(),
             json.dumps({"seconds": seconds}))).fetchone()[0]
        return {"job_id": jid, "status": "RUNNING"}

    def video_poll(self, job_id):
        self.poll_calls.append(job_id)
        status = self.polls.pop(0) if self.polls else "SUCCEEDED"
        if status == "SUCCEEDED":
            body = b"\x00\x00\x00\x18ftypmp42" + FAKE_MP4_MARK + str(job_id).encode()
            self.db.execute("UPDATE media_jobs SET status='SUCCEEDED', cost_idr=10246 WHERE id=%s", (job_id,))
            return {"job_id": job_id, "status": "SUCCEEDED", "video_b64": base64.b64encode(body).decode(),
                    "cost_idr": 10246}
        if status == "FAILED":
            return {"job_id": job_id, "status": "FAILED", "error": "failed: moderasi"}
        return {"job_id": job_id, "status": "RUNNING"}


@pytest.fixture()
def vbrief(seed, db):
    return db.execute("INSERT INTO briefs (brand_id, goal, audience, source, media_kind) VALUES "
                      "(%s,'kenalkan jasa aplikasi kasir','UMKM kuliner','telegram','video') RETURNING id",
                      (seed["brand"],)).fetchone()[0]


def _ctx(as_role, llm, tmp_path, pub=None):
    return make_ctx(as_role("app_worker"), llm, pub or ListPublisher(), knowledge="KNOWLEDGE DUMMY", hmac_key=KEY,
                    media=DirMediaStore(tmp_path))


def _approve_script(db, as_role, seed, status="APPROVED", note=None):
    aid = db.execute("SELECT id FROM approvals WHERE subject_type='script' ORDER BY id DESC LIMIT 1").fetchone()[0]
    as_role("app_api").execute("UPDATE approvals SET status=%s, decided_by=%s, note=%s WHERE id=%s",
                               (status, seed["approver"], note, aid))
    return aid


def _to_script_approval(db, as_role, vbrief, tmp_path, llm=None):
    llm = llm or VideoLLM(db, analis=[ANALYSIS], penulis=[DRAFT_VID], qa=[OK])
    ctx = _ctx(as_role, llm, tmp_path)
    rid, cid = start_run(ctx.conn, vbrief)
    assert resume_run(ctx, rid) == "SCRIPT_APPROVAL"
    return ctx, llm, rid, cid


def test_video_brief_stops_at_script_approval_without_video_cost(vbrief, db, as_role, tmp_path):
    ctx, llm, rid, cid = _to_script_approval(db, as_role, vbrief, tmp_path)
    assert db.execute("SELECT format, status, script, script_hash FROM content_items WHERE id=%s", (cid,)).fetchone() == \
        ("reel", "SCRIPT_APPROVAL", SCRIPT, hashlib.sha256(SCRIPT.encode()).hexdigest())
    stype, payload, flags = db.execute("SELECT subject_type, payload_json, risk_flags FROM approvals").fetchone()
    assert stype == "script" and payload["action"] == "video_script" and payload["seconds"] == 15
    assert payload["text"] == SCRIPT and payload["video_prompt"] == VPROMPT and flags == ["video_ai"]
    assert llm.submit_calls == []                                   # belum ada biaya video
    qa_user = [c for c in llm.calls if c[0] == "qa"][0][1]
    assert "SCRIPT (15 detik)" in qa_user and "VIDEO PROMPT:" in qa_user
    assert ctx.publisher.events[-1]["subject_type"] == "script"


def test_script_must_match_dialog_in_video_prompt(vbrief, db, as_role, tmp_path):
    bad = dict(DRAFT_VID, video_prompt="A friendly AI presenter in an office, vertical video, says something nice")
    llm = VideoLLM(db, analis=[ANALYSIS], penulis=[bad, DRAFT_VID], qa=[OK, OK])
    _to_script_approval(db, as_role, vbrief, tmp_path, llm)
    assert [c[0] for c in llm.calls].count("penulis") == 2


def test_full_flow_approve_script_generate_video_then_final_approval(vbrief, db, as_role, seed, tmp_path):
    ctx, llm, rid, cid = _to_script_approval(db, as_role, vbrief, tmp_path)
    llm.polls = ["RUNNING", "SUCCEEDED"]
    _approve_script(db, as_role, seed)
    assert worker.script_decisions(ctx)[0][1] == "VIDEO_GENERATING"
    assert llm.submit_calls == [(VPROMPT, 15, cid)]                 # prompt dari naskah yang DISETUJUI
    worker._video_last_poll.clear()
    assert worker.video_runs(ctx, now=1000.0) == [(rid, "VIDEO_GENERATING")]
    assert worker.video_runs(ctx, now=1005.0) == []                 # jeda poll 20 dtk
    assert worker.video_runs(ctx, now=1030.0) == [(rid, "AWAITING_APPROVAL")]
    payload, flags = db.execute("SELECT payload_json, risk_flags FROM approvals WHERE subject_type='content'").fetchone()
    assert payload["format"] == "reel" and len(payload["asset_keys"]) == 1 and payload["asset_keys"][0].endswith(".mp4")
    assert flags == ["video_ai"] and payload["text"].startswith(DRAFT_VID["caption"])
    key = payload["asset_keys"][0]
    assert db.execute("SELECT video_asset_id, status FROM content_items WHERE id=%s", (cid,)).fetchone() == \
        (key, "AWAITING_APPROVAL")
    assert db.execute("SELECT result_keys FROM media_jobs").fetchone()[0] == [key]
    assert FAKE_MP4_MARK in ctx.media.get_bytes(key)


def test_failed_video_retried_once_then_failed(vbrief, db, as_role, seed, tmp_path):
    ctx, llm, rid, _cid = _to_script_approval(db, as_role, vbrief, tmp_path)
    llm.polls = ["FAILED", "FAILED"]
    _approve_script(db, as_role, seed)
    worker.script_decisions(ctx)
    worker._video_last_poll.clear()
    assert worker.video_runs(ctx, now=1000.0) == [(rid, "VIDEO_GENERATING")]   # gagal → submit ulang
    assert len(llm.submit_calls) == 2
    assert worker.video_runs(ctx, now=2000.0) == [(rid, "FAILED")]
    assert len(llm.submit_calls) == 2 and ctx.publisher.events[-1]["kind"] == "content_failed"


def test_submit_unknown_is_not_retried(vbrief, db, as_role, seed, tmp_path):
    ctx, llm, rid, cid = _to_script_approval(db, as_role, vbrief, tmp_path)
    llm.submits = [MediaUnknown("504 MEDIA_UNKNOWN")]
    _approve_script(db, as_role, seed)
    assert worker.script_decisions(ctx)[0][1] == "FAILED"
    assert "TIDAK PASTI" in ctx.publisher.events[-1]["reason"] and len(llm.submit_calls) == 1


def test_video_budget_blocked_resumes_at_video_step(vbrief, db, as_role, seed, tmp_path):
    ctx, llm, rid, _cid = _to_script_approval(db, as_role, vbrief, tmp_path)
    llm.submits = [BudgetBlocked("409 BUDGET_EXCEEDED")]
    _approve_script(db, as_role, seed)
    assert worker.script_decisions(ctx)[0][1] == "BLOCKED_BUDGET"
    assert db.execute("SELECT blocked_step FROM pipeline_runs WHERE id=%s", (rid,)).fetchone()[0] == "VIDEO_GENERATING"
    assert resume_run(ctx, rid) == "VIDEO_GENERATING" and len(llm.submit_calls) == 2


def test_script_rejected_and_revision(vbrief, db, as_role, seed, tmp_path):
    ctx, llm, rid, cid = _to_script_approval(db, as_role, vbrief, tmp_path)
    llm.q["penulis"].append(DRAFT_VID)
    llm.q["qa"].append(OK)
    _approve_script(db, as_role, seed, "REVISION", "lebih singkat")
    assert worker.script_decisions(ctx)[0][1] == "SCRIPT_APPROVAL"   # naskah baru menunggu approval
    assert db.execute("SELECT count(*) FROM approvals WHERE subject_type='script'").fetchone()[0] == 2
    _approve_script(db, as_role, seed, "REJECTED")
    assert worker.script_decisions(ctx)[0][1] == "REJECTED"
    assert llm.submit_calls == []


# ------------------------------------------------------------------ compose
def test_compose_skips_fake_and_validates_spec():
    raw = b"\x00\x00\x00\x18ftypmp42" + FAKE_MP4_MARK
    assert video_compose.compose(raw) == (raw, "dilewati: video uji (provider palsu)")
    good = {"streams": [{"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920},
                        {"codec_type": "audio", "codec_name": "aac"}], "format": {"duration": "15.0"}}
    assert video_compose.validate_reels(good) == []
    bad = {"streams": [{"codec_type": "video", "codec_name": "hevc", "width": 720, "height": 1280}],
           "format": {"duration": "120"}}
    issues = video_compose.validate_reels(bad)
    assert any("hevc" in i for i in issues) and any("720x1280" in i for i in issues) and any("durasi" in i for i in issues)


# ------------------------------------------------------------------ Telegram: approval naskah
def test_telegram_script_approval_message():
    from app.telegram_bot.approval import approval_message
    v = {"id": 9, "subject_type": "script", "subject_id": 4, "status": "PENDING", "hash_prefix": "a" * 16,
         "expires_at": "2027-01-05T10:00:00+07:00", "risk_flags": ["video_ai"],
         "payload": {"text": SCRIPT, "seconds": 15, "caption": "cap"}, "video_estimate": {"est_cost_idr": 15369}}
    text, rows = approval_message(v)
    assert "Naskah video Reels" in text and SCRIPT in text and "Rp15.369" in text and "presenter AI" in text
    labels = [b[0] for r in rows for b in r]
    assert labels == ["🎬 Buat video", "✏️ Revisi (AI)", "❌ Tolak"]           # tanpa Edit manual


def test_media_store_accepts_mp4(tmp_path):
    s = DirMediaStore(tmp_path)
    key = s.put_bytes(b"\x00\x00\x00\x18ftypmp42abc")
    assert key.endswith(".mp4") and s.get_bytes(key).endswith(b"abc")
    assert s.put_bytes(fake_png("x")).endswith(".png")
