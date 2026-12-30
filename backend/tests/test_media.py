"""Media adapter cost-gateway (gambar & video) dengan provider palsu + kontrak HTTP BytePlus (MockTransport)."""
import base64
import json
from datetime import datetime
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

import app.cost_gateway.main as cg
from app.cost_gateway import media
from app.cost_gateway.cron import sweep_expired
from app.cost_gateway.money import JAKARTA, period_of

TOKEN = "svc-token-test"
H = {"Authorization": f"Bearer {TOKEN}"}
MARKUP = Decimal("0.03")


@pytest.fixture()
def env(db, as_role, pg_cluster, monkeypatch):
    monkeypatch.setenv("COSTGW_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("COSTGW_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_costgw")
    monkeypatch.setenv("MEDIA_PROVIDER", "fake")
    monkeypatch.setenv("FAKE_VIDEO_POLLS", "1")
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES (%s, 18420)", (datetime.now(JAKARTA).date(),))
    for svc, model, unit, basis, price in [("seedream", "fake-image", "image", "per_unit", "0.03"),
                                           ("seedance", "fake-video", "video_token", "per_1m", "2.50")]:
        db.execute("INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) "
                   "VALUES (%s,%s,%s,%s,%s, now() - interval '1 day')", (svc, model, unit, basis, price))
    for scope, rank, lim in [("total", 1, 1_800_000), ("image", 2, 200_000), ("video", 2, 1_000_000)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES (%s,%s,%s,%s)",
                   (scope, rank, period_of(), lim))
    return {"db": db, "c": as_role("app_costgw"), "api": TestClient(cg.app)}


def budget(env, scope):
    return env["db"].execute("SELECT spent_idr, reserved_idr FROM budgets WHERE scope=%s", (scope,)).fetchone()


# ------------------------------------------------------------------ gambar
def test_fake_image_reserve_settle_and_job(env):
    out = media.generate_image(env["c"], media.FakeImageProvider(), prompt="poster Corevo", fx_markup=MARKUP)
    png = base64.b64decode(out["images_b64"][0])
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and b"ara-fake-media" in png
    # $0.03 × 18420 × 1.03 = 569,1 → dibulatkan ke atas
    assert out["cost_idr"] == 570
    assert budget(env, "image") == (570, 0) and budget(env, "total") == (570, 0)
    ev = env["db"].execute("SELECT service, model, unit, quantity FROM usage_events").fetchone()
    assert ev == ("seedream", "fake-image", "image", 1)
    job = env["db"].execute("SELECT kind, provider, status, cost_idr FROM media_jobs").fetchone()
    assert job == ("image", "fake", "SUCCEEDED", 570)


def test_image_budget_exceeded(env):
    env["db"].execute("UPDATE budgets SET limit_idr = 100 WHERE scope = 'image'")
    with pytest.raises(Exception) as e:
        media.generate_image(env["c"], media.FakeImageProvider(), prompt="x" * 5, fx_markup=MARKUP)
    assert getattr(e.value, "scope", None) == "image"
    assert env["db"].execute("SELECT count(*) FROM media_jobs").fetchone()[0] == 0


def test_image_provider_failure_costs_nothing(env):
    class Broken(media.FakeImageProvider):
        def generate(self, prompt, size):
            raise media.BytePlusError("HTTP 400: prompt ditolak moderasi")
    with pytest.raises(media.MediaError):
        media.generate_image(env["c"], Broken(), prompt="xxxx", fx_markup=MARKUP)
    assert budget(env, "image") == (0, 0)
    assert env["db"].execute("SELECT status FROM media_jobs").fetchone()[0] == "FAILED"
    assert env["db"].execute("SELECT count(*) FROM usage_events").fetchone()[0] == 0


# ------------------------------------------------------------------ video
def test_fake_video_submit_poll_settles_once(env, monkeypatch):
    monkeypatch.setenv("FAKE_VIDEO_POLLS", "2")
    p = media.FakeVideoProvider()
    sub = media.submit_video(env["c"], p, prompt="presenter ARA", seconds=10, fx_markup=MARKUP)
    assert sub["status"] == "RUNNING" and sub["est_tokens"] == 216_000
    res = env["db"].execute("SELECT status, submit_state, provider_job_id FROM budget_reservations").fetchone()
    assert res[:2] == ("active", "SUBMITTED") and res[2] == sub["provider_job_id"]
    assert media.poll_video(env["c"], p, sub["job_id"])["status"] == "RUNNING"
    done = media.poll_video(env["c"], p, sub["job_id"])
    assert done["status"] == "SUCCEEDED" and media.FAKE_MP4_MARK in base64.b64decode(done["video_b64"])
    # 216.000 token × $2,5/1M = $0,54 → ×18420×1,03 = 10.245,2 → 10.246
    assert done["cost_idr"] == 10_246 and budget(env, "video") == (10_246, 0)
    again = media.poll_video(env["c"], p, sub["job_id"])     # tidak settle dua kali
    assert again["status"] == "SUCCEEDED" and budget(env, "video") == (10_246, 0)
    assert env["db"].execute("SELECT count(*) FROM usage_events").fetchone()[0] == 1


def test_video_failed_cancels_reservation(env):
    class Fails(media.FakeVideoProvider):
        def status(self, provider_job_id):
            return media.VideoStatus("failed", error="moderasi menolak")
    p = Fails()
    sub = media.submit_video(env["c"], p, prompt="xxxx", seconds=5, fx_markup=MARKUP)
    out = media.poll_video(env["c"], p, sub["job_id"])
    assert out["status"] == "FAILED" and "moderasi" in out["error"]
    assert budget(env, "video") == (0, 0)


def test_video_submit_unknown_is_not_retried_and_swept_at_estimate(env):
    class Timeout(media.FakeVideoProvider):
        def submit(self, *a, **k):
            raise media.MediaUnknown("timeout submit video")
    with pytest.raises(media.MediaUnknown):
        media.submit_video(env["c"], Timeout(), prompt="xxxx", seconds=4, fx_markup=MARKUP)
    job = env["db"].execute("SELECT status, provider_job_id FROM media_jobs").fetchone()
    assert job == ("UNKNOWN", None)
    assert env["db"].execute("SELECT status, submit_state FROM budget_reservations").fetchone() == ("active", "UNKNOWN")
    env["db"].execute("UPDATE budget_reservations SET expires_at = now() - interval '1 minute'")
    assert sweep_expired(env["c"]) == 1                     # ditutup dengan ESTIMASI, tidak gratis
    assert budget(env, "video")[0] > 0


def test_video_params_validated(env):
    with pytest.raises(ValueError):
        media.submit_video(env["c"], media.FakeVideoProvider(), prompt="xxxx", seconds=40, fx_markup=MARKUP)


# ------------------------------------------------------------------ HTTP
def test_http_endpoints(env, monkeypatch):
    api = env["api"]
    assert api.post("/v1/media/image", json={"prompt": "poster"}).status_code == 401
    r = api.post("/v1/media/image", json={"prompt": "poster", "size": "1080x1350"}, headers=H)
    assert r.status_code == 200 and r.json()["images_b64"] and r.json()["provider"] == "fake"
    r = api.post("/v1/media/image", json={"prompt": "poster", "size": "13x13"}, headers=H)
    assert r.status_code == 422 and r.json()["detail"]["error"] == "BAD_MEDIA_PARAMS"
    sub = api.post("/v1/media/video/submit", json={"prompt": "presenter", "seconds": 5}, headers=H).json()
    poll = api.post("/v1/media/video/poll", json={"job_id": sub["job_id"]}, headers=H).json()
    assert poll["status"] == "SUCCEEDED" and poll["video_b64"]
    assert api.post("/v1/media/video/poll", json={"job_id": 99999}, headers=H).status_code == 404
    monkeypatch.setenv("MEDIA_PROVIDER", "")
    r = api.post("/v1/media/image", json={"prompt": "poster"}, headers=H)
    assert r.status_code == 503 and r.json()["detail"]["error"] == "MEDIA_NOT_CONFIGURED"


def test_http_budget_exceeded_409(env):
    env["db"].execute("UPDATE budgets SET limit_idr = 1 WHERE scope = 'video'")
    r = env["api"].post("/v1/media/video/submit", json={"prompt": "presenter", "seconds": 5}, headers=H)
    assert r.status_code == 409 and r.json()["detail"]["error"] == "BUDGET_EXCEEDED"


# ------------------------------------------------------------------ kontrak HTTP BytePlus (tanpa jaringan)
def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_seedream_contract():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"], seen["body"] = str(req.url), json.loads(req.content)
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"PNGDATA").decode()}]},
                              headers={"x-request-id": "req-1"})
    p = media.SeedreamProvider("KEY", base_url="https://ark.test/api/v3", http=_client(handler))
    out = p.generate("poster", "1024x1024")
    assert out.images == [b"PNGDATA"] and out.provider_request_id == "req-1"
    assert seen["url"] == "https://ark.test/api/v3/images/generations" and seen["auth"] == "Bearer KEY"
    assert seen["body"]["prompt"] == "poster" and seen["body"]["watermark"] is False

    err = media.SeedreamProvider("KEY", base_url="https://ark.test", http=_client(
        lambda r: httpx.Response(400, json={"error": {"code": "InputTextSensitiveContentDetected", "message": "sensitif"}})))
    with pytest.raises(media.BytePlusError, match="sensitif"):
        err.generate("x", "1024x1024")


