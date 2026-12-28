"""Auth dashboard: login, rotasi refresh token, deteksi pakai ulang, logout, pembatas tebak password."""
import time

import pytest
from fastapi.testclient import TestClient

import app.api.auth as auth
import app.api.main as api_main
from app.api.users import add_user

JWT_KEY = "k" * 40


@pytest.fixture()
def api(db, pg_cluster, monkeypatch):
    monkeypatch.setenv("JWT_SIGNING_KEY", JWT_KEY)
    monkeypatch.setenv("API_DATABASE_URL",
                       f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    return TestClient(api_main.app)


@pytest.fixture()
def user(as_role):
    uid, pw = add_user(as_role("app_api"), name="Matt", email="Matt@Contoh.id", role="approver", telegram_id=None)
    return {"id": uid, "email": "matt@contoh.id", "password": pw}


def _login(api, email, password):
    return api.post("/v1/auth/login", json={"email": email, "password": password})


def _bearer(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_login_ok_and_me(api, db, user):
    r = _login(api, "  MATT@contoh.id ", user["password"])
    assert r.status_code == 200
    body = r.json()
    assert body["user"] == {"id": user["id"], "name": "Matt", "email": "matt@contoh.id", "role": "approver"}
    assert body["expires_in"] == auth.ACCESS_TTL_S
    me = api.get("/v1/me", headers=_bearer(body["access_token"]))
    assert me.status_code == 200 and me.json()["id"] == user["id"]
    # refresh token hanya disimpan sebagai hash
    stored = db.execute("SELECT refresh_hash FROM auth_sessions").fetchone()[0]
    assert bytes(stored) != body["refresh_token"].encode()
    assert db.execute("SELECT action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()[0] == "login"


def test_wrong_password_unknown_email_inactive_same_error(api, db, user):
    for email, pw in [(user["email"], "salah"), ("tidakada@contoh.id", "apa")]:
        r = _login(api, email, pw)
        assert r.status_code == 401 and r.json()["detail"] == {"error": "INVALID_CREDENTIALS"}
    db.execute("UPDATE users SET active = false WHERE id = %s", (user["id"],))
    r = _login(api, user["email"], user["password"])
    assert r.status_code == 401 and r.json()["detail"] == {"error": "INVALID_CREDENTIALS"}


def test_system_user_cannot_login(api, db):
    # password_hash '!' (user sistem Autopilot) tidak pernah cocok
    db.execute("INSERT INTO users (name, email, password_hash, role) VALUES ('Sys','sys@x.id','!','approver')")
    assert _login(api, "sys@x.id", "!").status_code == 401


def test_rate_limit_after_5_failures(api, user):
    for _ in range(auth.MAX_FAILURES):
        assert _login(api, user["email"], "salah").status_code == 401
    r = _login(api, user["email"], user["password"])  # password benar pun ditolak sementara
    assert r.status_code == 429 and r.json()["detail"]["error"] == "TOO_MANY_ATTEMPTS"


def test_refresh_rotates_and_reuse_revokes_family(api, db, user):
    first = _login(api, user["email"], user["password"]).json()
    second = api.post("/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert second.status_code == 200
    second = second.json()
    assert second["refresh_token"] != first["refresh_token"]
    # token lama dipakai ulang (dicuri) → ditolak DAN token baru ikut dicabut
    r = api.post("/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert r.status_code == 401 and r.json()["detail"]["error"] == "INVALID_REFRESH"
    assert api.post("/v1/auth/refresh", json={"refresh_token": second["refresh_token"]}).status_code == 401
    assert api.get("/v1/me", headers=_bearer(second["access_token"])).status_code == 401
    assert db.execute("SELECT count(*) FROM audit_log WHERE action = 'refresh_reuse'").fetchone()[0] == 1


def test_rotation_keeps_family_expiry(api, db, user):
    first = _login(api, user["email"], user["password"]).json()
    api.post("/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    exps = {r[0] for r in db.execute("SELECT expires_at FROM auth_sessions")}
    assert len(exps) == 1


def test_expired_refresh_rejected(api, db, user):
    first = _login(api, user["email"], user["password"]).json()
    db.execute("UPDATE auth_sessions SET expires_at = now() - interval '1 second'")
    assert api.post("/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}).status_code == 401


def test_logout_revokes_access_immediately(api, user):
    tok = _login(api, user["email"], user["password"]).json()
    assert api.post("/v1/auth/logout", json={"refresh_token": tok["refresh_token"]}).status_code == 204
    assert api.get("/v1/me", headers=_bearer(tok["access_token"])).status_code == 401
    assert api.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"]}).status_code == 401


def test_deactivated_user_loses_access(api, db, user):
    tok = _login(api, user["email"], user["password"]).json()
    db.execute("UPDATE users SET active = false")
    assert api.get("/v1/me", headers=_bearer(tok["access_token"])).status_code == 401
    assert api.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"]}).status_code == 401


def test_jwt_tamper_alg_and_expiry(api, user, monkeypatch):
    tok = _login(api, user["email"], user["password"]).json()["access_token"]
    h, b, s = tok.split(".")
    # ganti role di payload tanpa tanda tangan baru
    forged_body = auth._b64(auth._unb64(b).replace(b'"approver"', b'"admin"'))
    assert api.get("/v1/me", headers=_bearer(f"{h}.{forged_body}.{s}")).status_code == 401
    none_hdr = auth._b64(b'{"alg":"none","typ":"JWT"}')
    assert api.get("/v1/me", headers=_bearer(f"{none_hdr}.{b}.")).status_code == 401
    assert api.get("/v1/me", headers=_bearer("bukan.jwt")).status_code == 401
    assert api.get("/v1/me").status_code == 401
    # kedaluwarsa
    old = auth.encode_access(user["id"], "approver", "x", now=int(time.time()) - auth.ACCESS_TTL_S - 1)
    assert auth.decode_access(old) is None


def test_short_jwt_key_refused(monkeypatch):
    monkeypatch.setenv("JWT_SIGNING_KEY", "pendek")
    with pytest.raises(RuntimeError):
        auth.encode_access(1, "admin", "x")


def test_require_role(api, user):
    tok = _login(api, user["email"], user["password"]).json()["access_token"]
    dep = auth.require_role("admin")
    with pytest.raises(Exception) as e:
        dep(auth.current_user(f"Bearer {tok}"))
    assert e.value.status_code == 403
    assert auth.require_role("approver")(auth.current_user(f"Bearer {tok}"))["id"] == user["id"]


def test_v1_routes_not_public(api, user):
    # dari internet (lewat proxy) → 404, sama seperti endpoint internal lain
    r = api.post("/v1/auth/login", json={"email": user["email"], "password": user["password"]},
                 headers={"X-Forwarded-For": "1.2.3.4"})
    assert r.status_code == 404


BFF = "b" * 40
NET = {"X-Forwarded-For": "1.2.3.4"}  # request dari internet (mis. Vercel)


def test_bff_token_opens_only_v1(api, user, monkeypatch):
    monkeypatch.setenv("BFF_TOKEN", BFF)
    login = lambda h: api.post("/v1/auth/login", json={"email": user["email"], "password": user["password"]},  # noqa: E731
                               headers=h)
    assert login({**NET, "X-BFF-Token": BFF}).status_code == 200
    assert login({**NET, "X-BFF-Token": "b" * 39 + "c"}).status_code == 404
    assert login(NET).status_code == 404
    # endpoint internal bot TIDAK ikut terbuka walau token BFF benar
    r = api.get("/internal/telegram/me", params={"telegram_user_id": 1}, headers={**NET, "X-BFF-Token": BFF})
    assert r.status_code == 404
    # token benar tidak menggantikan login
    assert api.get("/v1/me", headers={**NET, "X-BFF-Token": BFF}).status_code == 401


def test_bff_token_unset_or_short_keeps_v1_closed(api, user, monkeypatch):
    body = {"email": user["email"], "password": user["password"]}
    monkeypatch.delenv("BFF_TOKEN", raising=False)
    assert api.post("/v1/auth/login", json=body, headers={**NET, "X-BFF-Token": ""}).status_code == 404
    monkeypatch.setenv("BFF_TOKEN", "pendek")
    assert api.post("/v1/auth/login", json=body, headers={**NET, "X-BFF-Token": "pendek"}).status_code == 404


def test_cli_reset_password_revokes_sessions(api, db, as_role, user):
    from app.api.users import reset_password
    tok = _login(api, user["email"], user["password"]).json()
    new_pw = reset_password(as_role("app_api"), "  MATT@contoh.id ")
    assert new_pw and new_pw != user["password"]
    assert api.get("/v1/me", headers=_bearer(tok["access_token"])).status_code == 401  # sesi lama dicabut
    assert _login(api, user["email"], user["password"]).status_code == 401
    assert _login(api, user["email"], new_pw).status_code == 200
    assert reset_password(as_role("app_api"), "tidakada@contoh.id") is None
    # user sistem (hash bukan scrypt) tidak bisa diberi password lewat CLI
    db.execute("INSERT INTO users (name, email, password_hash, role) VALUES ('Sys','sys@x.id','!','approver')")
    assert reset_password(as_role("app_api"), "sys@x.id") is None


def _chpw(api, tok, current, new):
    return api.post("/v1/auth/change-password", json={"current_password": current, "new_password": new},
                    headers=_bearer(tok))


def test_change_password_self(api, db, user):
    other = _login(api, user["email"], user["password"]).json()        # sesi di perangkat lain
    tok = _login(api, user["email"], user["password"]).json()
    r = _chpw(api, tok["access_token"], user["password"], "password-baru-123")
    assert r.status_code == 200 and r.json()["refresh_token"]
    # perangkat lain & token lama di perangkat ini logout; token baru berlaku
    assert api.get("/v1/me", headers=_bearer(other["access_token"])).status_code == 401
    assert api.get("/v1/me", headers=_bearer(tok["access_token"])).status_code == 401
    assert api.get("/v1/me", headers=_bearer(r.json()["access_token"])).status_code == 200
    assert _login(api, user["email"], user["password"]).status_code == 401
    assert _login(api, user["email"], "password-baru-123").status_code == 200
    assert db.execute("SELECT count(*) FROM audit_log WHERE action='password_changed'").fetchone()[0] == 1


def test_change_password_rules(api, user):
    tok = _login(api, user["email"], user["password"]).json()["access_token"]
    assert _chpw(api, tok, "salah", "password-baru-123").json()["detail"]["error"] == "WRONG_PASSWORD"
    assert _chpw(api, tok, user["password"], "pendek").json()["detail"]["error"] == "PASSWORD_TOO_SHORT"
    assert _chpw(api, tok, user["password"], user["password"]).json()["detail"]["error"] in ("SAME_PASSWORD",
                                                                                            "PASSWORD_TOO_SHORT")
    assert _chpw(api, tok, user["password"], "MATT@contoh.id").json()["detail"]["error"] == "PASSWORD_WEAK"
    assert api.post("/v1/auth/change-password", json={"current_password": "a", "new_password": "b" * 12}
                    ).status_code == 401   # tanpa login


def test_change_password_wrong_attempts_rate_limited(api, user):
    tok = _login(api, user["email"], user["password"]).json()["access_token"]
    for _ in range(auth.MAX_FAILURES):
        assert _chpw(api, tok, "salah", "password-baru-123").status_code == 400
    assert _chpw(api, tok, user["password"], "password-baru-123").status_code == 429
