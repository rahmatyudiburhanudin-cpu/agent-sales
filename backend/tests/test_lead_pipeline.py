"""Tes Fase 1 — lead: stream meta_events → lead/pesan → debounce → klasifikasi + draf (Claude, palsu) → approval
→ ig-gateway kirim DM/balas komentar (Graph palsu). PostgreSQL sungguhan + fakeredis."""
import json
from datetime import datetime, timedelta, timezone

import fakeredis
import httpx
import pytest
from cryptography.fernet import Fernet

from app.core.notify import ListPublisher
from app.engine import debounce, meta_events
from app.engine.content_pipeline import make_ctx
from app.engine.lead_pipeline import reply_decisions, run_lead
from app.engine.llm_client import BudgetBlocked, LLMReply
from app.ig_gateway.publish import publish_approval
from app.ig_gateway.tokens import save_token

KEY = b"lead-test-key"
IG = "17841400000000001"  # akun ARA di fixture seed
FK = Fernet.generate_key().decode()


def dm_body(mid="m1", text="Halo kak, harga website berapa?", sender="9001", echo=False):
    return {"object": "instagram", "entry": [{"id": IG, "time": 1, "messaging": [
        {"sender": {"id": IG if echo else sender}, "recipient": {"id": sender if echo else IG}, "timestamp": 1,
         "message": {"mid": mid, "text": text, **({"is_echo": True} if echo else {})}}]}]}


def comment_body(cid="c1", text="Info harga kak", author="7001", username="andi"):
    return {"object": "instagram", "entry": [{"id": IG, "time": 1, "changes": [{"field": "comments", "value": {
        "from": {"id": author, "username": username}, "media": {"id": "m99", "media_product_type": "FEED"},
        "id": cid, "text": text}}]}]}


class FakeLLM:
    def __init__(self, **q):
        self.q = {k: list(v) for k, v in q.items()}
        self.calls = []
        self.hook = None

    def complete(self, agent_role, system, user, **ids):
        self.calls.append((agent_role, user, ids))
        if self.hook:
            self.hook(agent_role)
        item = self.q[agent_role].pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMReply(json.dumps(item), 1, "0")


CLS_PRICE = {"intent": "tanya_harga", "score": 55, "risiko": "rendah", "alasan": "tanya harga"}
CLS_DEMO = {"intent": "minta_demo", "score": 85, "risiko": "rendah", "alasan": "minta demo"}
CLS_SPAM = {"intent": "spam", "score": 0, "risiko": "rendah", "alasan": "promo judi"}
REPLY = {"balasan": "Halo Kak, terima kasih! Untuk website kami tawarkan konsultasi gratis dulu ya.",
         "eskalasi": False, "info_untuk_sales": ""}


@pytest.fixture()
def env(seed, db, as_role, monkeypatch):
    monkeypatch.setenv("IG_FERNET_KEYS", FK)
    r = fakeredis.FakeRedis()
    w = as_role("app_worker")
    pub = ListPublisher()
    save_token(as_role("app_iggw"), seed["ig"], "TOKEN", datetime.now(timezone.utc) + timedelta(days=30))
    return {"db": db, "w": w, "r": r, "pub": pub, "seed": seed, "as_role": as_role}


def ctx_for(env, llm):
    c = make_ctx(env["w"], llm, env["pub"], knowledge="K", hmac_key=KEY)
    c.redis = env["r"]
    return c


def ingest(env, body):
    return [meta_events.ingest(env["w"], env["r"], ev, notify=env["pub"].publish) for ev in meta_events.parse(body)]


