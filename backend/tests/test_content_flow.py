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
    assert worker.tick(ctx) == {"briefs": [], "decisions": [], "scripts": [], "videos": [], "blocked": [], "stale": [], "published": [], "deleted": [], "lead_events": {}, "lead_runs": [], "autopilot": [], "lead_replies": [], "lead_blocked": 0, "reminders": []}   # tidak diproses dua kali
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
    assert "Menunggu balasan Revisi" in prompt and "dikirim" in reply[0] and no_mode is None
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


def test_edit_and_approve(env, db):
    pub = ListPublisher()
    ctx = make_ctx(env, FakeLLM(analis=[ANALYSIS], penulis=[DRAFT], qa=[OK]), pub, knowledge="K",
                   hmac_key=KEY.encode())
    db.execute("UPDATE brands SET banned_claims = '{\"pasti ranking 1\"}'")
    db.execute("INSERT INTO briefs (brand_id, goal, source) SELECT id, 'brief uji edit', 'web' FROM brands")
    worker.tick(ctx)
    aid = pub.events[-1]["approval_id"]
    mine = "Caption buatan Matt: website UMKM, DM ya! #umkm"

    async def go():
        c = _client()
        ud: dict = {}
        try:
            view = await c.approval(ADMIN, aid)
            edit_btn = ui.approval_message(view)[1][1][0][1]
            prompt, _ = await ui.handle_callback(c, ADMIN, edit_btn, ud)
            bad_preview, bad_rows = await ui.handle_text(c, ADMIN, "Dijamin PASTI RANKING 1!", ud)
            bad = await ui.handle_callback(c, ADMIN, bad_rows[0][0][1], ud)               # ditolak klaim
            await ui.handle_callback(c, ADMIN, edit_btn, ud)
            preview, rows = await ui.handle_text(c, ADMIN, mine, ud)
            done = await ui.handle_callback(c, ADMIN, rows[0][0][1], ud)
            replay = await ui.handle_callback(c, ADMIN, rows[0][0][1], ud)               # tombol ditekan lagi
            return prompt, bad, preview, done, replay
        finally:
            await c.aclose()
    prompt, bad, preview, done, replay = _run(go())
    assert "Menunggu balasan Edit" in prompt and "klaim terlarang" in bad[0]
    assert mine in preview and "diedit manusia" in done[0] and "tidak ditemukan" in replay[0]

    rows = db.execute("SELECT id, status, edited_by_human, supersedes_approval_id, payload_json->>'text', "
                      "decided_via FROM approvals ORDER BY id").fetchall()
    assert rows[0][1] == "SUPERSEDED"
    new = rows[1]
    assert new[1:] == ("APPROVED", True, aid, mine, "telegram")
    assert worker.tick(ctx)["decisions"] == [(new[0], "SCHEDULED")]
    assert db.execute("SELECT caption, status FROM content_items").fetchone() == (mine, "SCHEDULED")
    a = db.execute("SELECT hashes_json FROM audit_log WHERE action='approval_edit_approve'").fetchone()[0]
    assert a["supersedes"] == aid and a["old_hash"] != a["new_hash"]


def test_revise_and_edit_survive_bot_restart(env, db):
    """Bug 2026-12-15: state revisi/edit di memori hilang saat redeploy. Kini konteks dibawa pesan reply/pratinjau."""
    pub = ListPublisher()
    ctx = make_ctx(env, FakeLLM(analis=[ANALYSIS, ANALYSIS], penulis=[DRAFT, DRAFT2, DRAFT], qa=[OK, OK, OK]), pub,
                   knowledge="K", hmac_key=KEY.encode())
    db.execute("INSERT INTO briefs (brand_id, goal, source) SELECT id, 'brief uji restart', 'web' FROM brands")
    worker.tick(ctx)
    aid = pub.events[-1]["approval_id"]
    h = db.execute("SELECT payload_hash FROM approvals WHERE id=%s", (aid,)).fetchone()[0][:16]

    async def revise_after_restart():
        c = _client()
        try:
            assert ui.needs_prompt(f"apv|{aid}|rev|{h}") == ("rev", aid, h)
            prompt = ui.prompt_message("rev", aid, h)                    # dikirim bot lama (ForceReply)
            return await ui.handle_text(c, ADMIN, "lebih singkat", {}, reply_to_text=prompt)   # bot BARU, memori kosong
        finally:
            await c.aclose()
    assert "dikirim" in _run(revise_after_restart())[0]
    assert db.execute("SELECT status, note FROM approvals WHERE id=%s", (aid,)).fetchone() == ("REVISION", "lebih singkat")
    worker.tick(ctx)
    new = pub.events[-1]["approval_id"]
    h2 = db.execute("SELECT payload_hash FROM approvals WHERE id=%s", (new,)).fetchone()[0][:16]
    mine = "Caption final dari Matt #umkm"

    async def edit_after_restart():
        c = _client()
        try:
            preview, rows = await ui.handle_text(c, ADMIN, mine, {}, reply_to_text=ui.prompt_message("edit", new, h2))
            # restart lagi sebelum tombol "Kirim teks ini" ditekan → teks diambil dari pesan pratinjau
            return await ui.handle_callback(c, ADMIN, rows[0][0][1], {}, message_text=preview)
        finally:
            await c.aclose()
    done = _run(edit_after_restart())
    assert "diedit manusia" in done[0]
    assert db.execute("SELECT payload_json->>'text', status FROM approvals WHERE supersedes_approval_id=%s",
                      (new,)).fetchone() == (mine, "APPROVED")


def test_ref_and_preview_parsing():
    assert ui.parse_ref(ui.prompt_message("edit", 12, "a" * 16)) == ("edit", 12, "a" * 16)
    assert ui.parse_ref("teks biasa") is None and ui.parse_ref(None) is None
    pv = f"{ui.PREVIEW_HEAD}7:\n\nHalo\n\ndunia #x\n\n{ui.PREVIEW_TAIL}"
    assert ui.preview_body(pv, 7) == "Halo\n\ndunia #x"
    assert ui.preview_body(pv, 8) is None and ui.preview_body("palsu", 7) is None
