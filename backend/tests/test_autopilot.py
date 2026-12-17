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