# ---------------------------------------------------------------- parse + validasi
def test_parse_dm_comment_and_skips_echo_and_own_comment():
    assert [(e.thread, e.sender_id, e.text) for e in meta_events.parse(dm_body())] == \
        [("dm", "9001", "Halo kak, harga website berapa?")]
    assert meta_events.parse(dm_body(echo=True)) == []               # balasan kita sendiri
    c = meta_events.parse(comment_body())[0]
    assert (c.thread, c.ig_message_id, c.username, c.media_id) == ("comment", "c1", "andi", "m99")
    assert meta_events.parse(comment_body(author=IG)) == []          # komentar akun kita
    read_receipt = {"object": "instagram", "entry": [{"id": IG, "messaging": [
        {"sender": {"id": "9001"}, "recipient": {"id": IG}, "read": {"mid": "x"}}]}]}
    assert meta_events.parse(read_receipt) == []


def test_ingest_creates_lead_dedupes_and_debounces(env):
    assert ingest(env, dm_body()) == ["new"]
    assert ingest(env, dm_body()) == ["dup"]                          # webhook + polling = pesan sama
    assert ingest(env, dm_body(mid="m2", text="Saya butuh toko online")) == ["new"]
    lead = env["db"].execute("SELECT l.id, l.last_inbound_at IS NOT NULL FROM leads l JOIN lead_identities i "
                             "ON i.lead_id = l.id WHERE i.external_id = '9001'").fetchone()
    assert lead[1] and env["db"].execute("SELECT count(*) FROM messages WHERE lead_id=%s", (lead[0],)).fetchone()[0] == 2
    assert list(debounce.pending(env["r"])) == [lead[0]]               # satu timer per lead
    other = dict(dm_body(), entry=[dict(dm_body()["entry"][0], id="999")])
    assert ingest(env, other) == ["unknown_account"]


def test_rate_limit_per_sender_stops_ai_but_keeps_message(env):
    res = [ingest(env, dm_body(mid=f"r{i}", text=f"spam {i}"))[0] for i in range(12)]
    assert res[:10] == ["new"] * 10 and res[10:] == ["rate_limited"] * 2
    assert [e["kind"] for e in env["pub"].events].count("lead_needs_human") == 1


def test_consume_stream_acks_valid_and_invalid(env):
    r = env["r"]
    meta_events.ensure_group(r)
    r.xadd("meta_events", {"body": json.dumps(dm_body()), "received_at": "1"})
    r.xadd("meta_events", {"body": "bukan json", "received_at": "1"})
    r.xadd("meta_events", {"kind": "data_deletion", "body": "{}"})
    r.xadd("meta_events", {"kind": "data_deletion", "body": json.dumps({"kind": "data_deletion", "user_id": "9001",
                                                                        "code": "0123456789abcdef"})})
    r.xadd("meta_events", {"kind": "lainnya", "body": "{}"})
    stats = meta_events.consume(env["w"], r, "t1")
    assert stats == {"new": 1, "invalid": 2, "data_deletion": 1, "other": 1}
    row = env["db"].execute("SELECT status, user_id_sha256 FROM data_deletion_requests WHERE code='0123456789abcdef'").fetchone()
    assert row[0] == "RECEIVED" and row[1] != "9001" and len(row[1]) == 64   # ID mentah tidak disimpan
    assert r.xpending("meta_events", "worker")["pending"] == 0
    assert meta_events.consume(env["w"], r, "t1") == {}               # tidak diproses ulang


# ---------------------------------------------------------------- run: klasifikasi + draf
def _lead_id(env, ext="9001"):
    return env["db"].execute("SELECT lead_id FROM lead_identities WHERE external_id=%s", (ext,)).fetchone()[0]


def test_dm_run_creates_pending_approval_with_server_side_target(env):
    ingest(env, dm_body())
    lid = _lead_id(env)
    llm = FakeLLM(lead_classifier=[CLS_PRICE], lead_responder=[REPLY])
    assert run_lead(ctx_for(env, llm), lid) == "AWAITING_APPROVAL"
    a = env["db"].execute("SELECT subject_type, payload_json, status, expires_at > now() + interval '23 hours' "
                          "FROM approvals").fetchone()
    assert a[0] == "reply" and a[2] == "PENDING" and a[3]
    assert a[1]["action"] == "send_dm" and a[1]["target"] == {"recipient_id": "9001"} and a[1]["ig_account_id"] == IG
    assert llm.calls[0][2]["lead_id"] == lid                          # biaya tercatat per lead (P0)
    assert "Halo kak, harga website berapa?" in llm.calls[1][1]
    assert env["db"].execute("SELECT intent, score FROM leads WHERE id=%s", (lid,)).fetchone() == ("tanya_harga", 55)
    assert env["pub"].events[-1]["kind"] == "approval_request"


