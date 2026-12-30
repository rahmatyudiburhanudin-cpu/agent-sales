"""Cron cost-gateway: sweeper, kurs harian, kurs basi, ringkasan mingguan, penjadwal."""
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.notify import ListPublisher
from app.cost_gateway import budget
from app.cost_gateway.cron import Scheduler, check_fx_stale, fetch_fx, save_fx, sweep_expired, weekly_summary
from app.cost_gateway.money import JAKARTA, period_of
from app.telegram_bot.notifications import format_notification


def _budgets(db):
    for scope, rank in [("total", 1), ("deepseek", 2), ("claude", 2)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES (%s,%s,%s,1000000)",
                   (scope, rank, period_of()))


class Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_sweeper_settles_expired_llm_at_estimate(db, as_role):
    _budgets(db)
    conn = as_role("app_costgw")
    old = budget.reserve(conn, service="deepseek", model="m", priority="P1", est_cost_usd=Decimal("0.01"),
                         fx_rate=Decimal(18000), expires_in=timedelta(minutes=10), agent="penulis")
    live = budget.reserve(conn, service="claude", model="m", priority="P1", est_cost_usd=Decimal("0.02"),
                          fx_rate=Decimal(18000), expires_in=timedelta(minutes=10))
    db.execute("UPDATE budget_reservations SET expires_at = now() - interval '1 minute' WHERE id=%s", (old.id,))

    assert sweep_expired(conn) == 1
    assert sweep_expired(conn) == 0
    st = db.execute("SELECT status, submit_state FROM budget_reservations WHERE id=%s", (old.id,)).fetchone()
    assert st == ("expired", "UNKNOWN")
    assert db.execute("SELECT status FROM budget_reservations WHERE id=%s", (live.id,)).fetchone()[0] == "active"
    ev = db.execute("SELECT cost_usd, cost_idr, stop_reason, agent FROM usage_events").fetchone()
    assert ev == (Decimal("0.010000"), old.est_cost_idr, "expired_estimate", "penulis")
    spent, reserved = db.execute("SELECT spent_idr, reserved_idr FROM budgets WHERE scope='deepseek'").fetchone()
    assert spent == old.est_cost_idr and reserved == 0


def test_fetch_and_save_fx(db, as_role):
    d, rate, src = fetch_fx(lambda url: Resp({"date": "2026-12-11", "rates": {"IDR": 18391}}))
    assert (d, rate, src) == (date(2026, 12, 11), Decimal("18391"), "ECB")
    conn = as_role("app_costgw")
    save_fx(conn, d, rate, src)
    save_fx(conn, d, Decimal("18400"), src)  # idempoten, update
    assert db.execute("SELECT usd_idr, source FROM fx_rates").fetchall() == [(Decimal("18400.00"), "ECB")]
    with pytest.raises(ValueError):
        fetch_fx(lambda url: Resp({"date": "2026-12-11", "rates": {"IDR": 1.2}}))


def test_fx_stale_alert_once_per_day(db, as_role):
    conn = as_role("app_costgw")
    pub = ListPublisher()
    today = date(2026, 12, 14)
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES ('2026-12-09', 18000)")
    assert check_fx_stale(conn, pub, today) is True
    assert check_fx_stale(conn, pub, today) is False                         # sudah hari ini
    assert pub.events[0]["days"] == 5 and "basi" in format_notification(pub.events[0])
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES ('2026-12-14', 18000)")
    assert check_fx_stale(conn, ListPublisher(), date(2026, 12, 15)) is False


def test_weekly_summary_once_per_week(db, as_role):
    conn = as_role("app_costgw")
    db.execute("INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr, agent) VALUES "
               "('deepseek','m',0.1,18000,0.03,1854,'penulis'), ('claude','m',0.2,18000,0.03,3708,'lead_classifier')")
    db.execute("INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr, created_at) "
               "VALUES ('claude','m',9,18000,0.03,99999, now() - interval '9 days')")
    pub = ListPublisher()
    now = datetime(2026, 12, 14, 8, 5, tzinfo=JAKARTA)
    assert weekly_summary(conn, pub, now) is True
    assert weekly_summary(conn, pub, now) is False
    ev = pub.events[0]
    assert ev["week"] == "2026-W51" and ev["total_idr"] == 1854 + 3708
    txt = format_notification(ev)
    assert "Rp5.562" in txt and "lead_classifier" in txt


