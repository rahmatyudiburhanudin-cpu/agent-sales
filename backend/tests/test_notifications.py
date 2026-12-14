"""Alert budget 80%/100% (cost-gateway) → stream notifications → bot → admin Telegram."""
import asyncio
import json

import fakeredis
import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.users import add_user
from app.core.notify import STREAM, ListPublisher
from app.cost_gateway.admin import set_budget_limit
from app.cost_gateway.alerts import check_budget_alerts
from app.cost_gateway.money import period_of
from app.telegram_bot.notifications import ensure_group, format_notification, process_batch


def _budgets(db, total=(100, 0), deepseek=(100, 0), lead=(100, 0)):
    for scope, rank, (limit, spent) in [("total", 1, total), ("deepseek", 2, deepseek), ("lead_cap", 3, lead)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr, spent_idr) VALUES (%s,%s,%s,%s,%s)",
                   (scope, rank, period_of(), limit, spent))


# ------------------------------------------------------------------ sumber (cost-gateway)
def test_80_then_100_once_per_period(db, as_role):
    conn = as_role("app_costgw")
    _budgets(db, total=(100, 79))
    pub = ListPublisher()
    assert check_budget_alerts(conn, pub) == []
    db.execute("UPDATE budgets SET reserved_idr = 1 WHERE scope='total'")       # 79+1 = 80%
    assert [(e["scope"], e["threshold"]) for e in check_budget_alerts(conn, pub)] == [("total", 80)]
    assert check_budget_alerts(conn, pub) == []                                  # tidak diulang
    db.execute("UPDATE budgets SET spent_idr = 100, reserved_idr = 0 WHERE scope='total'")
    assert [(e["scope"], e["threshold"]) for e in check_budget_alerts(conn, pub)] == [("total", 100)]
    assert check_budget_alerts(conn, pub) == []
    assert len(pub.events) == 2 and pub.events[1]["used_idr"] == 100


def test_jump_straight_to_100_sends_single_alert(db, as_role):
    _budgets(db, deepseek=(100, 150))
    pub = ListPublisher()
    ev = check_budget_alerts(as_role("app_costgw"), pub)
    assert [(e["scope"], e["threshold"]) for e in ev] == [("deepseek", 100)]
    assert check_budget_alerts(as_role("app_costgw"), pub) == []                 # 80% tidak menyusul


def test_blocked_call_triggers_100_even_below_limit(db, as_role):
    _budgets(db, deepseek=(100, 50))
    ev = check_budget_alerts(as_role("app_costgw"), ListPublisher(), blocked_scope="deepseek")
    assert ev[0]["threshold"] == 100 and ev[0]["blocked"] is True


def test_publish_failure_keeps_alert_pending(db, as_role):
    conn = as_role("app_costgw")
    _budgets(db, total=(100, 90))
    with pytest.raises(ConnectionError):
        check_budget_alerts(conn, ListPublisher(fail=True))
    assert db.execute("SELECT alert_80_sent_at FROM budgets WHERE scope='total'").fetchone()[0] is None
    assert len(check_budget_alerts(conn, ListPublisher())) == 1                  # terkirim saat Redis pulih


def test_raising_limit_rearms_alert(db, as_role):
    conn = as_role("app_costgw")
    _budgets(db, total=(100, 100))
    check_budget_alerts(conn, ListPublisher())
    set_budget_limit(conn, scope="total", limit_idr=1000, admin_user_id=1)       # 10% → alert di-reset
    db.execute("UPDATE budgets SET spent_idr = 850 WHERE scope='total'")
    assert [e["threshold"] for e in check_budget_alerts(conn, ListPublisher())] == [80]


def test_event_has_no_personal_data(db, as_role):
    _budgets(db, lead=(100, 100))
    ev = check_budget_alerts(as_role("app_costgw"), ListPublisher())[0]
    assert set(ev) == {"kind", "audience", "scope", "period", "threshold", "limit_idr", "used_idr", "blocked"}


# ------------------------------------------------------------------ format
def test_format_messages():
    base = {"kind": "budget_alert", "period": "2026-12", "limit_idr": 500_000, "blocked": False}
    t80 = format_notification(dict(base, scope="total", threshold=80, used_idr=400_000))
    assert t80.startswith("⚠️ Budget Total sudah 80%") and "/setlimit total" in t80
    t100 = format_notification(dict(base, scope="lead_cap", threshold=100, used_idr=500_000))
    assert "HABIS" in t100 and "sales manusia" in t100 and "/setlimit lead" in t100
    assert format_notification({"kind": "lain"}) is None


# ------------------------------------------------------------------ pembaca (bot)
def _run(coro):
    return asyncio.run(coro)


