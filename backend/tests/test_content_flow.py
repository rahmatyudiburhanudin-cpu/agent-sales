"""Alur end-to-end konten: /brief (bot → api) → worker → approval di Telegram → keputusan → worker.

LLM palsu; api, worker, dan trigger DB sungguhan (api_role memutuskan, worker_role menjalankan pipeline).
"""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.users import add_user
from app.core.notify import ListPublisher
from app.engine import worker
from app.engine.content_pipeline import make_ctx
from app.telegram_bot import approval as ui
from app.telegram_bot.main import ApiClient
from app.telegram_bot.notifications import format_notification

TOKEN, KEY = "svc", "hmac-flow-test"
ADMIN, SALES, STRANGER = 6119971404, 222, 999

ANALYSIS = {"angle": "a", "audience": "b", "key_points": ["c"], "cta": "DM"}
DRAFT = {"caption": "Website untuk UMKM, konsultasi gratis! DM kami.", "hashtags": ["#umkm"]}
DRAFT2 = {"caption": "Versi singkat: website UMKM, konsultasi gratis. DM!", "hashtags": ["#umkm"]}
OK = {"pass": True, "issues": []}


class FakeLLM:
    def __init__(self, **q):
        self.q = {k: list(v) for k, v in q.items()}
        self.calls = []

    def complete(self, agent_role, system, user, **ids):
        from app.engine.llm_client import LLMReply
        self.calls.append((agent_role, user))
        return LLMReply(json.dumps(self.q[agent_role].pop(0)), 1, "0")


