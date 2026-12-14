"""Tes ig-gateway: token terenkripsi (MultiFernet), OAuth Instagram Login, refresh (tanpa jaringan)."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.fernet import Fernet

from app.ig_gateway import instagram_oauth as ig
from app.ig_gateway.oauth_cli import finish, refresh_due
from app.ig_gateway.tokens import TokenUnavailable, active_key_id, get_token, rotate_all, save_token

K1, K2 = Fernet.generate_key().decode(), Fernet.generate_key().decode()
NOW = datetime(2027, 1, 10, tzinfo=timezone.utc)


@pytest.fixture()
def iggw(seed, as_role, monkeypatch):
    monkeypatch.setenv("IG_FERNET_KEYS", K1)
    return as_role("app_iggw"), seed["ig"]


# ---------------------------------------------------------------- token terenkripsi
def test_token_roundtrip_is_encrypted_at_rest(iggw, db):
    c, acc = iggw
    save_token(c, acc, "IGAA-rahasia", NOW + timedelta(days=60))
    stored = db.execute("SELECT ciphertext FROM ig_tokens WHERE ig_account_id=%s", (acc,)).fetchone()[0]
    assert "IGAA-rahasia" not in stored
    assert get_token(c, acc, now=NOW) == "IGAA-rahasia"


def test_expired_and_revoked_tokens_rejected(iggw):
    c, acc = iggw
    save_token(c, acc, "tok", NOW - timedelta(seconds=1))
    with pytest.raises(TokenUnavailable):
        get_token(c, acc, now=NOW)
    save_token(c, acc, "tok", NOW + timedelta(days=1))
    c.execute("UPDATE ig_tokens SET revoked_at = now() WHERE ig_account_id=%s", (acc,))
    with pytest.raises(TokenUnavailable):
        get_token(c, acc, now=NOW)


def test_key_rotation_without_downtime(iggw, monkeypatch):
    c, acc = iggw
    save_token(c, acc, "tok-lama", NOW + timedelta(days=30))           # dienkripsi K1
    rotated_keys = f"{K2},{K1}"                                         # K2 aktif, K1 masih bisa dekripsi
    assert get_token(c, acc, keys=rotated_keys, now=NOW) == "tok-lama"
    assert rotate_all(c, keys=rotated_keys) == 1
    assert get_token(c, acc, keys=K2, now=NOW) == "tok-lama"            # K1 boleh dibuang
    assert c.execute("SELECT key_id FROM ig_tokens").fetchone()[0] == active_key_id(K2)


def test_wrong_key_cannot_decrypt(iggw):
    c, acc = iggw
    save_token(c, acc, "tok", NOW + timedelta(days=30))
    with pytest.raises(TokenUnavailable):
        get_token(c, acc, keys=K2, now=NOW)


# ---------------------------------------------------------------- OAuth Instagram Login
def test_authorize_url_has_scopes_and_redirect():
    q = parse_qs(urlparse(ig.authorize_url("123", "st4te")).query)
    assert q["redirect_uri"] == ["https://agentsales.aratechnology.id/oauth/ig"]
    assert set(q["scope"][0].split(",")) == set(ig.SCOPES) and q["state"] == ["st4te"]


def test_clean_code_strips_hash_suffix():
    assert ig.clean_code("AQBx123#_") == "AQBx123"


def mock_meta(user_id="17841400000000001", username="aratechnology", fail_refresh=False):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if req.url.path == "/oauth/access_token":
            body = parse_qs(req.content.decode())
            assert body["code"] == ["CODE123"] and body["client_secret"] == ["app-secret"]
            return httpx.Response(200, json={"access_token": "SHORT", "user_id": int(user_id)})
        if req.url.path == "/access_token":
            return httpx.Response(200, json={"access_token": "LONG", "token_type": "bearer", "expires_in": 5184000})
        if req.url.path == "/refresh_access_token":
            if fail_refresh:
                return httpx.Response(400, json={"error": {"message": "Session expired"}})
            return httpx.Response(200, json={"access_token": "LONG2", "expires_in": 5184000})
        if req.url.path.endswith("/me"):
            return httpx.Response(200, json={"user_id": user_id, "username": username})
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_finish_connects_registered_account(iggw, db):
    c, acc = iggw
    http, _ = mock_meta()
    out = finish(c, http, app_id="123", app_secret="app-secret", code="CODE123#_")
    assert out["ig_account_id"] == acc and out["username"] == "aratechnology"
    assert get_token(c, acc) == "LONG"
    assert db.execute("SELECT action FROM audit_log").fetchone()[0] == "ig_token.connected"


def test_finish_rejects_unregistered_account(iggw):
    c, _ = iggw
    http, _ = mock_meta(user_id="999", username="akun_lain")
    with pytest.raises(ig.OAuthError, match="belum terdaftar"):
        finish(c, http, app_id="123", app_secret="app-secret", code="CODE123")


def test_oauth_error_surfaces_meta_message():
    http = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"error_type": "OAuthException", "error_message": "Invalid code"})))
    with pytest.raises(ig.OAuthError, match="Invalid code"):
        ig.exchange_code(http, app_id="1", app_secret="s", code="x")


# ---------------------------------------------------------------- refresh harian
def test_refresh_due_only_refreshes_expiring_tokens(iggw):
    c, acc = iggw
    save_token(c, acc, "LONG", NOW + timedelta(days=5))  # kedaluwarsa dalam 5 hari → di-refresh
    http, calls = mock_meta()
    assert refresh_due(c, http, now=NOW) == [acc]
    assert get_token(c, acc, now=NOW) == "LONG2"
    assert not any("client_secret" in str(r.url) for r in calls)  # refresh tanpa app secret


def test_refresh_not_needed_yet(iggw):
    c, acc = iggw
    save_token(c, acc, "LONG", NOW + timedelta(days=40))
    http, calls = mock_meta()
    assert refresh_due(c, http, now=NOW) == [] and calls == []


def test_refresh_failure_keeps_old_token(iggw):
    c, acc = iggw
    save_token(c, acc, "LONG", NOW + timedelta(days=5))
    http, _ = mock_meta(fail_refresh=True)
    assert refresh_due(c, http, now=NOW) == []
    assert get_token(c, acc, now=NOW) == "LONG"


# ---------------------------------------------------------------- cron harian + alert (app/ig_gateway/cron.py)
from app.core.notify import ListPublisher  # noqa: E402
from app.ig_gateway.cron import daily  # noqa: E402
from app.telegram_bot.notifications import format_notification  # noqa: E402


def test_cron_refresh_ok_no_alert(iggw):
    c, acc = iggw
    save_token(c, acc, "LONG", NOW + timedelta(days=5))
    http, _ = mock_meta()
    pub = ListPublisher()
    out = daily(c, http, pub, now=NOW)
    assert out["refreshed"] == [acc] and pub.events == []           # token baru 60 hari → tidak ada alert


def test_cron_refresh_failure_alerts_h14_then_h3_once(iggw):
    c, acc = iggw
    save_token(c, acc, "LONG", NOW + timedelta(days=10))
    http, _ = mock_meta(fail_refresh=True)
    pub = ListPublisher()
    daily(c, http, pub, now=NOW)
    assert [(e["kind"], e.get("stage")) for e in pub.events] == [("ig_token_refresh_failed", None),
                                                                  ("ig_token_expiring", 14)]
    daily(c, http, pub, now=NOW + timedelta(hours=2))                # hari yang sama → tidak dobel
    assert len(pub.events) == 2
    daily(c, http, pub, now=NOW + timedelta(days=8))                 # sisa 2 hari → H-3 sekali
    kinds = [(e["kind"], e.get("stage")) for e in pub.events[2:]]
    assert kinds == [("ig_token_refresh_failed", None), ("ig_token_expiring", 3)]
    txt = format_notification(pub.events[-1])
    assert "@aratechnology" in txt and "2 hari" in txt and "BERHENTI" in txt


def test_cron_dead_token_alert_daily(iggw):
    c, acc = iggw
    save_token(c, acc, "LONG", NOW - timedelta(days=1))
    http, calls = mock_meta()
    pub = ListPublisher()
    daily(c, http, pub, now=NOW)
    daily(c, http, pub, now=NOW + timedelta(hours=1))
    daily(c, http, pub, now=NOW + timedelta(days=1))
    assert [e["kind"] for e in pub.events] == ["ig_token_dead", "ig_token_dead"]
    assert "kedaluwarsa" in format_notification(pub.events[0]) and calls == []


def test_cron_without_redis_still_refreshes(iggw):
    c, acc = iggw
    save_token(c, acc, "LONG", NOW + timedelta(days=5))
    http, _ = mock_meta()
    assert daily(c, http, None, now=NOW)["refreshed"] == [acc]
