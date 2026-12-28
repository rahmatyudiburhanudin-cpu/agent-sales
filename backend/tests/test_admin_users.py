"""Kelola user dari dashboard (khusus admin): tambah, ubah role, nonaktifkan, reset password, pengaman admin terakhir."""
import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.users import add_user


@pytest.fixture()
def env(db, pg_cluster, as_role, monkeypatch):
    monkeypatch.setenv("JWT_SIGNING_KEY", "j" * 40)
    monkeypatch.setenv("API_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    api = TestClient(api_main.app)
    a = as_role("app_api")
    ids, tok = {}, {}
    for role in ("admin", "approver"):
        uid, pw = add_user(a, name=f"U {role}", email=f"{role}@u.id", role=role, telegram_id=None)
        ids[role] = uid
        tok[role] = api.post("/v1/auth/login", json={"email": f"{role}@u.id", "password": pw}).json()["access_token"]
    db.execute("INSERT INTO users (name, email, password_hash, role) VALUES ('Autopilot','autopilot@system.local','!','approver') ON CONFLICT (email) DO NOTHING")
    return {"api": api, "db": db, "ids": ids, "tok": tok}


def h(env, role="admin"):
    return {"Authorization": f"Bearer {env['tok'][role]}"}


def test_only_admin(env):
    for method, path in [("get", "/v1/admin/users"), ("post", "/v1/admin/users"),
                         ("patch", f"/v1/admin/users/{env['ids']['admin']}"),
                         ("post", f"/v1/admin/users/{env['ids']['admin']}/reset-password")]:
        kw = {} if method == "get" else {"json": {}}
        r = getattr(env["api"], method)(path, headers=h(env, "approver"), **kw)
        assert r.status_code == 403, path
    assert env["api"].get("/v1/admin/users").status_code == 401


def test_list_hides_system_user(env):
    emails = [u["email"] for u in env["api"].get("/v1/admin/users", headers=h(env)).json()["items"]]
    assert sorted(emails) == ["admin@u.id", "approver@u.id"]


def test_create_user_shows_password_once_and_can_login(env):
    r = env["api"].post("/v1/admin/users", json={"name": "Sales Rina", "email": " Rina@Ara.ID ", "role": "approver",
                                                  "telegram_user_id": 7777}, headers=h(env))
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["email"] == "rina@ara.id" and body["user"]["role"] == "approver" and len(body["password"]) >= 12
    login = env["api"].post("/v1/auth/login", json={"email": "rina@ara.id", "password": body["password"]})
    assert login.status_code == 200
    audit = env["db"].execute("SELECT actor FROM audit_log WHERE action='user_add' ORDER BY id DESC LIMIT 1").fetchone()
    assert audit[0] == f"user:{env['ids']['admin']}"
    # duplikat
    for payload, err in [({"name": "X", "email": "rina@ara.id", "role": "viewer"}, "EMAIL_TAKEN"),
                         ({"name": "X", "email": "x@ara.id", "role": "viewer", "telegram_user_id": 7777}, "TELEGRAM_TAKEN"),
                         ({"name": "X", "email": "bukan-email", "role": "viewer"}, "BAD_EMAIL"),
                         ({"name": "X", "email": "y@ara.id", "role": "superadmin"}, "BAD_ROLE")]:
        r = env["api"].post("/v1/admin/users", json=payload, headers=h(env))
        assert r.json()["detail"]["error"] == err, payload


def test_change_role_applies_immediately(env):
    uid = env["ids"]["approver"]
    r = env["api"].patch(f"/v1/admin/users/{uid}", json={"role": "admin"}, headers=h(env))
    assert r.status_code == 200 and r.json()["role"] == "admin"
    # token lama approver langsung punya hak admin (role dibaca dari DB tiap request)
    assert env["api"].get("/v1/admin/users", headers=h(env, "approver")).status_code == 200
    audit = env["db"].execute("SELECT hashes_json FROM audit_log WHERE action='user_update'").fetchone()[0]
    assert audit == {"role": ["approver", "admin"]}


def test_deactivate_revokes_sessions(env):
    uid = env["ids"]["approver"]
    assert env["api"].get("/v1/me", headers=h(env, "approver")).status_code == 200
    r = env["api"].patch(f"/v1/admin/users/{uid}", json={"active": False}, headers=h(env))
    assert r.json()["active"] is False
    assert env["api"].get("/v1/me", headers=h(env, "approver")).status_code == 401


def test_admin_cannot_demote_self_and_last_admin_kept(env):
    me = env["ids"]["admin"]
    for body in ({"role": "viewer"}, {"active": False}):
        r = env["api"].patch(f"/v1/admin/users/{me}", json=body, headers=h(env))
        assert r.json()["detail"]["error"] == "CANNOT_DEMOTE_SELF"
    # approver jadi admin, lalu admin kedua menurunkan admin pertama → boleh (masih ada 1 admin)
    env["api"].patch(f"/v1/admin/users/{env['ids']['approver']}", json={"role": "admin"}, headers=h(env))
    r = env["api"].patch(f"/v1/admin/users/{me}", json={"role": "viewer"}, headers=h(env, "approver"))
    assert r.status_code == 200
    # sekarang approver(admin) satu-satunya admin; tidak bisa diturunkan oleh dirinya sendiri
    r = env["api"].patch(f"/v1/admin/users/{env['ids']['approver']}", json={"role": "viewer"}, headers=h(env, "approver"))
    assert r.json()["detail"]["error"] == "CANNOT_DEMOTE_SELF"


def test_last_admin_guard_when_other_admin_inactive(env, as_role):
    uid2, pw2 = add_user(as_role("app_api"), name="Admin 2", email="a2@u.id", role="admin", telegram_id=None)
    tok2 = env["api"].post("/v1/auth/login", json={"email": "a2@u.id", "password": pw2}).json()["access_token"]
    env["db"].execute("UPDATE users SET active = false WHERE id = %s", (env["ids"]["admin"],))
    # a2 satu-satunya admin aktif; mencoba menurunkan admin1 yang sudah nonaktif → boleh (bukan admin aktif)
    r = env["api"].patch(f"/v1/admin/users/{env['ids']['admin']}", json={"role": "viewer"},
                         headers={"Authorization": f"Bearer {tok2}"})
    assert r.status_code == 200


def test_system_user_not_editable(env):
    sys_id = env["db"].execute("SELECT id FROM users WHERE email='autopilot@system.local'").fetchone()[0]
    assert env["api"].patch(f"/v1/admin/users/{sys_id}", json={"role": "admin"}, headers=h(env)).status_code == 404
    assert env["api"].post(f"/v1/admin/users/{sys_id}/reset-password", headers=h(env)).status_code == 404


def test_reset_password_from_web(env):
    uid = env["ids"]["approver"]
    r = env["api"].post(f"/v1/admin/users/{uid}/reset-password", headers=h(env))
    assert r.status_code == 200 and r.json()["password"]
    assert env["api"].get("/v1/me", headers=h(env, "approver")).status_code == 401   # sesi lama dicabut
    login = env["api"].post("/v1/auth/login", json={"email": "approver@u.id", "password": r.json()["password"]})
    assert login.status_code == 200


def test_telegram_id_set_and_clear(env):
    uid = env["ids"]["approver"]
    r = env["api"].patch(f"/v1/admin/users/{uid}", json={"telegram_user_id": 12345}, headers=h(env))
    assert r.json()["telegram_user_id"] == 12345
    r = env["api"].patch(f"/v1/admin/users/{uid}", json={"clear_telegram": True}, headers=h(env))
    assert r.json()["telegram_user_id"] is None