def test_spam_ignored_without_responder(env):
    ingest(env, dm_body(text="Menang judi slot klik link"))
    llm = FakeLLM(lead_classifier=[CLS_SPAM], lead_responder=[])
    assert run_lead(ctx_for(env, llm), _lead_id(env)) == "IGNORED"
    assert [c[0] for c in llm.calls] == ["lead_classifier"]
    assert env["db"].execute("SELECT count(*) FROM approvals").fetchone()[0] == 0


def test_demo_request_escalates_to_sales(env):
    ingest(env, dm_body(text="Boleh minta demo Corevo minggu ini?"))
    lid = _lead_id(env)
    llm = FakeLLM(lead_classifier=[CLS_DEMO], lead_responder=[dict(REPLY, eskalasi=True, info_untuk_sales="demo Corevo")])
    assert run_lead(ctx_for(env, llm), lid) == "AWAITING_APPROVAL"
    assert env["db"].execute("SELECT stage FROM leads WHERE id=%s", (lid,)).fetchone()[0] == "QUALIFIED"
    flags = env["db"].execute("SELECT risk_flags FROM approvals").fetchone()[0]
    assert "eskalasi_sales" in flags
    q = [e for e in env["pub"].events if e["kind"] == "lead_qualified"][0]
    assert q["info"] == "demo Corevo" and "username" not in q          # stream tanpa data pribadi


def test_newer_message_during_drafting_supersedes(env):
    ingest(env, dm_body())
    lid = _lead_id(env)
    llm = FakeLLM(lead_classifier=[CLS_PRICE], lead_responder=[REPLY])
    llm.hook = lambda role: role == "lead_responder" and ingest(env, dm_body(mid="m2", text="untuk toko baju ya"))
    assert run_lead(ctx_for(env, llm), lid, r=env["r"]) == "SUPERSEDED"
    assert env["db"].execute("SELECT count(*) FROM approvals").fetchone()[0] == 0  # approver tak lihat draf basi
    assert lid in debounce.pending(env["r"])


def test_new_message_while_awaiting_approval_replaces_draft(env):
    ingest(env, dm_body())
    lid = _lead_id(env)
    c = ctx_for(env, FakeLLM(lead_classifier=[CLS_PRICE, CLS_PRICE], lead_responder=[REPLY, REPLY]))
    run_lead(c, lid)
    ingest(env, dm_body(mid="m2", text="untuk toko baju"))
    assert run_lead(c, lid) == "AWAITING_APPROVAL"
    st = [r[0] for r in env["db"].execute("SELECT status FROM approvals ORDER BY id").fetchall()]
    assert st == ["SUPERSEDED", "PENDING"]


def test_comment_reply_stays_in_comment_thread(env):
    """Komentar dibalas di kolom komentar (balasan publik); balasan AI hanya bila komentar otomatis dimatikan."""
    ingest(env, comment_body())
    llm = FakeLLM(lead_classifier=[CLS_PRICE], lead_responder=[dict(REPLY, balasan="Halo Kak, info lengkap via DM ya!")],
                  lead_verifier=[{"lolos": True, "klaim_tidak_didukung": []}])
    assert run_lead(ctx_for(env, llm), _lead_id(env, "7001")) == "AWAITING_APPROVAL"
    p, days = env["db"].execute("SELECT payload_json, extract(day from expires_at - now()) FROM approvals").fetchone()
    assert p["action"] == "reply_comment" and p["target"] == {"comment_id": "c1"} and days >= 6