def test_weekly_publish_failure_retries(db, as_role):
    conn = as_role("app_costgw")
    now = datetime(2026, 12, 14, 9, 0, tzinfo=JAKARTA)
    with pytest.raises(ConnectionError):
        weekly_summary(conn, ListPublisher(fail=True), now)
    assert weekly_summary(conn, ListPublisher(), now) is True


def test_scheduler_tick(db, pg_cluster):
    dsn = f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_costgw"
    calls = []

    def fx_get(url):
        calls.append(url)
        return Resp({"date": "2026-12-14", "rates": {"IDR": 18391}})
    pub = ListPublisher()
    s = Scheduler(dsn, pub, fx_get=fx_get)
    monday = datetime(2026, 12, 14, 10, 30, tzinfo=JAKARTA)
    done = s.tick(monday)
    assert done["sweeper"] == 0 and done["fx"].startswith("2026-12-14 18391")
    assert done["fx_stale"] is False and done["weekly"] is True
    s.tick(monday + timedelta(minutes=1))
    assert len(calls) == 1                                                   # kurs sekali per hari
    assert [e["kind"] for e in pub.events] == ["weekly_cost"]                # mingguan tidak dobel


# ------------------------------------------------------------------ rollover budget bulanan
def _dec_budgets(db):
    for scope, rank, lim in [("total", 1, 500000), ("claude", 2, 300000), ("deepseek", 2, 300000),
                             ("lead_cap", 3, 100000), ("image", 2, 200000)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr, spent_idr) VALUES (%s,%s,'2026-12',%s,123)",
                   (scope, rank, lim))


def test_reserve_on_new_month_copies_last_limits(db, as_role):
    """1 Januari: belum ada baris 2027-01 → reserve membuatnya sendiri (AI tidak putus saat ganti bulan)."""
    _dec_budgets(db)
    conn = as_role("app_costgw")
    jan = datetime(2027, 1, 1, 0, 0, 30, tzinfo=JAKARTA)
    r = budget.reserve(conn, service="claude", model="m", priority="P0", est_cost_usd=Decimal("0.001"),
                       fx_rate=Decimal(18000), expires_in=timedelta(minutes=10), now=jan)
    assert r.id
    rows = dict(db.execute("SELECT scope, limit_idr FROM budgets WHERE period='2027-01'").fetchall())
    assert rows == {"total": 500000, "claude": 300000, "deepseek": 300000, "lead_cap": 100000, "image": 200000}
    assert db.execute("SELECT sum(spent_idr) FROM budgets WHERE period='2027-01'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM audit_log WHERE action='budget_rollover'").fetchone()[0] == 5


def test_rollover_keeps_admin_limit_and_is_idempotent(db, as_role):
    _dec_budgets(db)
    db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES ('total',1,'2027-01',900000)")
    conn = as_role("app_costgw")
    created = budget.rollover_period(conn, "2027-01")
    assert ("total", 500000) not in created and len(created) == 4
    assert budget.rollover_period(conn, "2027-01") == []
    assert db.execute("SELECT limit_idr FROM budgets WHERE period='2027-01' AND scope='total'").fetchone()[0] == 900000


def test_rollover_without_any_history_still_fails_closed(db, as_role):
    conn = as_role("app_costgw")
    with pytest.raises(budget.BudgetNotConfigured):
        budget.reserve(conn, service="claude", model="m", priority="P1", est_cost_usd=Decimal("0.001"),
                       fx_rate=Decimal(18000), expires_in=timedelta(minutes=10))


def test_scheduler_rollover_notifies_admin_once(db, pg_cluster):
    _dec_budgets(db)
    dsn = f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_costgw"
    pub = ListPublisher()
    s = Scheduler(dsn, pub, fx_get=lambda url: Resp({"date": "2027-01-01", "rates": {"IDR": 18000}}))
    jan = datetime(2027, 1, 1, 0, 1, tzinfo=JAKARTA)
    s.tick(jan)
    s.tick(jan + timedelta(minutes=1))
    ev = [e for e in pub.events if e["kind"] == "budget_rollover"]
    assert len(ev) == 1 and ev[0]["period"] == "2027-01" and len(ev[0]["limits"]) == 5
    text = format_notification(ev[0])
    assert "2027-01" in text and "Rp500.000" in text and "/setlimit" in text