@pytest.fixture()
def env(seed, db, as_role, pg_cluster, monkeypatch):
    monkeypatch.setenv("API_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("PAYLOAD_HMAC_KEY", KEY)
    monkeypatch.setenv("API_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    a = as_role("app_api")
    add_user(a, name="Matt", email="m@x.id", role="admin", telegram_id=ADMIN)
    add_user(a, name="Viewer", email="v@x.id", role="viewer", telegram_id=SALES)
    return as_role("app_worker")


def _client():
    return ApiClient("http://api", TOKEN, transport=httpx.ASGITransport(app=api_main.app))


def _run(coro):
    return asyncio.run(coro)


def test_full_flow_brief_approve(env, db):
    pub = ListPublisher()
    llm = FakeLLM(analis=[ANALYSIS], penulis=[DRAFT], qa=[OK])
    ctx = make_ctx(env, llm, pub, knowledge="K", hmac_key=KEY.encode())

    async def brief():
        c = _client()
        try:
            return await c.brief(ADMIN, "Promosi jasa website untuk UMKM")
        finally:
            await c.aclose()
    bid = _run(brief())["brief_id"]
    assert db.execute("SELECT source, created_by FROM briefs WHERE id=%s", (bid,)).fetchone()[0] == "telegram"

    assert worker.tick(ctx)["briefs"] == ["AWAITING_APPROVAL"]
    assert worker.tick(ctx) == {"briefs": [], "decisions": [], "blocked": []}      # tidak diproses dua kali
    ev = pub.events[-1]
    assert ev["kind"] == "approval_request"

    async def approve():
        c = _client()
        ud: dict = {}
        try:
            view = await c.approval(ADMIN, ev["approval_id"])
            text, rows = ui.approval_message(view)
            ok_btn = rows[0][0][1]
            confirm_text, confirm_rows = await ui.handle_callback(c, ADMIN, ok_btn, ud)
            done_text, done_rows = await ui.handle_callback(c, ADMIN, confirm_rows[0][0][1], ud)
            again = await ui.handle_callback(c, ADMIN, confirm_rows[0][0][1], ud)       # tekan dua kali
            return text, confirm_text, done_text, done_rows, again
        finally:
            await c.aclose()
    text, confirm, done, done_rows, again = _run(approve())
    assert DRAFT["caption"] in text and "Yakin SETUJUI" in confirm
    assert "✅ Disetujui oleh Matt" in done and done_rows is None
    assert "sudah diputuskan" in again[0] or "Disetujui" in again[0]

    st = db.execute("SELECT status, decided_via, telegram_user_id FROM approvals").fetchone()
    assert st == ("APPROVED", "telegram", ADMIN)
    assert db.execute("SELECT action FROM audit_log WHERE action LIKE 'approval_%'").fetchone()[0] == "approval_approve"
    assert worker.tick(ctx)["decisions"] == [(ev["approval_id"], "SCHEDULED")]
    assert db.execute("SELECT status FROM content_items").fetchone()[0] == "SCHEDULED"


def test_revision_flow_creates_new_approval(env, db):
    pub = ListPublisher()
    llm = FakeLLM(analis=[ANALYSIS], penulis=[DRAFT, DRAFT2], qa=[OK, OK])
    ctx = make_ctx(env, llm, pub, knowledge="K", hmac_key=KEY.encode())
    db.execute("INSERT INTO briefs (brand_id, goal, source) SELECT id, 'brief uji revisi', 'web' FROM brands")
    worker.tick(ctx)
    aid = pub.events[-1]["approval_id"]

    async def revise():
        c = _client()
        ud: dict = {}
        try:
            view = await c.approval(ADMIN, aid)
            rev_btn = ui.approval_message(view)[1][0][1][1]
            prompt, _ = await ui.handle_callback(c, ADMIN, rev_btn, ud)
            reply = await ui.handle_text(c, ADMIN, "lebih singkat ya", ud)
            no_mode = await ui.handle_text(c, ADMIN, "halo", ud)                          # bukan mode revisi
            return prompt, reply, no_mode
        finally:
            await c.aclose()
    prompt, reply, no_mode = _run(revise())
    assert "Ketik catatan revisi" in prompt and "dikirim" in reply and no_mode is None
    assert db.execute("SELECT status, note FROM approvals WHERE id=%s", (aid,)).fetchone() == ("REVISION", "lebih singkat ya")

    assert worker.tick(ctx)["decisions"] == [(aid, "AWAITING_APPROVAL")]
    assert "REVISI WAJIB DARI APPROVER (manusia):\nlebih singkat ya" in llm.calls[3][1]
    new = pub.events[-1]["approval_id"]
    assert new != aid
    assert db.execute("SELECT payload_json->>'text' FROM approvals WHERE id=%s", (new,)).fetchone()[0].startswith("Versi singkat")


def test_reject_and_permissions(env, db):
    pub = ListPublisher()
    llm = FakeLLM(analis=[ANALYSIS], penulis=[DRAFT], qa=[OK])
    ctx = make_ctx(env, llm, pub, knowledge="K", hmac_key=KEY.encode())
    db.execute("INSERT INTO briefs (brand_id, goal, source) SELECT id, 'brief uji tolak', 'web' FROM brands")
    worker.tick(ctx)
    aid = pub.events[-1]["approval_id"]
    h = db.execute("SELECT payload_hash FROM approvals WHERE id=%s", (aid,)).fetchone()[0][:16]

    async def go():
        c = _client()
        try:
            viewer = await ui.handle_callback(c, SALES, f"apd|{aid}|approve|{h}", {})
            stranger = await ui.handle_callback(c, STRANGER, f"apd|{aid}|approve|{h}", {})
            forged = await ui.handle_callback(c, ADMIN, f"apd|{aid}|approve|{'0' * 16}", {})
            rejected = await ui.handle_callback(c, ADMIN, f"apd|{aid}|reject|{h}", {})
            viewer_brief = None
            try:
                await c.brief(SALES, "brief dari viewer tidak boleh")
            except Exception as e:  # noqa: BLE001
                viewer_brief = e
            return viewer, stranger, forged, rejected, viewer_brief
        finally:
            await c.aclose()
    viewer, stranger, forged, rejected, viewer_brief = _run(go())
    assert "Hanya approver" in viewer[0] and "belum terdaftar" in stranger[0]
    assert "tidak berlaku" in forged[0]
    assert "❌ Ditolak oleh Matt" in rejected[0]
    assert getattr(viewer_brief, "status", None) == 403
    assert worker.tick(ctx)["decisions"] == [(aid, "REJECTED")]


def test_tampered_payload_rejected(env, db):
    pub = ListPublisher()
    ctx = make_ctx(env, FakeLLM(analis=[ANALYSIS], penulis=[DRAFT], qa=[OK]), pub, knowledge="K",
                   hmac_key=KEY.encode())
    db.execute("INSERT INTO briefs (brand_id, goal, source) SELECT id, 'brief uji tamper', 'web' FROM brands")
    worker.tick(ctx)
    aid = pub.events[-1]["approval_id"]
    h = db.execute("SELECT payload_hash FROM approvals WHERE id=%s", (aid,)).fetchone()[0][:16]
    db.execute("ALTER TABLE approvals DISABLE TRIGGER approvals_guard")  # simulasi DB dibobol (superuser)
    db.execute("UPDATE approvals SET payload_json = payload_json || '{\"text\":\"PROMO PALSU\"}' WHERE id=%s", (aid,))
    db.execute("ALTER TABLE approvals ENABLE TRIGGER approvals_guard")

    async def go():
        c = _client()
        try:
            return await ui.handle_callback(c, ADMIN, f"apd|{aid}|approve|{h}", {})
        finally:
            await c.aclose()
    assert "tidak cocok dengan hash" in _run(go())[0]
    assert db.execute("SELECT status FROM approvals WHERE id=%s", (aid,)).fetchone()[0] == "PENDING"


def test_content_notifications_format():
    t = format_notification({"kind": "content_failed", "content_id": 3, "reason": "QA gagal", "issues": ["CTA"]})
    assert "Konten #3 gagal" in t and "• CTA" in t
    b = format_notification({"kind": "content_blocked", "content_id": 3, "step": "WRITING"})
    assert "WRITING" in b and "/setlimit" in b


def test_expiry_shown_in_wib():
    text, _ = ui.approval_message({"id": 1, "subject_id": 2, "status": "PENDING", "hash_prefix": "0" * 16,
                                   "expires_at": "2026-12-21T09:27:00+00:00", "payload": {"text": "x"}})
    assert "21-12-2026 16:27 WIB" in text
