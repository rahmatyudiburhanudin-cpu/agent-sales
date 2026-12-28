"""Tes autopilot balasan lead (keputusan 2026-12-17): pertanyaan umum terkirim otomatis setelah jeda,
lead penting ke sales; api memeriksa ulang secara independen (worker tidak dipercaya)."""
import json

import fakeredis
import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api import autopilot as ap_mod
from app.core import reply_policy
from app.core.notify import ListPublisher
from app.engine import meta_events, worker
from app.engine.content_pipeline import make_ctx
from app.engine.lead_pipeline import run_lead
from tests.test_lead_pipeline import CLS_PRICE, REPLY, FakeLLM, dm_body

KEY = "autopilot-hmac"
TOKEN, AP_TOKEN = "svc", "ap-token"
CLS_SVC = {"intent": "tanya_layanan", "score": 40, "risiko": "rendah", "alasan": "tanya layanan"}
CLS_COMPLAINT = {"intent": "keluhan", "score": 30, "risiko": "tinggi", "alasan": "komplain"}
OK = {"lolos": True, "klaim_tidak_didukung": [], "alasan": "ok"}
BAD = {"lolos": False, "klaim_tidak_didukung": ["garansi 1 tahun"], "alasan": "tidak ada di knowledge"}
KNOW = "ARA berpengalaman lebih dari 40 proyek. Paket Starter Rp 1.500.000. Website: aratechnology.id"


# ---------------------------------------------------------------- pemeriksaan kode (tanpa LLM)
def test_code_flags_numbers_links_and_banned():
    f = reply_policy.code_flags
    assert f("Kami sudah 40+ proyek, paket Starter Rp1.500.000 ya Kak", KNOW, []) == []
    assert f("Harga mulai Rp 2.000.000", KNOW, []) == ["angka_tidak_dikenal"]
    assert f("Cek aratechnology.id ya Kak.", KNOW, []) == []
    assert f("Cek aratechnology.id/promo-rahasia", KNOW, []) == ["tautan_tidak_dikenal"]  # path karangan
    assert f("Cek promo-murah.com", KNOW, []) == ["tautan_tidak_dikenal"]
    assert "klaim_terlarang" in f("Dijamin 100% aman", KNOW, ["100% aman"])
    assert reply_policy.eligible(["autopilot", "mode_tes"]) and not reply_policy.eligible(["autopilot", "eskalasi_sales"])


