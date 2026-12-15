"""Admin biaya: markup kurs, harga model, adjustment rekonsiliasi (§6.2, §6.9) + perintah Telegram."""
import asyncio
from datetime import datetime
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
import app.cost_gateway.main as cg_main
from app.api.users import add_user
from app.cost_gateway.admin import InvalidBudget, record_adjustment, set_fx_markup, set_price
from app.cost_gateway.money import JAKARTA, current_fx_markup, period_of
from app.telegram_bot.admin_cmds import adjust_cmd, markup_cmd, parse_markup
from app.telegram_bot.main import ApiClient

ADMIN_TOKEN, SVC = "adm", "svc"


@pytest.fixture()
def costgw(db, as_role):
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES (%s, 18000)", (datetime.now(JAKARTA).date(),))
    for scope, rank in [("total", 1), ("deepseek", 2), ("claude", 2)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES (%s,%s,%s,1000000)",
                   (scope, rank, period_of()))
    yield as_role("app_costgw")
    db.execute("UPDATE cost_settings SET value = 0.03 WHERE key = 'fx_markup'")   # tabel ini tidak di-truncate


def test_fx_markup_set_and_used(costgw, db):
    assert current_fx_markup(costgw) == Decimal("0.03")
    r = set_fx_markup(costgw, value=Decimal("0.05"), admin_user_id=1)
    assert r == {"old": "0.0300", "fx_markup": "0.05"} and current_fx_markup(costgw) == Decimal("0.05")
    with pytest.raises(InvalidBudget):
        set_fx_markup(costgw, value=Decimal("0.5"), admin_user_id=1)
    assert db.execute("SELECT action FROM audit_log").fetchone()[0] == "fx_markup_set"


def test_price_change_keeps_history(costgw, db):
    set_price(costgw, service="deepseek", model="m", unit="input_token", unit_basis="per_1m",
              price_usd=Decimal("0.15"), admin_user_id=1)
    r = set_price(costgw, service="deepseek", model="m", unit="input_token", unit_basis="per_1m",
                  price_usd=Decimal("0.20"), admin_user_id=1)
    assert r["old"] == ["0.150000", "per_1m"]
    rows = db.execute("SELECT price_usd, effective_to IS NULL FROM price_rates ORDER BY id").fetchall()
    assert rows == [(Decimal("0.150000"), False), (Decimal("0.200000"), True)]
    with pytest.raises(InvalidBudget):
        set_price(costgw, service="x", model="m", unit="input_token", unit_basis="per_1m", price_usd=1, admin_user_id=1)


def test_adjustment_updates_ledger_and_budgets(costgw, db):
    r = record_adjustment(costgw, service="deepseek", amount_usd=Decimal("0.5"), note="selisih console", admin_user_id=1)
    assert r["cost_idr"] == 9270 and r["budgets_updated"] == 2                  # 0.5 × 18000 × 1.03 (ceil)
    ev = db.execute("SELECT kind, attribution, service, cost_idr FROM usage_events").fetchone()
    assert ev == ("adjustment", "unattributed", "deepseek", 9270)
    spent = dict(db.execute("SELECT scope, spent_idr FROM budgets").fetchall())
    assert spent == {"total": 9270, "deepseek": 9270, "claude": 0}
    record_adjustment(costgw, service="deepseek", amount_usd=Decimal("-0.5"), note="koreksi", admin_user_id=1)
    assert dict(db.execute("SELECT scope, spent_idr FROM budgets").fetchall())["deepseek"] == 0
    for bad in [dict(service="x", amount_usd=1, note="n"), dict(service="claude", amount_usd=0, note="n"),
                dict(service="claude", amount_usd=1, note=" ")]:
        with pytest.raises(InvalidBudget):
            record_adjustment(costgw, admin_user_id=1, **bad)


def test_parse_markup():
    assert parse_markup("3%") == Decimal("0.03") and parse_markup("3") == Decimal("0.03")
    assert parse_markup("0.05") == Decimal("0.05") and parse_markup("2,5%") == Decimal("0.025")
    assert parse_markup("50%") is None and parse_markup("abc") is None