def test_consumer_sends_to_admins_and_acks():
    async def go():
        r = fakeredis.aioredis.FakeRedis()
        await ensure_group(r)
        await ensure_group(r)  # idempoten (BUSYGROUP)
        ev = {"kind": "budget_alert", "audience": "admin", "scope": "total", "period": "2026-12",
              "threshold": 80, "limit_idr": 100, "used_idr": 80, "blocked": False}
        await r.xadd(STREAM, {"data": json.dumps(ev)})
        await r.xadd(STREAM, {"data": "bukan json"})
        sent = []

        async def recipients(aud):
            assert aud == "admin"
            return [11, 22]

        async def send(chat, text):
            sent.append((chat, text[:9]))
        acked = await process_batch(r, "c1", recipients, send, pending=False, block_ms=10)
        pending = await r.xpending(STREAM, "telegram-bot")
        return acked, sent, pending["pending"]

    acked, sent, pending = _run(go())
    assert acked == 2 and pending == 0
    assert [c for c, _ in sent] == [11, 22]


def test_consumer_retries_when_send_fails():
    async def go():
        r = fakeredis.aioredis.FakeRedis()
        await ensure_group(r)
        await r.xadd(STREAM, {"data": json.dumps({"kind": "budget_alert", "audience": "admin", "scope": "claude",
                                                  "period": "2026-12", "threshold": 100, "limit_idr": 1,
                                                  "used_idr": 1, "blocked": True})})

        async def recipients(aud):
            return [11]

        async def broken(chat, text):
            raise RuntimeError("telegram down")
        first = await process_batch(r, "c1", recipients, broken, pending=False, block_ms=10)
        sent = []

        async def ok(chat, text):
            sent.append(chat)
        retry = await process_batch(r, "c1", recipients, ok, pending=True)
        return first, retry, sent

    first, retry, sent = _run(go())
    assert first == 0 and retry == 1 and sent == [11]


# ------------------------------------------------------------------ api: penerima dari tabel users
def test_recipients_from_users_table(db, as_role, pg_cluster, monkeypatch):
    monkeypatch.setenv("API_SERVICE_TOKEN", "t")
    monkeypatch.setenv("API_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    c = as_role("app_api")
    add_user(c, name="A", email="a@x.id", role="admin", telegram_id=1)
    add_user(c, name="B", email="b@x.id", role="approver", telegram_id=2)
    add_user(c, name="C", email="c@x.id", role="admin", telegram_id=None)        # tanpa Telegram
    add_user(c, name="D", email="d@x.id", role="admin", telegram_id=4)
    db.execute("UPDATE users SET active = false WHERE email = 'd@x.id'")         # nonaktif
    api = TestClient(api_main.app)
    h = {"Authorization": "Bearer t"}
    assert api.get("/internal/telegram/recipients", params={"audience": "admin"}, headers=h).json() == {"chat_ids": [1]}
    assert api.get("/internal/telegram/recipients", params={"audience": "approver"},
                   headers=h).json() == {"chat_ids": [1, 2]}
    assert api.get("/internal/telegram/recipients", params={"audience": "x"}, headers=h).status_code == 422
    assert api.get("/internal/telegram/recipients", params={"audience": "admin"}).status_code == 401


# ------------------------------------------------------------------ alert estimasi meleset (§6.3)
from datetime import timedelta  # noqa: E402
from decimal import Decimal  # noqa: E402

from app.cost_gateway import budget  # noqa: E402
from app.cost_gateway.alerts import check_estimate  # noqa: E402


def _call(conn, est_in, actual_in, agent="penulis"):
    r = budget.reserve(conn, service="deepseek", model="m", priority="P1", est_cost_usd=Decimal("0.001"),
                       fx_rate=Decimal(18000), expires_in=timedelta(minutes=10), agent=agent,
                       est_input_tokens=est_in)
    return budget.settle(conn, r.id, actual_cost_usd=Decimal("0.001"), usage={"input_tokens": actual_in})


def test_estimate_miss_alert(db, as_role):
    _budgets(db, total=(10**6, 0), deepseek=(10**6, 0))
    conn = as_role("app_costgw")
    pub = ListPublisher()
    assert check_estimate(conn, pub, _call(conn, 100, 250)) is None          # 2.5x masih wajar
    ev = check_estimate(conn, pub, _call(conn, 100, 400))                    # 4x → alert
    assert ev["ratio"] == 4.0 and ev["agent"] == "penulis"
    assert check_estimate(conn, pub, _call(conn, 100, 10)) is None           # 0.1x, agent sama hari ini → tidak dobel
    assert check_estimate(conn, pub, _call(conn, 100, 10, agent="qa"))["ratio"] == 0.1
    assert len(pub.events) == 2 and "meleset 4.0x" in format_notification(pub.events[0])
