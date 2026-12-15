"""/status untuk monitor eksternal."""
import fakeredis
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.status import collect


class R:
    def __init__(self, code):
        self.status_code = code


def test_all_ok(pg_cluster):
    dsn = f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api"
    r = fakeredis.FakeRedis()
    r.set("heartbeat:worker", "1000")
    r.set("heartbeat:telegram-bot", "1000")
    out = collect(dsn, "http://cg:8100", None, http_get=lambda u: R(200), redis_client=r, now=1100)
    assert out["status"] == "ok" and set(out["checks"]) == {"database", "cost_gateway", "worker", "telegram_bot"}


def test_failures_reported_without_details(pg_cluster):
    r = fakeredis.FakeRedis()
    r.set("heartbeat:worker", "1000")                                    # bot tidak ada heartbeat
    out = collect("host=127.0.0.1 port=1 dbname=x user=x", "http://cg:8100", None,
                  http_get=lambda u: R(500), redis_client=r, now=1000 + 601)
    c = out["checks"]
    assert out["status"] == "degraded"
    assert c["database"].startswith("gagal") and "port" not in c["database"]
    assert c["cost_gateway"] == "gagal (HTTP 500)"
    assert c["worker"] == "gagal (heartbeat 601 dtk lalu)" and "tidak ada heartbeat" in c["telegram_bot"]


def test_status_endpoint_is_public_and_503_when_degraded(monkeypatch):
    monkeypatch.setenv("API_DATABASE_URL", "host=127.0.0.1 port=1 dbname=x user=x")
    monkeypatch.delenv("COSTGW_URL", raising=False)
    monkeypatch.delenv("API_REDIS_URL", raising=False)
    r = TestClient(api_main.app).get("/status", headers={"host": "x.up.railway.app", "x-forwarded-for": "1.1.1.1"})
    assert r.status_code == 503 and r.json()["status"] == "degraded"