def test_telegram_admin_commands_end_to_end(costgw, db, as_role, pg_cluster, monkeypatch):
    monkeypatch.setenv("API_SERVICE_TOKEN", SVC)
    monkeypatch.setenv("COSTGW_ADMIN_TOKEN", ADMIN_TOKEN)
    monkeypatch.setenv("API_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    monkeypatch.setenv("COSTGW_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_costgw")
    a = as_role("app_api")
    add_user(a, name="Matt", email="m@x.id", role="admin", telegram_id=1)
    add_user(a, name="Sales", email="s@x.id", role="approver", telegram_id=2)
    cg = TestClient(cg_main.app)
    monkeypatch.setattr(api_main.httpx, "post", lambda url, json, headers, timeout: cg.post(
        url.split("8100", 1)[1], json=json, headers=headers))

    async def go():
        c = ApiClient("http://api", SVC, transport=httpx.ASGITransport(app=api_main.app))
        try:
            return (await markup_cmd(c, 1, ["4%"]), await markup_cmd(c, 2, ["4%"]), await markup_cmd(c, 1, ["x"]),
                    await adjust_cmd(c, 1, ["claude", "0.10", "selisih", "minggu", "51"]),
                    await adjust_cmd(c, 1, ["claude", "0.10"]))
        finally:
            await c.aclose()
    ok, forbidden, help_, adj, adj_help = asyncio.run(go())
    assert "3.0% → 4.0%" in ok and "Hanya admin" in forbidden and "Format" in help_
    assert "Adjustment claude $0.10" in adj and "Format" in adj_help
    note = db.execute("SELECT hashes_json->>'note' FROM audit_log WHERE action='usage_adjustment'").fetchone()[0]
    assert note == "selisih minggu 51"


# ------------------------------------------------------------------ saldo provider, top-up, rekonsiliasi malam
from app.core.notify import ListPublisher  # noqa: E402
from app.cost_gateway.admin import record_topup  # noqa: E402
from app.cost_gateway.cron import check_provider_balance, provider_balances, reconcile_internal  # noqa: E402
from app.telegram_bot.notifications import format_notification  # noqa: E402


def test_topup_balance_and_low_alert(costgw, db):
    record_topup(costgw, service="claude", amount_usd=Decimal("10"), amount_idr=170000, reference="INV-1",
                 admin_user_id=1)
    db.execute("INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr) VALUES "
               "('claude','m',7,18000,0.03,129780)")
    [b] = provider_balances(costgw)
    assert b["service"] == "claude" and b["balance_usd"] == Decimal("3") and b["days_left"] == 3
    pub = ListPublisher()
    today = datetime.now(JAKARTA).date()
    assert check_provider_balance(costgw, pub, today) == ["claude"]
    assert check_provider_balance(costgw, pub, today) == []                    # sekali per hari
    assert "Saldo claude menipis" in format_notification(pub.events[0])
    with pytest.raises(InvalidBudget):
        record_topup(costgw, service="claude", amount_usd=Decimal("0"), amount_idr=1, reference="", admin_user_id=1)


def test_reconcile_internal_detects_mismatch(costgw, db):
    pub = ListPublisher()
    today = datetime.now(JAKARTA).date()
    record_adjustment(costgw, service="deepseek", amount_usd=Decimal("0.5"), note="cocok", admin_user_id=1)
    assert reconcile_internal(costgw, pub, today) == [] and pub.events == []    # budget = ledger
    db.execute("UPDATE budgets SET spent_idr = spent_idr + 100 WHERE scope = 'deepseek'")   # bug/manipulasi
    diffs = reconcile_internal(costgw, pub, today)
    assert diffs == [{"scope": "deepseek", "budget_spent_idr": 9370, "ledger_idr": 9270}]
    assert "tidak cocok" in format_notification(pub.events[0])