def test_budget_exhausted_hands_over_to_human(env):
    ingest(env, dm_body())
    llm = FakeLLM(lead_classifier=[BudgetBlocked("409 BUDGET_EXCEEDED")])
    assert run_lead(ctx_for(env, llm), _lead_id(env)) == "BLOCKED_BUDGET"
    assert env["pub"].events[-1]["kind"] == "lead_needs_human"


def test_drafts_per_hour_limit(env):
    ingest(env, dm_body())
    lid = _lead_id(env)
    c = ctx_for(env, FakeLLM(lead_classifier=[CLS_SPAM] * 5, lead_responder=[]))
    assert [run_lead(c, lid) for _ in range(5)] == ["IGNORED"] * 5
    assert run_lead(c, lid) == "LIMITED"


# ---------------------------------------------------------------- keputusan + kirim lewat ig-gateway
class FakeGraph:
    def __init__(self, exc=None):
        self.exc, self.sent = exc, []

    def send_dm(self, ig_user_id, recipient_id, text):
        if self.exc:
            raise self.exc
        self.sent.append(("dm", recipient_id, text))
        return "mid.out.1"

    def reply_comment(self, comment_id, text):
        self.sent.append(("comment", comment_id, text))
        return "c.out.1"


def _approve(env):
    aid = env["db"].execute("SELECT id FROM approvals WHERE status='PENDING'").fetchone()[0]
    env["as_role"]("app_api").execute("UPDATE approvals SET status='APPROVED', decided_by=%s WHERE id=%s",
                                      (env["seed"]["approver"], aid))
    return aid


def _caller(env, graph):
    ig = env["as_role"]("app_iggw")
    return lambda aid: publish_approval(ig, aid, media=None, hmac_key=KEY, graph_factory=lambda tok, **kw: graph)


def test_approved_dm_is_sent_once_and_recorded(env):
    ingest(env, dm_body())
    lid = _lead_id(env)
    c = ctx_for(env, FakeLLM(lead_classifier=[CLS_PRICE], lead_responder=[REPLY]))
    run_lead(c, lid)
    _approve(env)
    g = FakeGraph()
    assert reply_decisions(c, _caller(env, g)) == [(1, "SENT")]
    assert g.sent == [("dm", "9001", REPLY["balasan"])]
    out = env["db"].execute("SELECT direction, ig_message_id FROM messages WHERE direction='out'").fetchone()
    assert out == ("out", "mid.out.1")
    assert env["db"].execute("SELECT stage FROM leads WHERE id=%s", (lid,)).fetchone()[0] == "ENGAGED"
    assert reply_decisions(c, _caller(env, g)) == [] and len(g.sent) == 1   # tidak dikirim dua kali
    assert env["pub"].events[-1]["kind"] == "reply_sent"


def test_timeout_is_send_unknown_never_resent(env):
    ingest(env, dm_body())
    c = ctx_for(env, FakeLLM(lead_classifier=[CLS_PRICE], lead_responder=[REPLY]))
    run_lead(c, _lead_id(env))
    aid = _approve(env)
    assert reply_decisions(c, _caller(env, FakeGraph(exc=httpx.ReadTimeout("t")))) == [(1, "SEND_UNKNOWN")]
    g = FakeGraph()
    assert _caller(env, g)(aid)["state"] == "SEND_UNKNOWN" and g.sent == []
    assert env["pub"].events[-1]["kind"] == "reply_failed"


