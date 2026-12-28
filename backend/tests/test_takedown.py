"""Batalkan posting terjadwal & hapus postingan terbit (migrasi 0013): api (Telegram + web) → worker → ig-gateway."""
import asyncio

import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.users import add_user
from app.engine import worker
from app.ig_gateway.graph import GraphError
from app.telegram_bot import takedown as tg
from test_ig_publish import KEY, FakeGraph, _scheduled_content, _worker_ctx, env, make_approval, run  # noqa: F401

SVC = "svc-token-test"
TG_APPROVER = 111  # seed: approver punya telegram_user_id 111
MEDIA = "18115317002387390"


class DelGraph(FakeGraph):
    def __init__(self, exc=None, **kw):
        super().__init__(**kw)
        self.del_exc = exc

    def delete_media(self, media_id):
        self.calls.append(("delete", media_id))
        if self.del_exc:
            exc, self.del_exc = self.del_exc, None
            raise exc
        return True


@pytest.fixture()
def api(env, pg_cluster, monkeypatch):
    monkeypatch.setenv("API_SERVICE_TOKEN", SVC)
    monkeypatch.setenv("PAYLOAD_HMAC_KEY", KEY.decode())
    monkeypatch.setenv("JWT_SIGNING_KEY", "j" * 40)
    monkeypatch.setenv("API_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    return TestClient(api_main.app)


def published(env, media=MEDIA):
    """Konten buatan sistem yang sudah terbit (approval publish_post APPROVED + content PUBLISHED)."""
    aid = make_approval(env)
    cid = _scheduled_content(env, aid)
    env["db"].execute("UPDATE content_items SET status='PUBLISHED', ig_media_id=%s WHERE id=%s", (media, cid))
    return cid


def svc():
    return {"Authorization": f"Bearer {SVC}"}


def tg_delete(api, cid, uid=TG_APPROVER):
    return api.post(f"/internal/telegram/content/{cid}/delete", json={"telegram_user_id": uid}, headers=svc())


def status(env, cid):
    return env["db"].execute("SELECT status FROM content_items WHERE id=%s", (cid,)).fetchone()[0]


# ------------------------------------------------------------------ guard DB
def test_api_role_can_only_cancel_scheduled(env):
    aid = make_approval(env)
    cid = _scheduled_content(env, aid)
    a = env["as_role"]("app_api")
    with pytest.raises(Exception, match="api hanya boleh membatalkan"):
        a.execute("UPDATE content_items SET status='PUBLISHED' WHERE id=%s", (cid,))
    a.execute("UPDATE content_items SET status='CANCELLED' WHERE id=%s", (cid,))
    with pytest.raises(Exception):  # kolom lain tidak di-GRANT
        a.execute("UPDATE content_items SET caption='x' WHERE id=%s", (cid,))
    assert status(env, cid) == "CANCELLED"


# ------------------------------------------------------------------ batal
def test_cancel_scheduled_via_telegram_and_worker_skips(api, env):
    aid = make_approval(env)
    cid = _scheduled_content(env, aid)
    v = api.get("/internal/telegram/content", params={"ref": f"#{cid}", "telegram_user_id": TG_APPROVER},
                headers=svc()).json()
    assert v["allowed"] == "cancel" and v["status"] == "SCHEDULED"
    r = api.post(f"/internal/telegram/content/{cid}/cancel", json={"telegram_user_id": TG_APPROVER}, headers=svc())
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    worker._publish_last_try.clear()
    g = DelGraph()
    assert worker.scheduled_publish(_worker_ctx(env), call_iggw=lambda a: run(env, a, g), now=1000.0) == []
    assert g.count("publish") == 0
    audit = env["db"].execute("SELECT actor, hashes_json FROM audit_log WHERE action='content_cancel'").fetchone()
    assert audit[0] == f"user:{env['seed']['approver']}" and audit[1] == {"via": "telegram"}
    # kedua kali → bukan terjadwal lagi
    r = api.post(f"/internal/telegram/content/{cid}/cancel", json={"telegram_user_id": TG_APPROVER}, headers=svc())
    assert r.status_code == 409 and r.json()["detail"]["error"] == "NOT_CANCELLABLE"


def test_cancel_loses_race_against_publishing(api, env):
    aid = make_approval(env)
    cid = _scheduled_content(env, aid)
    env["db"].execute("UPDATE content_items SET status='PUBLISHING' WHERE id=%s", (cid,))
    r = api.post(f"/internal/telegram/content/{cid}/cancel", json={"telegram_user_id": TG_APPROVER}, headers=svc())
    assert r.status_code == 409 and r.json()["detail"]["status"] == "PUBLISHING"


# ------------------------------------------------------------------ hapus
def test_delete_end_to_end(api, env):
    cid = published(env)
    v = api.get("/internal/telegram/content", params={"ref": MEDIA, "telegram_user_id": TG_APPROVER},
                headers=svc()).json()
    assert v["id"] == cid and v["allowed"] == "delete"
    r = tg_delete(api, cid)
    assert r.status_code == 200 and r.json()["status"] == "DELETING" and r.json()["allowed"] is None
    aid = r.json()["approval_id"]
    row = env["db"].execute("SELECT status, decided_via, telegram_user_id, payload_json->>'action', "
                            "payload_json->>'ig_media_id' FROM approvals WHERE id=%s", (aid,)).fetchone()
    assert row == ("APPROVED", "telegram", TG_APPROVER, "delete_media", MEDIA)
    assert tg_delete(api, cid).json()["detail"]["error"] == "ALREADY_DELETING"

    worker._delete_last_try.clear()
    ctx, g = _worker_ctx(env), DelGraph()
    out = worker.delete_requests(ctx, call_iggw=lambda a: run(env, a, g), now=1000.0)
    assert out == [(cid, "DELETED")] and g.calls == [("delete", MEDIA)]
    assert status(env, cid) == "DELETED"
    assert ctx.publisher.events[-1] == {"kind": "content_deleted", "audience": "approver", "content_id": cid}
    # tidak dijalankan dua kali
    assert worker.delete_requests(ctx, call_iggw=lambda a: run(env, a, g), now=5000.0) == []
    assert g.count("delete") == 1
    assert env["db"].execute("SELECT count(*) FROM audit_log WHERE action='media_deleted'").fetchone()[0] == 1


def test_delete_failure_restores_published_and_can_retry(api, env):
    cid = published(env)
    tg_delete(api, cid)
    worker._delete_last_try.clear()
    ctx = _worker_ctx(env)
    g = DelGraph(exc=GraphError(400, "Unsupported delete request", 100))
    assert worker.delete_requests(ctx, call_iggw=lambda a: run(env, a, g), now=1000.0) == [(cid, "FAILED")]
    assert status(env, cid) == "PUBLISHED"  # postingan masih ada di Instagram
    ev = ctx.publisher.events[-1]
    assert ev["kind"] == "delete_failed" and "instagram_manage_contents" in ev["reason"]
    # boleh diulang (mis. setelah izin ditambahkan)
    assert tg_delete(api, cid).status_code == 200
    worker._delete_last_try.clear()
    assert worker.delete_requests(ctx, call_iggw=lambda a: run(env, a, DelGraph()), now=2000.0) == [(cid, "DELETED")]


def test_delete_token_invalid_and_network_retry(api, env):
    cid = published(env)
    tg_delete(api, cid)
    worker._delete_last_try.clear()
    ctx = _worker_ctx(env)
    import httpx
    g = DelGraph(exc=httpx.ConnectTimeout("t"))
    assert worker.delete_requests(ctx, call_iggw=lambda a: run(env, a, g), now=1000.0) == [(cid, "PENDING_SEND")]
    assert status(env, cid) == "DELETING"
    assert worker.delete_requests(ctx, call_iggw=lambda a: run(env, a, g), now=1010.0) == []  # jeda retry
    assert worker.delete_requests(ctx, call_iggw=lambda a: run(env, a, g), now=1100.0) == [(cid, "DELETED")]


def test_stuck_deleting_restored_when_request_expires(api, env):
    cid = published(env)
    aid = tg_delete(api, cid).json()["approval_id"]
    env["db"].execute("UPDATE content_items SET status='DELETING' WHERE id=%s", (cid,))
    env["db"].execute("SET session_replication_role = replica")
    env["db"].execute("UPDATE approvals SET expires_at = now() - interval '1 minute' WHERE id=%s", (aid,))
    env["db"].execute("SET session_replication_role = origin")
    worker._delete_last_try.clear()
    assert worker.delete_requests(_worker_ctx(env), call_iggw=lambda a: run(env, a, DelGraph()), now=1.0) == []
    assert status(env, cid) == "PUBLISHED"


def test_only_system_content_and_states(api, env):
    r = api.get("/internal/telegram/content", params={"ref": "17999999999999999", "telegram_user_id": TG_APPROVER},
                headers=svc())
    assert r.status_code == 404 and r.json()["detail"]["error"] == "NOT_SYSTEM_CONTENT"
    r = api.get("/internal/telegram/content", params={"ref": "abc", "telegram_user_id": TG_APPROVER}, headers=svc())
    assert r.json()["detail"]["error"] == "BAD_REF"
    aid = make_approval(env)
    cid = _scheduled_content(env, aid)
    assert tg_delete(api, cid).json()["detail"]["error"] == "NOT_DELETABLE"  # belum terbit


def test_roles(api, env, as_role):
    cid = published(env)
    env["db"].execute("UPDATE users SET telegram_user_id = 222 WHERE email = 'viewer@ara.id'")
    r = tg_delete(api, cid, uid=222)
    assert r.status_code == 403
    r = tg_delete(api, cid, uid=999)
    assert r.status_code == 403 and r.json()["detail"]["error"] == "NOT_REGISTERED"
    # web: viewer ditolak, approver boleh
    tok = {}
    for role in ("viewer", "approver"):
        _, pw = add_user(as_role("app_api"), name=f"W {role}", email=f"{role}@w.id", role=role, telegram_id=None)
        tok[role] = api.post("/v1/auth/login", json={"email": f"{role}@w.id", "password": pw}).json()["access_token"]
    assert api.post(f"/v1/content/{cid}/delete", headers={"Authorization": f"Bearer {tok['viewer']}"}).status_code == 403
    r = api.post(f"/v1/content/{cid}/delete", headers={"Authorization": f"Bearer {tok['approver']}"})
    assert r.status_code == 200 and r.json()["status"] == "DELETING"
    assert env["db"].execute("SELECT decided_via FROM approvals WHERE id=%s",
                             (r.json()["approval_id"],)).fetchone()[0] == "web"


def test_knowledge_sync_does_not_stale_delete_request(api, env, tmp_path):
    from app.engine.knowledge import sync
    cid = published(env)
    aid = tg_delete(api, cid).json()["approval_id"]
    kdir = tmp_path / "kb"
    kdir.mkdir()
    (kdir / "01.md").write_text("# Knowledge baru\nisi berubah", encoding="utf-8")
    out = sync(env["as_role"]("app_worker"), directory=kdir)   # perubahan material
    assert out["change_class"] == "material"
    assert env["db"].execute("SELECT status FROM approvals WHERE id=%s", (aid,)).fetchone()[0] == "APPROVED"


# ------------------------------------------------------------------ bot (fungsi murni)
class FakeApi:
    def __init__(self, view=None, exc=None):
        self.view, self.exc, self.calls = view, exc, []

    async def content(self, uid, ref):
        if self.exc:
            raise self.exc
        return self.view

    async def content_cancel(self, uid, cid):
        self.calls.append(("cancel", cid))
        return {}

    async def content_delete(self, uid, cid):
        self.calls.append(("delete", cid))
        return {}


def test_bot_flow():
    from app.telegram_bot.main import ApiError
    view = {"id": 7, "status": "PUBLISHED", "caption": "Halo", "ig_media_id": MEDIA, "allowed": "delete"}
    text, rows = asyncio.run(tg.handle_command(FakeApi(view), 1, ["7"]))
    assert "Hapus PERMANEN" in text and rows[0][0] == ("🗑 Ya, hapus dari Instagram", "cnt|7|delete")
    text, rows = asyncio.run(tg.handle_command(FakeApi({**view, "status": "SCHEDULED", "allowed": "cancel"}), 1, ["7"]))
    assert "Batalkan posting" in text and rows[0][0][1] == "cnt|7|cancel"
    assert asyncio.run(tg.handle_command(FakeApi(view), 1, []))[0] == tg.USAGE
    text, _ = asyncio.run(tg.handle_command(FakeApi(exc=ApiError(404, "NOT_SYSTEM_CONTENT")), 1, [MEDIA]))
    assert "manual" in text
    fa = FakeApi()
    assert "diterima" in asyncio.run(tg.handle_callback(fa, 1, "cnt|7|delete"))[0] and fa.calls == [("delete", 7)]
    assert "dibatalkan" in asyncio.run(tg.handle_callback(fa, 1, "cnt|7|cancel"))[0]
    assert "tidak ada yang diubah" in asyncio.run(tg.handle_callback(fa, 1, "cnt|7|x"))[0]
    assert asyncio.run(tg.handle_callback(fa, 1, "cnt|abc|delete"))[0] == "Tombol tidak dikenal."


def test_notifications_format():
    from app.telegram_bot.notifications import format_notification
    assert "dihapus dari Instagram" in format_notification({"kind": "content_deleted", "content_id": 3})
    assert "GAGAL dihapus" in format_notification({"kind": "delete_failed", "content_id": 3, "reason": "x"})
