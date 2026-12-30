"""Tes mesin publish Instagram (§4.4) dengan Graph API palsu — tanpa jaringan, tanpa Meta App."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from ara_common import payload_hash
from app.core.media import DirMediaStore
from app.ig_gateway.graph import GraphClient, GraphError
from app.ig_gateway.publish import MAX_ATTEMPTS, publish_approval
from app.ig_gateway.tokens import save_token

KEY = b"test-hmac-key"
FK = Fernet.generate_key().decode()
IG_USER = "17841400000000001"
PNG = b"\x89PNG\r\n\x1a\n"


class PresignStore(DirMediaStore):
    def presign_get(self, key: str, expires: int) -> str:
        return f"https://bucket.example/{key}?exp={expires}"


class FakeGraph:
    """Meniru Instagram Graph API; mencatat panggilan agar dobel-publish terdeteksi."""

    def __init__(self, *, quota=(0, 100), statuses=None, publish_exc=None, create_exc=None):
        self.quota, self.statuses = quota, list(statuses or ["FINISHED"])
        self.publish_exc, self.create_exc = publish_exc, create_exc
        self.calls: list[tuple] = []
        self.n = 0

    def publishing_quota(self, ig_user_id):
        self.calls.append(("quota", ig_user_id))
        return self.quota

    def create_image_container(self, ig_user_id, image_url, caption, carousel_item=False):
        if self.create_exc:
            raise self.create_exc
        self.n += 1
        self.calls.append(("image", image_url, caption, carousel_item))
        return f"c{self.n}"

    def create_carousel_container(self, ig_user_id, children, caption):
        self.n += 1
        self.calls.append(("carousel", tuple(children), caption))
        return f"car{self.n}"

    def container_status(self, cid):
        self.calls.append(("status", cid))
        return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]

    def publish(self, ig_user_id, cid):
        self.calls.append(("publish", cid))
        if self.publish_exc:
            exc, self.publish_exc = self.publish_exc, None
            raise exc
        return "media-999"

    def count(self, kind):
        return sum(1 for c in self.calls if c[0] == kind)


@pytest.fixture()
def env(seed, as_role, db, tmp_path, monkeypatch):
    monkeypatch.setenv("IG_FERNET_KEYS", FK)
    ig = as_role("app_iggw")
    save_token(ig, seed["ig"], "IGAA-tok", datetime.now(timezone.utc) + timedelta(days=30))
    store = PresignStore(tmp_path)
    return {"ig": ig, "store": store, "seed": seed, "as_role": as_role, "db": db}


def make_approval(env, *, n_images=1, kv=1, ig_user=IG_USER, keys=None, approve=True):
    keys = keys if keys is not None else [env["store"].put_bytes(PNG + bytes([i]) * 8) for i in range(n_images)]
    payload = {"action": "publish_post", "ig_account_id": ig_user, "format": "feed",
               "text": "Caption ARA #aratech", "asset_keys": keys, "target": None}
    w = env["as_role"]("app_worker")
    aid = w.execute("INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, knowledge_version, "
                    "status, expires_at) VALUES ('content', 1, %s, %s, %s, 'PENDING', now() + interval '1 day') "
                    "RETURNING id", (json.dumps(payload), payload_hash(payload, KEY), kv)).fetchone()[0]
    if approve:
        env["as_role"]("app_api").execute("UPDATE approvals SET status='APPROVED', decided_by=%s WHERE id=%s",
                                          (env["seed"]["approver"], aid))
    return aid


def run(env, aid, graph):
    return publish_approval(env["ig"], aid, media=env["store"], hmac_key=KEY, graph_factory=lambda tok, **kw: graph)


def job(env, aid):
    return env["db"].execute("SELECT send_state, container_id, ig_object_id, attempts, last_error FROM publish_jobs "
                             "WHERE approval_id=%s", (aid,)).fetchone()


# ---------------------------------------------------------------- jalur sukses
def test_single_image_published_once(env):
    aid, g = make_approval(env), FakeGraph()
    assert run(env, aid, g) == {"state": "PUBLISHED", "ig_media_id": "media-999"}
    img = [c for c in g.calls if c[0] == "image"][0]
    assert img[1].startswith("https://bucket.example/media/") and img[2] == "Caption ARA #aratech"
    assert job(env, aid)[0] == "PUBLISHED" and job(env, aid)[2] == "media-999"
    # replay: approval yang sama tidak dieksekusi ulang
    assert run(env, aid, g)["state"] == "PUBLISHED"
    assert g.count("publish") == 1
    audit = env["db"].execute("SELECT action, hashes_json FROM audit_log WHERE action='published'").fetchone()
    assert "Caption" not in json.dumps(audit[1])  # audit hanya ID & hash


def test_carousel_children_then_parent(env):
    aid, g = make_approval(env, n_images=3), FakeGraph()
    assert run(env, aid, g)["state"] == "PUBLISHED"
    imgs = [c for c in g.calls if c[0] == "image"]
    assert len(imgs) == 3 and all(c[3] and c[2] is None for c in imgs)  # caption hanya di parent
    car = [c for c in g.calls if c[0] == "carousel"][0]
    assert car[1] == ("c1", "c2", "c3") and car[2] == "Caption ARA #aratech"


# ---------------------------------------------------------------- pemeriksaan sebelum menyentuh Instagram
def test_not_approved_rejected_by_db(env):
    aid = make_approval(env, approve=False)
    assert run(env, aid, FakeGraph())["state"] == "REJECTED"
    assert job(env, aid) is None


def test_tampered_payload_fails(env):
    aid, g = make_approval(env), FakeGraph()
    db = env["db"]
    db.execute("SET session_replication_role = replica")  # simulasi penyerang yang lolos trigger
    db.execute("UPDATE approvals SET payload_json = jsonb_set(payload_json, '{text}', '\"Diskon 90%%!\"') WHERE id=%s",
               (aid,))
    db.execute("SET session_replication_role = origin")
    assert run(env, aid, g) == {"state": "FAILED", "error": "HASH_MISMATCH"}
    assert g.calls == []


def test_knowledge_stale_fails(env):
    env["db"].execute("INSERT INTO knowledge_versions (version, change_class) VALUES (2,'material')")
    aid, g = make_approval(env, kv=1), FakeGraph()
    assert run(env, aid, g)["error"] == "KNOWLEDGE_STALE" and g.calls == []


def test_minor_knowledge_change_does_not_block(env):
    env["db"].execute("INSERT INTO knowledge_versions (version, change_class) VALUES (2,'minor')")
    assert run(env, make_approval(env, kv=1), FakeGraph())["state"] == "PUBLISHED"


def test_asset_swapped_after_approval_fails(env):
    aid, g = make_approval(env), FakeGraph()
    key = env["db"].execute("SELECT payload_json->'asset_keys'->>0 FROM approvals WHERE id=%s", (aid,)).fetchone()[0]
    (env["store"].root / key).write_bytes(PNG + b"gambar-lain")
    assert run(env, aid, g)["error"] == "ASSET_MISMATCH" and g.calls == []


def test_no_image_and_unknown_account(env):
    assert run(env, make_approval(env, keys=[]), FakeGraph())["error"] == "NO_IMAGE"
    assert run(env, make_approval(env, ig_user="999"), FakeGraph())["error"] == "NO_IG_ACCOUNT"


def test_missing_token_fails(env):
    env["db"].execute("UPDATE ig_tokens SET revoked_at = now()")
    assert run(env, make_approval(env), FakeGraph())["error"] == "TOKEN_INVALID"


# ---------------------------------------------------------------- kuota, container lambat, retry
def test_quota_full_waits_then_publishes(env):
    aid = make_approval(env)
    assert run(env, aid, FakeGraph(quota=(100, 100))) == {"state": "QUOTA_WAIT"}
    assert job(env, aid)[0] == "QUOTA_WAIT"
    assert run(env, aid, FakeGraph())["state"] == "PUBLISHED"


def test_container_in_progress_resumes_without_new_container(env):
    aid = make_approval(env)
    g = FakeGraph(statuses=["IN_PROGRESS"])
    assert run(env, aid, g)["state"] == "CONTAINER_CREATED"
    assert job(env, aid)[:2] == ("CONTAINER_CREATED", "c1")
    g2 = FakeGraph(statuses=["FINISHED"])
    assert run(env, aid, g2)["state"] == "PUBLISHED"
    assert g2.count("image") == 0 and g2.count("quota") == 0  # container lama dipakai


def test_timeout_on_publish_never_double_posts(env):
    aid = make_approval(env)
    g = FakeGraph(publish_exc=httpx.ReadTimeout("timeout"))
    assert run(env, aid, g)["state"] == "RETRY"
    # ternyata Instagram sudah memposting: status container = PUBLISHED → selesai tanpa publish ulang
    g2 = FakeGraph(statuses=["PUBLISHED"])
    assert run(env, aid, g2)["state"] == "PUBLISHED"
    assert g2.count("publish") == 0 and job(env, aid)[0] == "PUBLISHED"


def test_expired_container_recreated(env):
    aid = make_approval(env)
    run(env, aid, FakeGraph(statuses=["IN_PROGRESS"]))
    g = FakeGraph(statuses=["EXPIRED", "FINISHED"])
    assert run(env, aid, g)["state"] == "PUBLISHED"
    assert g.count("image") == 1


def test_token_revoked_by_meta_fails_fast(env):
    aid = make_approval(env)
    out = run(env, aid, FakeGraph(create_exc=GraphError(400, "Invalid OAuth access token", 190)))
    assert out["error"] == "TOKEN_INVALID" and job(env, aid)[0] == "FAILED"


def test_graph_errors_retry_then_fail(env):
    aid = make_approval(env)
    g = FakeGraph(create_exc=GraphError(500, "temporary", 2))
    results = [run(env, aid, g)["state"] for _ in range(MAX_ATTEMPTS)]
    assert results[:-1] == ["RETRY"] * (MAX_ATTEMPTS - 1) and results[-1] == "FAILED"
    assert job(env, aid)[0] == "FAILED"


# ---------------------------------------------------------------- GraphClient (HTTP palsu)
def test_graph_client_requests_and_errors():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, dict(req.url.params)))
        if req.url.path.endswith("/content_publishing_limit"):
            return httpx.Response(200, json={"data": [{"quota_usage": 3, "config": {"quota_total": 50}}]})
        if req.url.path.endswith("/media_publish"):
            return httpx.Response(400, json={"error": {"message": "Invalid token", "code": 190}})
        if req.method == "POST":
            return httpx.Response(200, json={"id": "cont-1"})
        return httpx.Response(200, json={"status_code": "FINISHED"})

    g = GraphClient("tok", http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert g.publishing_quota(IG_USER) == (3, 50)
    assert g.create_image_container(IG_USER, "https://x/img.png", "cap") == "cont-1"
    assert seen[-1][2]["caption"] == "cap" and seen[-1][2]["access_token"] == "tok"
    assert g.container_status("cont-1") == "FINISHED"
    with pytest.raises(GraphError) as e:
        g.publish(IG_USER, "cont-1")
    assert e.value.token_invalid


# ---------------------------------------------------------------- endpoint internal ig-gateway
def test_internal_endpoint_requires_service_token(monkeypatch):
    import app.ig_gateway.main as m
    monkeypatch.setattr(m, "get_secret", lambda name: "svc-token")
    c = TestClient(m.app)
    assert c.post("/internal/publish", json={"approval_id": 1}).status_code == 401
    assert c.post("/internal/publish", json={"approval_id": 1},
                  headers={"Authorization": "Bearer salah"}).status_code == 401
    assert c.get("/health").json() == {"status": "ok"}
    assert c.get("/docs").status_code == 404


# ---------------------------------------------------------------- worker: SCHEDULED → publish → PUBLISHED + notifikasi
def _scheduled_content(env, aid, scheduled="now() - interval '1 minute'"):
    db = env["db"]
    brief = db.execute("INSERT INTO briefs (brand_id, goal, source) VALUES (%s, 'x', 'telegram') RETURNING id",
                       (env["seed"]["brand"],)).fetchone()[0]
    cid = db.execute(f"INSERT INTO content_items (brief_id, format, status, scheduled_at) "
                     f"VALUES (%s, 'feed', 'SCHEDULED', {scheduled}) RETURNING id", (brief,)).fetchone()[0]
    db.execute("SET session_replication_role = replica")
    db.execute("UPDATE approvals SET subject_id = %s WHERE id = %s", (cid, aid))
    db.execute("SET session_replication_role = origin")
    return cid


def _worker_ctx(env):
    from types import SimpleNamespace
    from app.core.notify import ListPublisher
    return SimpleNamespace(conn=env["as_role"]("app_worker"), publisher=ListPublisher())


def test_worker_publishes_due_content_and_notifies(env):
    from app.engine import worker
    worker._publish_last_try.clear()
    aid = make_approval(env)
    cid = _scheduled_content(env, aid)
    ctx, g = _worker_ctx(env), FakeGraph()
    out = worker.scheduled_publish(ctx, call_iggw=lambda a: run(env, a, g), now=1000.0)
    assert out == [(cid, "PUBLISHED")]
    assert env["db"].execute("SELECT status, ig_media_id FROM content_items WHERE id=%s", (cid,)).fetchone() == \
        ("PUBLISHED", "media-999")
    ev = ctx.publisher.events[-1]
    assert ev["kind"] == "content_published" and ev["content_id"] == cid
    # tick berikutnya: tidak ada yang dipublish lagi
    assert worker.scheduled_publish(ctx, call_iggw=lambda a: run(env, a, g), now=2000.0) == []
    assert g.count("publish") == 1


def test_worker_waits_for_schedule_and_reports_failure(env):
    from app.engine import worker
    from app.telegram_bot.notifications import format_notification
    worker._publish_last_try.clear()
    aid = make_approval(env, keys=[])
    cid = _scheduled_content(env, aid, scheduled="now() + interval '1 hour'")
    ctx = _worker_ctx(env)
    call = lambda a: run(env, a, FakeGraph())  # noqa: E731
    assert worker.scheduled_publish(ctx, call_iggw=call, now=1000.0) == []  # belum waktunya
    env["db"].execute("UPDATE content_items SET scheduled_at = now() WHERE id=%s", (cid,))
    assert worker.scheduled_publish(ctx, call_iggw=call, now=1000.0) == [(cid, "FAILED")]
    assert env["db"].execute("SELECT status FROM content_items WHERE id=%s", (cid,)).fetchone()[0] == "PUBLISH_FAILED"
    text = format_notification(ctx.publisher.events[-1])
    assert "GAGAL diposting" in text and "NO_IMAGE" in text


def test_worker_disabled_without_gateway_url(env, monkeypatch):
    from app.engine import worker
    monkeypatch.delenv("IG_GATEWAY_URL", raising=False)
    assert worker.scheduled_publish(_worker_ctx(env)) == []


def test_worker_gateway_down_retries_later(env):
    from app.engine import worker
    worker._publish_last_try.clear()
    cid = _scheduled_content(env, make_approval(env))
    ctx = _worker_ctx(env)

    def down(a):
        raise httpx.ConnectError("down")
    assert worker.scheduled_publish(ctx, call_iggw=down, now=1000.0) == []
    assert worker.scheduled_publish(ctx, call_iggw=down, now=1010.0) == []  # jeda retry
    g = FakeGraph()
    assert worker.scheduled_publish(ctx, call_iggw=lambda a: run(env, a, g), now=1100.0) == [(cid, "PUBLISHED")]


def test_private_reply_sends_dm_to_commenter_once(env):
    """Komentar → DM (Private Reply): recipient = comment_id; tanpa kirim ulang otomatis."""
    payload = {"action": "private_reply", "ig_account_id": IG_USER, "target": {"comment_id": "c77"},
               "text": "Halo Kak, info lengkap kami kirim di sini ya.", "asset_keys": []}
    w = env["as_role"]("app_worker")
    aid = w.execute("INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, status, expires_at) "
                    "VALUES ('reply', 1, %s, %s, 'PENDING', now() + interval '1 day') RETURNING id",
                    (json.dumps(payload), payload_hash(payload, KEY))).fetchone()[0]
    env["as_role"]("app_api").execute("UPDATE approvals SET status='APPROVED', decided_by=%s WHERE id=%s",
                                      (env["seed"]["approver"], aid))

    class G(FakeGraph):
        def private_reply(self, ig_user_id, comment_id, text):
            self.calls.append(("private_reply", ig_user_id, comment_id, text))
            return "mid-1"
    g = G()
    assert run(env, aid, g) == {"state": "SENT", "ig_message_id": "mid-1"}
    assert g.calls == [("private_reply", IG_USER, "c77", payload["text"])]
    assert run(env, aid, g)["state"] == "SENT" and len(g.calls) == 1   # tidak dikirim dua kali


def test_fake_media_never_published(env):
    aid = make_approval(env)
    key = env["db"].execute("SELECT payload_json->'asset_keys'->>0 FROM approvals WHERE id=%s", (aid,)).fetchone()[0]
    env["db"].execute("INSERT INTO media_jobs (kind, provider, model, status, prompt_hash, result_keys) "
                      "VALUES ('image','fake','fake-image','SUCCEEDED','h',%s)", ([key],))
    g = FakeGraph()
    out = run(env, aid, g)
    assert out == {"state": "FAILED", "error": "FAKE_ASSET"} and g.calls == []


class ReelGraph(FakeGraph):
    def create_reel_container(self, ig_user_id, video_url, caption):
        self.calls.append(("reel", video_url, caption))
        return "reel1"


def _reel_approval(env, data):
    key = env["store"].put_bytes(data)
    payload = {"action": "publish_post", "ig_account_id": IG_USER, "format": "reel", "text": "Reels ARA",
               "asset_keys": [key], "target": None}
    w = env["as_role"]("app_worker")
    aid = w.execute("INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, knowledge_version, "
                    "status, expires_at) VALUES ('content', 1, %s, %s, 1, 'PENDING', now() + interval '1 day') "
                    "RETURNING id", (json.dumps(payload), payload_hash(payload, KEY))).fetchone()[0]
    env["as_role"]("app_api").execute("UPDATE approvals SET status='APPROVED', decided_by=%s WHERE id=%s",
                                      (env["seed"]["approver"], aid))
    return aid, key


def test_reel_published_with_reels_container(env):
    aid, key = _reel_approval(env, b"\x00\x00\x00\x18ftypmp42" + b"REAL-VIDEO-BYTES")
    g = ReelGraph(statuses=["IN_PROGRESS", "FINISHED"])
    assert run(env, aid, g)["state"] == "CONTAINER_CREATED"        # Reels butuh waktu diproses Instagram
    out = run(env, aid, g)
    assert out == {"state": "PUBLISHED", "ig_media_id": "media-999"}
    assert ("reel", f"https://bucket.example/{key}?exp=7200", "Reels ARA") in g.calls and g.count("publish") == 1


def test_reel_requires_single_mp4(env):
    aid, _key = _reel_approval(env, PNG + b"x" * 8)
    out = run(env, aid, ReelGraph())
    assert out == {"state": "FAILED", "error": "BAD_REEL"}