def test_reject_revision_and_expiry(env):
    ingest(env, dm_body())
    lid = _lead_id(env)
    c = ctx_for(env, FakeLLM(lead_classifier=[CLS_PRICE], lead_responder=[REPLY, dict(REPLY, balasan="Versi singkat")]))
    run_lead(c, lid)
    api = env["as_role"]("app_api")
    aid = env["db"].execute("SELECT id FROM approvals").fetchone()[0]
    api.execute("UPDATE approvals SET status='REVISION', decided_by=%s, note='lebih singkat' WHERE id=%s",
                (env["seed"]["approver"], aid))
    assert reply_decisions(c, None) == [(1, "AWAITING_APPROVAL")]
    assert "lebih singkat" in c.llm.calls[-1][1]
    new = env["db"].execute("SELECT id, payload_json->>'text' FROM approvals WHERE status='PENDING'").fetchone()
    assert new[1] == "Versi singkat"
    env["db"].execute("SET session_replication_role = replica")
    env["db"].execute("UPDATE approvals SET expires_at = now() - interval '1 minute' WHERE id=%s", (new[0],))
    env["db"].execute("SET session_replication_role = origin")
    assert reply_decisions(c, None) == [(1, "EXPIRED")]
    assert env["pub"].events[-1]["kind"] == "lead_needs_human"


def test_worker_tick_end_to_end(env, monkeypatch):
    """stream → debounce jatuh tempo → draf → approval (alur worker sebenarnya)."""
    from app.engine import worker
    c = ctx_for(env, FakeLLM(lead_classifier=[CLS_PRICE], lead_responder=[REPLY]))
    meta_events.ensure_group(env["r"])
    env["r"].xadd("meta_events", {"body": json.dumps(dm_body())})
    assert worker.lead_events(c) == {"new": 1}
    assert worker.lead_due(c) == []                                    # masih dalam jendela debounce
    import time
    assert worker.lead_due(c, now=time.time() + 120) == [(_lead_id(env), "AWAITING_APPROVAL")]


# ---------------------------------------------------------------- tampilan Telegram
def test_reply_approval_message_shows_context_and_deadline():
    from app.telegram_bot.approval import approval_message
    exp = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
    v = {"id": 7, "subject_type": "reply", "subject_id": 3, "status": "PENDING", "hash_prefix": "a" * 16,
         "expires_at": exp, "risk_flags": ["eskalasi_sales"],
         "payload": {"action": "send_dm", "text": "Halo Kak!", "target": {"recipient_id": "1"}},
         "context": {"lead_id": 2, "username": "budi", "intent": "minta_demo", "score": 85,
                     "messages": [{"direction": "in", "thread": "dm", "text": "Minta demo dong"}]}}
    text, rows = approval_message(v)
    assert "Draf DM untuk @budi" in text and "👤 Minta demo dong" in text and "Halo Kak!" in text
    assert "sisa ±5 jam" in text and "SALES" in text and rows[0][0][1].startswith("apv|7|ok|")


# ---------------------------------------------------------------- mode TES staging (koma) — kedaluwarsa otomatis
def test_test_mode_expires_and_is_bounded(monkeypatch):
    from datetime import date
    from app.engine.lead_pipeline import test_mode_until
    today = date(2026, 12, 17)
    monkeypatch.delenv("LEAD_TEST_AGENTS_UNTIL", raising=False)
    assert test_mode_until(today) is None
    for val, ok in [("2026-12-31", True), ("2026-12-17", True), ("2026-12-16", False),
                    ("2027-03-01", False), ("besok", False)]:
        monkeypatch.setenv("LEAD_TEST_AGENTS_UNTIL", val)
        assert (test_mode_until(today) is not None) is ok, val


def test_test_mode_uses_test_agents_and_flags_draft(env, monkeypatch):
    from datetime import date, timedelta as td
    monkeypatch.setenv("LEAD_TEST_AGENTS_UNTIL", (date.today() + td(days=7)).isoformat())
    ingest(env, dm_body())
    llm = FakeLLM(lead_classifier_test=[CLS_PRICE], lead_responder_test=[REPLY])
    assert run_lead(ctx_for(env, llm), _lead_id(env)) == "AWAITING_APPROVAL"
    assert [c[0] for c in llm.calls] == ["lead_classifier_test", "lead_responder_test"]
    assert "mode_tes" in env["db"].execute("SELECT risk_flags FROM approvals").fetchone()[0]
