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


# ------------------------------------------------------------------ /setlimit (bot → api → cost-gateway)
import app.cost_gateway.main as cg_main  # noqa: E402
from app.cost_gateway.admin import InvalidBudget, set_budget_limit  # noqa: E402
from app.telegram_bot.formatting import parse_amount, parse_setlimit  # noqa: E402
from app.telegram_bot.main import setlimit_confirm, setlimit_prompt  # noqa: E402

ADMIN_TOKEN = "costgw-admin-test"


@pytest.fixture()
def wired(api, pg_cluster, monkeypatch):
    """api memanggil cost-gateway sungguhan (in-process) dengan token admin."""
    monkeypatch.setenv("COSTGW_ADMIN_TOKEN", ADMIN_TOKEN)
    monkeypatch.setenv("COSTGW_DATABASE_URL",
                       f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_costgw")
    cg = TestClient(cg_main.app)

    def fake_post(url, json, headers, timeout):
        return cg.post(url.split("8100", 1)[1], json=json, headers=headers)
    monkeypatch.setattr(api_main.httpx, "post", fake_post)
    return api


def test_parse_amount_and_args():
    assert parse_amount("500rb") == 500_000 and parse_amount("500k") == 500_000
    assert parse_amount("1jt") == 1_000_000 and parse_amount("1,5jt") == 1_500_000
    assert parse_amount("500.000") == 500_000 and parse_amount("Rp 750.000") == 750_000
    assert parse_amount("abc") is None and parse_amount("-5rb") is None and parse_amount("") is None
    assert parse_setlimit(["lead", "100rb"]) == ("lead_cap", 100_000)
    assert parse_setlimit(["kenari", "1jt"]) == ("deepseek", 1_000_000)
    assert parse_setlimit(["seedance", "1jt"]) is None and parse_setlimit(["total"]) is None


def test_admin_sets_limit_end_to_end(wired, db, as_role):
    _admin(as_role("app_api"))
    _seed_cost(db)
    db.execute("UPDATE budgets SET alert_80_sent_at = now(), alert_100_sent_at = now() WHERE scope='total'")

    async def run():
        c = _bot_client()
        try:
            prompt = await setlimit_prompt(c, TG_ADMIN, ["total", "1jt"])
            done = await setlimit_confirm(c, TG_ADMIN, "total", 1_000_000)
        finally:
            await c.aclose()
        return prompt, done

    (text, confirm), done = asyncio.run(run())
    assert confirm == ("total", 1_000_000) and "Rp1.000.000" in text
    assert "Rp500.000 → Rp1.000.000" in done
    limit, a80, a100 = db.execute("SELECT limit_idr, alert_80_sent_at, alert_100_sent_at FROM budgets "
                                  "WHERE scope='total'").fetchone()
    # 420rb / 1jt = 42% → alert 80% & 100% di-reset supaya bisa terkirim lagi
    assert limit == 1_000_000 and a80 is None and a100 is None
    actor, action, h = db.execute("SELECT actor, action, hashes_json FROM audit_log "
                                  "WHERE action='budget_limit_set'").fetchone()
    assert actor.startswith("user:") and h["old_limit_idr"] == 500_000 and h["new_limit_idr"] == 1_000_000


def test_non_admin_cannot_set_limit(wired, db, as_role):
    add_user(as_role("app_api"), name="Sales", email="s@contoh.id", role="approver", telegram_id=222)
    _seed_cost(db)

    async def run():
        c = _bot_client()
        try:
            return (await setlimit_prompt(c, 222, ["total", "1jt"]),
                    await setlimit_confirm(c, 222, "total", 1_000_000),   # tombol dipalsukan
                    await setlimit_confirm(c, 999, "total", 1_000_000))
        finally:
            await c.aclose()

    (text, confirm), forged, stranger = asyncio.run(run())
    assert confirm is None and "Hanya admin" in text and "Hanya admin" in forged
    assert "belum terdaftar" in stranger
    assert db.execute("SELECT limit_idr FROM budgets WHERE scope='total'").fetchone()[0] == 500_000


def test_costgw_admin_endpoint_requires_admin_token(wired, monkeypatch):
    monkeypatch.setenv("COSTGW_SERVICE_TOKEN", "llm-token")
    cg = TestClient(cg_main.app)
    body = {"scope": "total", "limit_idr": 1, "admin_user_id": 1}
    assert cg.post("/v1/admin/budget-limit", json=body).status_code == 401
    # token LLM (dipegang worker) TIDAK bisa mengubah budget
    assert cg.post("/v1/admin/budget-limit", json=body,
                   headers={"Authorization": "Bearer llm-token"}).status_code == 401


def test_set_budget_limit_creates_and_validates(db, as_role):
    conn = as_role("app_costgw")
    r = set_budget_limit(conn, scope="claude", limit_idr=250_000, admin_user_id=1)
    assert r["old_limit_idr"] is None
    assert db.execute("SELECT lock_rank, limit_idr FROM budgets WHERE scope='claude'").fetchone() == (2, 250_000)
    for bad in [dict(scope="x", limit_idr=1), dict(scope="total", limit_idr=-1),
                dict(scope="total", limit_idr=100_000_001)]:
        with pytest.raises(InvalidBudget):
            set_budget_limit(conn, admin_user_id=1, **bad)


# ------------------------------------------------------------------ menu bertombol
from app.telegram_bot.menu import COMMANDS, handle_callback  # noqa: E402


def _datas(rows):
    return [d for row in rows for _, d in row]


def test_menu_flow_admin_sets_limit_with_buttons(wired, db, as_role):
    _admin(as_role("app_api"))
    _seed_cost(db)

    async def run():
        c = _bot_client()
        try:
            out = []
            for data in ["menu|home", "menu|limit", "lim_s|deepseek", "lim_p|deepseek|300000",
                         "lim|deepseek|300000", "menu|cost", "menu|help"]:
                out.append(await handle_callback(c, TG_ADMIN, data))
            return out
        finally:
            await c.aclose()

    home, scopes, amounts, confirm, done, cost, help_ = asyncio.run(run())
    assert "menu|limit" in _datas(home[1]) and "menu|cost" in _datas(home[1])
    assert "lim_s|lead_cap" in _datas(scopes[1])
    assert "lim_p|deepseek|300000" in _datas(amounts[1])
    assert _datas(confirm[1]) == ["lim|deepseek|300000", "lim|cancel"]
    assert "Rp1 → Rp300.000" not in done[0] and "→ Rp300.000" in done[0]
    assert db.execute("SELECT limit_idr FROM budgets WHERE scope='deepseek'").fetchone()[0] == 300_000
    assert cost[0].startswith("💰 Biaya AI") and "Panduan" in help_[0]


def test_menu_hides_limit_for_non_admin_and_blocks_forged_buttons(wired, db, as_role):
    add_user(as_role("app_api"), name="Sales", email="s@contoh.id", role="approver", telegram_id=222)
    _seed_cost(db)

    async def run():
        c = _bot_client()
        try:
            return [await handle_callback(c, 222, d) for d in ["menu|home", "lim_p|total|5000000",
                                                                "lim|total|5000000"]] + \
                   [await handle_callback(c, 999, "menu|cost")]
        finally:
            await c.aclose()

    home, forged_p, forged_exec, stranger = asyncio.run(run())
    assert "menu|limit" not in _datas(home[1])
    assert "Hanya admin" in forged_p[0] and "Hanya admin" in forged_exec[0]
    assert "belum terdaftar" in stranger[0] and stranger[1] is None
    assert db.execute("SELECT limit_idr FROM budgets WHERE scope='total'").fetchone()[0] == 500_000


def test_callback_data_fits_telegram_limit():
    from app.telegram_bot.menu import PRESETS
    longest = f"lim_p|lead_cap|{max(PRESETS)}"
    assert len(longest.encode()) <= 64
    assert all(len(c) <= 32 and len(d) <= 256 for c, d in COMMANDS)


def test_format_cost_shows_text_image_video_separately():
    s = {"period": "2026-12", "budgets": [{"scope": "image", "limit_idr": 200000, "spent_idr": 1140, "reserved_idr": 0},
                                          {"scope": "video", "limit_idr": 1000000, "spent_idr": 10246, "reserved_idr": 0}],
         "today_by_service": [], "month_by_service": [], "month_by_agent": [], "fx": None, "balances": [],
         "month_by_kind": [
             {"kind": "llm", "calls": 3, "cost_idr": 30, "input_tokens": 1000, "output_tokens": 500, "images": 0,
              "video_seconds": 0},
             {"kind": "image", "calls": 2, "cost_idr": 1140, "input_tokens": 0, "output_tokens": 0, "images": 2,
              "video_seconds": 0},
             {"kind": "video", "calls": 1, "cost_idr": 10246, "input_tokens": 0, "output_tokens": 0, "images": 0,
              "video_seconds": 10}]}
    text = format_cost(s)
    assert "Gambar: Rp1.140 / Rp200.000" in text and "Video: Rp10.246 / Rp1.000.000" in text
    assert "Teks (LLM): Rp30 · 3x · 1.500 token" in text
    assert "Gambar: Rp1.140 · 2x · 2 gambar" in text and "Video: Rp10.246 · 1x · ±10 detik video" in text


def test_setlimit_accepts_image_and_video():
    from app.telegram_bot.formatting import parse_setlimit
    assert parse_setlimit(["gambar", "200rb"]) == ("image", 200_000)
    assert parse_setlimit(["video", "1jt"]) == ("video", 1_000_000)


def test_brief_with_media_kind_image(api, db, as_role, seed):
    _admin(as_role("app_api"))
    r = api.post("/internal/telegram/brief", json={"telegram_user_id": TG_ADMIN, "text": "promosi kasir UMKM kuliner",
                                                   "media_kind": "image"}, headers=_hdr())
    assert r.status_code == 200 and r.json()["media_kind"] == "image"
    assert db.execute("SELECT media_kind FROM briefs WHERE id=%s", (r.json()["brief_id"],)).fetchone()[0] == "image"
    bad = api.post("/internal/telegram/brief", json={"telegram_user_id": TG_ADMIN, "text": "promosi kasir UMKM",
                                                     "media_kind": "audio"}, headers=_hdr())
    assert bad.status_code == 422