def test_seedance_contract_submit_status_and_timeout():
    def handler(req: httpx.Request):
        if req.method == "POST":
            body = json.loads(req.content)
            assert body["ratio"] == "9:16" and body["duration"] == 10 and body["generate_audio"] is True
            assert body["content"][0] == {"type": "text", "text": "presenter"}
            assert body["content"][1]["image_url"]["url"] == "data:image/png;base64,AAA"
            return httpx.Response(200, json={"id": "cgt-123"})
        return httpx.Response(200, json={"id": "cgt-123", "status": "succeeded",
                                         "content": {"video_url": "https://cdn.test/v.mp4"},
                                         "usage": {"completion_tokens": 216000}})
    p = media.SeedanceProvider("KEY", base_url="https://ark.test", http=_client(handler))
    assert p.submit("presenter", seconds=10, ratio="9:16", resolution="720p",
                    reference_images=["data:image/png;base64,AAA"]) == "cgt-123"
    st = p.status("cgt-123")
    assert (st.state, st.video_url, st.completion_tokens) == ("succeeded", "https://cdn.test/v.mp4", 216000)

    def timeout(req):
        raise httpx.ReadTimeout("t", request=req)
    with pytest.raises(media.MediaUnknown):
        media.SeedanceProvider("KEY", base_url="https://ark.test", http=_client(timeout)).submit(
            "x", seconds=5, ratio="9:16", resolution="720p", reference_images=[])


def test_video_tokens_formula():
    assert media.video_tokens(1) == 21_600 and media.video_tokens(30) == 648_000
    assert media.video_tokens(1, "720p", "16:9") == 21_600