# ---------------------------------------------------------------- fixture
@pytest.fixture()
def env(seed, db, as_role, pg_cluster, monkeypatch):
    monkeypatch.setenv("API_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("AUTOPILOT_TOKEN", AP_TOKEN)
    monkeypatch.setenv("PAYLOAD_HMAC_KEY", KEY)
    monkeypatch.setenv("API_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    monkeypatch.setattr(ap_mod, "knowledge", lambda: KNOW)
    db.execute("INSERT INTO users (name, email, password_hash, role) VALUES "
               "('Autopilot', 'autopilot@system.local', '!', 'approver') ON CONFLICT DO NOTHING")
    db.execute("INSERT INTO users (name, email, password_hash, role, telegram_user_id) VALUES "
               "('Admin', 'adm@x.id', 'x', 'admin', 555)")
    db.execute("INSERT INTO autopilot_settings (id, enabled) VALUES (1, true) "
               "ON CONFLICT (id) DO UPDATE SET enabled = true, delay_s = 90, daily_cap_per_lead = 3")
    yield {"db": db, "w": as_role("app_worker"), "r": fakeredis.FakeRedis(), "pub": ListPublisher(), "seed": seed}
    db.execute("UPDATE autopilot_settings SET enabled = false, delay_s = 90, daily_cap_per_lead = 3, updated_by = NULL")


def ctx_for(env, llm):
    c = make_ctx(env["w"], llm, env["pub"], knowledge=KNOW, hmac_key=KEY.encode())
    c.redis = env["r"]
    return c


def draft(env, cls, reply=REPLY, verdict=OK, sender="9001", mid="m1"):
    for ev in meta_events.parse(dm_body(mid=mid, sender=sender)):
        meta_events.ingest(env["w"], env["r"], ev)
    lid = env["db"].execute("SELECT lead_id FROM lead_identities WHERE external_id=%s", (sender,)).fetchone()[0]
    llm = FakeLLM(lead_classifier=[cls], lead_responder=[reply], lead_verifier=[verdict])
    status = run_lead(ctx_for(env, llm), lid)
    row = env["db"].execute("SELECT id, risk_flags FROM approvals ORDER BY id DESC LIMIT 1").fetchone()
    return status, row, llm


def age(env, aid, seconds=200):
    env["db"].execute("SET session_replication_role = replica")
    env["db"].execute("UPDATE approvals SET created_at = now() - make_interval(secs => %s) WHERE id=%s", (seconds, aid))
    env["db"].execute("SET session_replication_role = origin")


def client():
    return TestClient(api_main.app)


def approve(aid, token=AP_TOKEN):
    return client().post("/internal/autopilot/approve", json={"approval_id": aid},
                         headers={"Authorization": f"Bearer {token}"})


# ---------------------------------------------------------------- worker: kandidat vs ke sales
def test_general_question_becomes_autopilot_candidate(env):
    status, (aid, flags), llm = draft(env, CLS_SVC)
    assert status == "AWAITING_APPROVAL" and "autopilot" in flags
    assert [c[0] for c in llm.calls] == ["lead_classifier", "lead_responder", "lead_verifier"]


def test_price_question_with_known_price_is_automatic(env):
    _s, (_aid, flags), _ = draft(env, CLS_PRICE, reply=dict(REPLY, balasan="Paket Starter Rp 1.500.000/bulan ya Kak."))
    assert "autopilot" in flags


@pytest.mark.parametrize("cls,reply,verdict,expect", [
    (CLS_COMPLAINT, REPLY, OK, "eskalasi_sales"),                                         # keluhan → sales
    (CLS_SVC, dict(REPLY, eskalasi=True), OK, "eskalasi_sales"),                         # minta penawaran
    (CLS_SVC, dict(REPLY, di_luar_knowledge=True), OK, "di_luar_knowledge"),
    (CLS_SVC, dict(REPLY, balasan="Harga Rp 2.000.000 saja Kak"), OK, "angka_tidak_dikenal"),
    (CLS_SVC, REPLY, BAD, "verifikasi_gagal"),                                            # pemeriksa fakta menolak
])
def test_important_or_unsafe_goes_to_sales(env, cls, reply, verdict, expect):
    _s, (_aid, flags), _ = draft(env, cls, reply=reply, verdict=verdict)
    assert expect in flags and "autopilot" not in flags


def test_autopilot_off_means_manual(env):
    env["db"].execute("UPDATE autopilot_settings SET enabled = false")
    _s, (_aid, flags), llm = draft(env, CLS_SVC)
    assert "autopilot" not in flags and "lead_verifier" not in [c[0] for c in llm.calls]


# ---------------------------------------------------------------- api: persetujuan otomatis + pemeriksaan ulang
def test_api_approves_after_delay_as_autopilot_user(env):
    _s, (aid, _f), _ = draft(env, CLS_SVC)
    assert approve(aid).json()["detail"]["error"] == "TOO_EARLY"
    assert approve(aid, token="salah").status_code == 401
    age(env, aid)
    r = approve(aid)
    assert r.status_code == 200 and r.json()["status"] == "APPROVED" and r.json()["decided_by"] == "Autopilot"
    assert env["db"].execute("SELECT decided_via FROM approvals WHERE id=%s", (aid,)).fetchone()[0] == "auto_policy"
    assert env["db"].execute("SELECT count(*) FROM audit_log WHERE action='approval_autopilot'").fetchone()[0] == 1


def test_hold_blocks_autopilot(env):
    _s, (aid, _f), _ = draft(env, CLS_SVC)
    r = client().post("/internal/telegram/approval/hold", json={"telegram_user_id": 111, "approval_id": aid},
                      headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200 and r.json()["autopilot"]["held"] is True
    age(env, aid)
    assert approve(aid).json()["detail"]["error"] == "HELD"


def test_api_rechecks_even_if_worker_flags_bad_text(env):
    """Worker dibobol: draf berisi angka karangan ditandai 'autopilot'. api tetap menolak."""
    from ara_common import payload_hash
    _s, (aid, _f), _ = draft(env, CLS_SVC)
    run_id = env["db"].execute("SELECT subject_id FROM approvals WHERE id=%s", (aid,)).fetchone()[0]
    p = {"action": "send_dm", "ig_account_id": "17841400000000001", "target": {"recipient_id": "9001"},
         "text": "Diskon 90% hanya Rp 99.000!", "asset_keys": []}
    env["db"].execute("UPDATE approvals SET status='SUPERSEDED' WHERE id=%s", (aid,))
    bad = env["w"].execute(
        "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, risk_flags, status, expires_at) "
        "VALUES ('reply', %s, %s, %s, '{autopilot}', 'PENDING', now() + interval '1 day') RETURNING id",
        (run_id, json.dumps(p), payload_hash(p, KEY.encode()))).fetchone()[0]
    age(env, bad)
    assert approve(bad).json()["detail"]["error"] == "POLICY_CHECK_FAILED"


def test_daily_cap_and_kill_switch(env):
    env["db"].execute("UPDATE autopilot_settings SET daily_cap_per_lead = 1")
    _s, (aid, _f), _ = draft(env, CLS_SVC)
    age(env, aid)
    assert approve(aid).status_code == 200
    env["db"].execute("UPDATE pipeline_runs SET status='SENT' WHERE kind='lead'")
    _s, (_aid2, flags), _ = draft(env, CLS_SVC, mid="m2")
    assert "batas_autopilot" in flags and "autopilot" not in flags
    # /autopilot off (admin) = tombol darurat
    r = client().post("/internal/telegram/autopilot", json={"telegram_user_id": 555, "enabled": False},
                      headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200 and r.json()["enabled"] is False
    r = client().post("/internal/telegram/autopilot", json={"telegram_user_id": 111, "enabled": True},
                      headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 403                                                # approver bukan admin


def test_worker_submits_due_candidates(env):
    _s, (aid, _f), _ = draft(env, CLS_SVC)
    c = ctx_for(env, FakeLLM())
    called = []
    assert worker.autopilot_due(c, call_api=lambda a: called.append(a) or 200) == []   # jeda belum lewat
    age(env, aid)
    assert worker.autopilot_due(c, call_api=lambda a: called.append(a) or 200) == [(aid, 200)]


def test_telegram_shows_autopilot_countdown_and_takeover():
    from app.telegram_bot.approval import approval_message
    v = {"id": 9, "subject_type": "reply", "subject_id": 1, "status": "PENDING", "hash_prefix": "b" * 16,
         "expires_at": "2026-12-18T10:00:00+00:00", "risk_flags": ["autopilot"],
         "payload": {"action": "send_dm", "text": "Halo Kak"}, "context": {"lead_id": 1, "messages": []},
         "autopilot": {"enabled": True, "send_at": "2026-12-17T10:01:30+00:00", "held": False}}
    text, rows = approval_message(v)
    assert "AUTOPILOT" in text and "17:01" in text and rows[0][0] == ("✋ Ambil alih", f"apv|9|hold|{'b' * 16}")
    v["autopilot"]["held"] = True
    text, rows = approval_message(v)
    assert "Diambil alih" in text and rows[0][0][0] == "✅ Setujui"


# ---------------------------------------------------------------- komentar: balas di kolom komentar, TEMPLATE (2026-12-28)
from tests.test_lead_pipeline import CLS_DEMO, CLS_SPAM, comment_body  # noqa: E402


@pytest.fixture()
def comments_on(env):
    env["db"].execute("UPDATE autopilot_settings SET enabled = false, comments_auto = true")  # autopilot DM mati
    yield
    env["db"].execute("UPDATE autopilot_settings SET comments_auto = true")


def comment_draft(env, cls, author="7001", cid="c1"):
    for ev in meta_events.parse(comment_body(cid=cid, author=author)):
        meta_events.ingest(env["w"], env["r"], ev)
    lid = env["db"].execute("SELECT lead_id FROM lead_identities WHERE external_id=%s", (author,)).fetchone()[0]
    llm = FakeLLM(lead_classifier=[cls], lead_responder=[REPLY], lead_verifier=[OK])
    status = run_lead(ctx_for(env, llm), lid)
    row = env["db"].execute("SELECT id, risk_flags, payload_json FROM approvals ORDER BY id DESC LIMIT 1").fetchone()
    return status, row, lid, llm


def test_comment_general_gets_public_template_only_classifier_tokens(env, comments_on):
    status, (aid, flags, p), _, llm = comment_draft(env, CLS_SVC)
    assert status == "AWAITING_APPROVAL"
    assert [c[0] for c in llm.calls] == ["lead_classifier"]                # tanpa penulis/verifier -> hemat token
    assert p["action"] == "reply_comment" and p["target"] == {"comment_id": "c1"}
    assert p["text"] == reply_policy.COMMENT_TEMPLATE_TEXT and set(flags) == {"autopilot", reply_policy.TEMPLATE_FLAG}
    assert "approval_request" not in [e["kind"] for e in env["pub"].events]   # tanpa tombol Telegram
    age(env, aid)
    r = approve(aid)   # autopilot DM mati, komentar tetap otomatis
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"


def test_comment_important_gets_dm_invite_and_sales_notified(env, comments_on):
    status, (aid, flags, p), lid, llm = comment_draft(env, CLS_DEMO)
    assert [c[0] for c in llm.calls] == ["lead_classifier"]
    assert p["action"] == "reply_comment" and p["text"] == reply_policy.HANDOFF_TEXT
    assert set(flags) == {"autopilot", reply_policy.HANDOFF_FLAG}
    ev = [e for e in env["pub"].events if e["kind"] == "comment_handoff"][-1]
    assert ev["lead_id"] == lid and ev["reasons"] == ["eskalasi_sales"]
    assert env["db"].execute("SELECT stage FROM leads WHERE id=%s", (lid,)).fetchone()[0] == "QUALIFIED"
    age(env, aid)
    assert approve(aid).json()["status"] == "APPROVED"


def test_comment_spam_ignored(env, comments_on):
    status, _row, _, _ = comment_draft(env, CLS_SPAM)
    assert status == "IGNORED"
    assert env["db"].execute("SELECT count(*) FROM approvals").fetchone()[0] == 0


def test_comment_daily_cap_falls_back_to_manual(env, comments_on):
    env["db"].execute("UPDATE autopilot_settings SET daily_cap_per_lead = 1")
    _s, (aid, _f, _p), _, _ = comment_draft(env, CLS_SVC)
    age(env, aid)
    assert approve(aid).status_code == 200
    env["db"].execute("UPDATE pipeline_runs SET status='SENT' WHERE kind='lead'")
    _s, (_aid2, flags2, _p2), _, _ = comment_draft(env, CLS_SVC, cid="c2")
    assert "batas_autopilot" in flags2 and "autopilot" not in flags2
    assert "approval_request" in [e["kind"] for e in env["pub"].events]


def test_api_rejects_comment_ai_text_or_wrong_template(env, comments_on):
    """Worker dibobol: komentar otomatis dengan teks AI / template tertukar -> api menolak."""
    from ara_common import payload_hash
    _s, (aid, _f, p), _, _ = comment_draft(env, CLS_SVC)
    run_id = env["db"].execute("SELECT subject_id FROM approvals WHERE id=%s", (aid,)).fetchone()[0]
    env["db"].execute("UPDATE approvals SET status='SUPERSEDED' WHERE id=%s", (aid,))
    cases = [("Halo, kami beri diskon spesial!", ["autopilot", reply_policy.TEMPLATE_FLAG]),
             (reply_policy.HANDOFF_TEXT, ["autopilot", reply_policy.TEMPLATE_FLAG]),
             (REPLY["balasan"], ["autopilot"])]
    for text, flags in cases:
        bad = dict(p, text=text)
        bid = env["w"].execute(
            "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, risk_flags, status, "
            "expires_at) VALUES ('reply', %s, %s, %s, %s, 'PENDING', now() + interval '1 day') RETURNING id",
            (run_id, json.dumps(bad), payload_hash(bad, KEY.encode()), flags)).fetchone()[0]
        age(env, bid)
        assert approve(bid).json()["detail"]["error"] == "COMMENT_NOT_TEMPLATE", text
        env["db"].execute("UPDATE approvals SET status='SUPERSEDED' WHERE id=%s", (bid,))


def test_comments_kill_switch_uses_normal_ai_draft_and_manual_approval(env, comments_on):
    env["db"].execute("UPDATE autopilot_settings SET comments_auto = false")
    _status, (_aid, flags, p), _, llm = comment_draft(env, CLS_SVC)
    assert p["action"] == "reply_comment" and "autopilot" not in flags
    assert "lead_responder" in [c[0] for c in llm.calls]
    assert "approval_request" in [e["kind"] for e in env["pub"].events]


def test_worker_autopilot_due_handles_comments_when_dm_autopilot_off(env, comments_on):
    _s, (aid, _f, _p), _, _ = comment_draft(env, CLS_SVC)
    _s2, (dm_aid, _f2), _ = draft(env, CLS_SVC, sender="9002", mid="m9")  # DM: autopilot DM mati -> bukan kandidat
    age(env, aid)
    age(env, dm_aid)
    calls = []
    out = worker.autopilot_due(ctx_for(env, FakeLLM()), call_api=lambda a: calls.append(a) or 200)
    assert calls == [aid] and out == [(aid, 200)]


def test_dm_two_paths_potential_manual_general_auto(env):
    """DM: lead potensial -> approval manual Telegram; pertanyaan umum -> otomatis (autopilot DM menyala)."""
    _s, (_aid_gen, flags_gen), _ = draft(env, CLS_SVC)
    assert "autopilot" in flags_gen
    _s, (aid_pot, flags_pot), _ = draft(env, CLS_DEMO, reply=dict(REPLY, eskalasi=True), sender="9003", mid="m3")
    assert "autopilot" not in flags_pot and "eskalasi_sales" in flags_pot
    kinds = [(e["kind"], e.get("approval_id")) for e in env["pub"].events]
    assert ("approval_request", aid_pot) in kinds


def test_migration_turns_dm_autopilot_on_once(env):
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "migrations/0014_dm_autopilot_default_on.sql").read_text("utf-8")
    env["db"].execute("UPDATE autopilot_settings SET enabled = false, updated_by = NULL")
    env["db"].execute(sql)
    assert env["db"].execute("SELECT enabled FROM autopilot_settings").fetchone()[0] is True
    admin = env["db"].execute("SELECT id FROM users WHERE email='adm@x.id'").fetchone()[0]
    env["db"].execute("UPDATE autopilot_settings SET enabled = false, updated_by = %s", (admin,))  # admin mematikan
    env["db"].execute(sql)
    assert env["db"].execute("SELECT enabled FROM autopilot_settings").fetchone()[0] is False


def test_bot_comment_toggle(env):
    import asyncio
    from app.telegram_bot.admin_cmds import autopilot_cmd

    class Api:
        async def set_autopilot(self, tg, **kw):
            self.kw = kw
            return {"enabled": False, "comments_auto": kw.get("comments_auto"), "delay_s": 90, "daily_cap_per_lead": 3}
    a = Api()
    text = asyncio.run(autopilot_cmd(a, 555, ["komentar", "off"]))
    assert a.kw == {"comments_auto": False} and "Komentar" in text and "\U0001F534" in text
