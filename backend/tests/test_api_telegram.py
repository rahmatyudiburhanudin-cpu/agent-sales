"""api internal untuk telegram-bot + logika perintah bot (/start, /cost) + CLI user."""
import asyncio
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.users import add_user, hash_password, verify_password
from app.cost_gateway.money import JAKARTA, period_of
from app.telegram_bot.formatting import format_cost, rupiah
from app.telegram_bot.main import ApiClient, reply_for

TOKEN = "api-svc-token-test"
TG_ADMIN = 6119971404


@pytest.fixture()
def api(db, pg_cluster, monkeypatch):
    monkeypatch.setenv("API_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("API_DATABASE_URL",
                       f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    return TestClient(api_main.app)


def _seed_cost(db):
    for scope, rank, limit in [("total", 1, 500_000), ("deepseek", 2, 300_000), ("lead_cap", 3, 100_000)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr, spent_idr) VALUES (%s,%s,%s,%s,%s)",
                   (scope, rank, period_of(), limit, 420_000 if scope == "total" else 1))
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES (%s, 18420)", (datetime.now(JAKARTA).date(),))
    db.execute("INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr, agent) "
               "VALUES ('deepseek','deepseek-v4-1-flash',0.000044,18420,0.03,1,'penulis')")
    db.execute("INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr, agent, created_at) "
               "VALUES ('claude','claude-haiku-5-5',0.5,18420,0.03,9500,'lead_classifier', now() - interval '40 days')")


def _hdr():
    return {"Authorization": f"Bearer {TOKEN}"}


def _admin(api_conn):
    return add_user(api_conn, name="Matt", email="Matt@Contoh.id", role="admin", telegram_id=TG_ADMIN)


# ------------------------------------------------------------------ api
def test_requires_service_token(api):
    assert api.get("/internal/telegram/me", params={"telegram_user_id": 1}).status_code == 401
    assert api.get("/internal/telegram/me", params={"telegram_user_id": 1},
                   headers={"Authorization": "Bearer salah"}).status_code == 401


def test_unregistered_is_403_and_audited(api, db):
    r = api.get("/internal/telegram/cost", params={"telegram_user_id": 999}, headers=_hdr())
    assert r.status_code == 403 and r.json()["detail"]["error"] == "NOT_REGISTERED"
    row = db.execute("SELECT actor, action, subject_id, hashes_json FROM audit_log").fetchone()
    assert row == ("telegram-bot", "telegram_denied", 999, {})


def test_inactive_user_rejected(api, db, as_role):
    _admin(as_role("app_api"))
    db.execute("UPDATE users SET active = false")
    r = api.get("/internal/telegram/me", params={"telegram_user_id": TG_ADMIN}, headers=_hdr())
    assert r.status_code == 403


def test_me_and_cost_for_registered(api, db, as_role):
    _admin(as_role("app_api"))
    _seed_cost(db)
    me = api.get("/internal/telegram/me", params={"telegram_user_id": TG_ADMIN}, headers=_hdr()).json()
    assert me["name"] == "Matt" and me["role"] == "admin"
    s = api.get("/internal/telegram/cost", params={"telegram_user_id": TG_ADMIN}, headers=_hdr()).json()
    assert s["period"] == period_of()
    assert [b["scope"] for b in s["budgets"]] == ["total", "deepseek", "lead_cap"]
    # event 40 hari lalu tidak masuk bulan ini
    assert s["month_by_service"] == [{"key": "deepseek", "calls": 1, "cost_idr": 1, "cost_usd": "0.000044"}]
    assert s["month_by_agent"][0]["key"] == "penulis"
    assert s["today_by_service"][0]["cost_idr"] == 1
    assert s["fx"]["usd_idr"] == "18420.00"


# ------------------------------------------------------------------ CLI user
def test_add_user_hashes_password_and_normalizes_email(db, as_role):
    uid, pw = _admin(as_role("app_api"))
    email, stored, chat = db.execute("SELECT email, password_hash, telegram_chat_id FROM users WHERE id=%s",
                                     (uid,)).fetchone()
    assert email == "matt@contoh.id" and chat == TG_ADMIN
    assert pw not in stored and verify_password(pw, stored) and not verify_password("salah", stored)
    assert db.execute("SELECT action FROM audit_log").fetchone()[0] == "user_add"


def test_hash_is_salted():
    assert hash_password("x") != hash_password("x")


# ------------------------------------------------------------------ bot (tanpa Telegram)
def _bot_client():
    return ApiClient("http://api", TOKEN, transport=httpx.ASGITransport(app=api_main.app))


def test_bot_replies(api, db, as_role):
    async def run():
        c = _bot_client()
        try:
            denied = await reply_for(c, "cost", 12345)
            _admin(as_role("app_api"))
            _seed_cost(db)
            start = await reply_for(c, "start", TG_ADMIN)
            cost = await reply_for(c, "cost", TG_ADMIN)
        finally:
            await c.aclose()
        return denied, start, cost

    denied, start, cost = asyncio.run(run())
    assert "belum terdaftar" in denied and "12345" in denied
    assert start.startswith("Halo Matt (admin)")
    assert "Total: Rp420.000 / Rp500.000 (84.0%) ⚠️" in cost
    assert "deepseek: Rp1 · 1x" in cost


def test_bot_handles_api_down():
    async def run():
        c = ApiClient("http://127.0.0.1:1", TOKEN)
        try:
            return await reply_for(c, "cost", TG_ADMIN)
        finally:
            await c.aclose()
    assert "tidak bisa dihubungi" in asyncio.run(run())


def test_format_cost_edge_cases():
    assert rupiah(1234567) == "Rp1.234.567"
    txt = format_cost({"period": "2026-12", "budgets": [], "today_by_service": [], "month_by_service": [],
                       "month_by_agent": [], "fx": None})
    assert "belum diisi" in txt and "(belum ada pemakaian)" in txt
    over = format_cost({"period": "2026-12", "budgets": [{"scope": "claude", "limit_idr": 100, "spent_idr": 90,
                                                          "reserved_idr": 20}],
                        "today_by_service": [], "month_by_service": [], "month_by_agent": [], "fx": None})
    assert "⛔" in over and "ditahan Rp20" in over
