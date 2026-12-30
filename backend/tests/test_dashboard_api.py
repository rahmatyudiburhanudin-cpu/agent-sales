"""Endpoint dashboard /v1/*: role, keputusan approval lewat web (jalur sama dengan Telegram), leads, content."""
import json

import pytest
from ara_common import payload_hash
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.users import add_user

KEY = "h" * 64


@pytest.fixture()
def env(db, seed, pg_cluster, as_role, monkeypatch):
    monkeypatch.setenv("JWT_SIGNING_KEY", "j" * 40)
    monkeypatch.setenv("PAYLOAD_HMAC_KEY", KEY)
    monkeypatch.setenv("API_DATABASE_URL",
                       f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    api = TestClient(api_main.app)
    a = as_role("app_api")
    tokens, ids = {}, {}
    for role in ("admin", "approver", "viewer"):
        uid, pw = add_user(a, name=f"Web {role}", email=f"{role}@web.id", role=role, telegram_id=None)
        r = api.post("/v1/auth/login", json={"email": f"{role}@web.id", "password": pw})
        tokens[role], ids[role] = r.json()["access_token"], uid
    return {"api": api, "db": db, "seed": seed, "w": as_role("app_worker"), "tok": tokens, "uid": ids}


def hdr(env, role):
    return {"Authorization": f"Bearer {env['tok'][role]}"}


def pending(env, *, subject_type="content", text="Caption tes ARA", subject_id=1, flags="{}", days=1):
    p = {"action": "publish_post", "ig_account_id": "17841400000000001", "text": text, "asset_keys": []}
    aid = env["w"].execute(
        "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, risk_flags, status, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, 'PENDING', now() + make_interval(days => %s)) RETURNING id",
        (subject_type, subject_id, json.dumps(p), payload_hash(p, KEY.encode()), flags, days)).fetchone()[0]
    h = env["db"].execute("SELECT payload_hash FROM approvals WHERE id = %s", (aid,)).fetchone()[0]
    return aid, h[:16]


def bypass(env, sql, *args):
    """Ubah baris approval melewati trigger guard (simulasi DB dibobol / waktu berlalu) — khusus tes."""
    env["db"].execute("SET session_replication_role = replica")
    try:
        env["db"].execute(sql, args)
    finally:
        env["db"].execute("SET session_replication_role = DEFAULT")


# ------------------------------------------------------------------ akses
def test_requires_login(env):
    for path in ("/v1/approvals", "/v1/leads", "/v1/content", "/v1/approvals/1", "/v1/users/assignable"):
        assert env["api"].get(path).status_code == 401


def test_viewer_reads_but_cannot_decide(env):
    aid, hp = pending(env)
    assert env["api"].get("/v1/approvals", headers=hdr(env, "viewer")).status_code == 200
    r = env["api"].post(f"/v1/approvals/{aid}/decide", json={"decision": "approve", "hash_prefix": hp},
                        headers=hdr(env, "viewer"))
    assert r.status_code == 403
    r = env["api"].patch(f"/v1/leads/{env['seed']['lead']}", json={"stage": "WON"}, headers=hdr(env, "viewer"))
    assert r.status_code == 403


# ------------------------------------------------------------------ approvals
def test_list_pending_ordered_by_expiry(env):
    late, _ = pending(env, text="nanti", days=3)
    soon, _ = pending(env, text="segera", days=1)
    items = env["api"].get("/v1/approvals", headers=hdr(env, "viewer")).json()["items"]
    assert [i["id"] for i in items] == [soon, late]
    assert items[0]["preview"] == "segera" and items[0]["status"] == "PENDING"
    assert env["api"].get("/v1/approvals?status=BOHONG", headers=hdr(env, "viewer")).status_code == 422


def test_web_approve_records_web_and_audit(env):
    aid, hp = pending(env)
    r = env["api"].post(f"/v1/approvals/{aid}/decide", json={"decision": "approve", "hash_prefix": hp},
                        headers=hdr(env, "approver"))
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"
    row = env["db"].execute("SELECT decided_via, decided_by, telegram_user_id FROM approvals WHERE id=%s",
                            (aid,)).fetchone()
    assert row == ("web", env["uid"]["approver"], None)
    audit = env["db"].execute("SELECT actor, hashes_json FROM audit_log WHERE action='approval_approve'").fetchone()
    assert audit[0] == f"user:{env['uid']['approver']}" and audit[1]["via"] == "web"
    # keputusan kedua ditolak
    r = env["api"].post(f"/v1/approvals/{aid}/decide", json={"decision": "reject", "hash_prefix": hp},
                        headers=hdr(env, "admin"))
    assert r.status_code == 409 and r.json()["detail"]["error"] == "ALREADY_DECIDED"


def test_web_decide_same_guards_as_telegram(env):
    aid, hp = pending(env)
    bad = env["api"].post(f"/v1/approvals/{aid}/decide", json={"decision": "approve", "hash_prefix": "0" * 16},
                          headers=hdr(env, "approver"))
    assert bad.json()["detail"]["error"] == "HASH_MISMATCH"
    # isi diubah langsung di DB (penyerang mematikan trigger) → HMAC tidak cocok
    bypass(env, "UPDATE approvals SET payload_json = jsonb_set(payload_json, '{text}', '\"palsu\"') "
                "WHERE id=%s", aid)
    r = env["api"].post(f"/v1/approvals/{aid}/decide", json={"decision": "approve", "hash_prefix": hp},
                        headers=hdr(env, "approver"))
    assert r.json()["detail"]["error"] == "PAYLOAD_TAMPERED"
    revise = env["api"].post(f"/v1/approvals/{aid}/decide", json={"decision": "revise", "hash_prefix": hp},
                             headers=hdr(env, "approver"))
    assert revise.json()["detail"]["error"] == "NOTE_REQUIRED"


def test_web_decide_expired(env):
    aid, hp = pending(env)
    bypass(env, "UPDATE approvals SET expires_at = now() - interval '1 minute' WHERE id=%s", aid)
    r = env["api"].post(f"/v1/approvals/{aid}/decide", json={"decision": "approve", "hash_prefix": hp},
                        headers=hdr(env, "approver"))
    assert r.json()["detail"]["error"] == "EXPIRED"


def test_web_edit_approve(env):
    aid, hp = pending(env)
    r = env["api"].post(f"/v1/approvals/{aid}/edit-approve", json={"hash_prefix": hp, "text": "  Caption baru  "},
                        headers=hdr(env, "admin"))
    assert r.status_code == 200
    new = r.json()
    assert new["status"] == "APPROVED" and new["payload"]["text"] == "Caption baru"
    old = env["db"].execute("SELECT status FROM approvals WHERE id=%s", (aid,)).fetchone()[0]
    assert old == "SUPERSEDED"
    row = env["db"].execute("SELECT decided_via, edited_by_human, supersedes_approval_id FROM approvals WHERE id=%s",
                            (new["id"],)).fetchone()
    assert row == ("web", True, aid)


def test_web_edit_banned_claim(env):
    env["db"].execute("UPDATE brands SET banned_claims = '{termurah}'")
    aid, hp = pending(env)
    r = env["api"].post(f"/v1/approvals/{aid}/edit-approve", json={"hash_prefix": hp, "text": "Kami TERMURAH"},
                        headers=hdr(env, "admin"))
    assert r.status_code == 422 and r.json()["detail"]["error"] == "BANNED_CLAIM"


def test_approval_detail_with_reply_context(env):
    lead = env["seed"]["lead"]
    env["db"].execute("INSERT INTO messages (lead_id, thread, direction, text, ig_message_id) "
                      "VALUES (%s, 'dm', 'in', 'Halo, berapa harga Corevo?', 'm1')", (lead,))
    run = env["w"].execute("INSERT INTO pipeline_runs (kind, lead_id, status) VALUES ('lead', %s, 'DRAFTING') "
                           "RETURNING id", (lead,)).fetchone()[0]
    aid, _ = pending(env, subject_type="reply", subject_id=run)
    d = env["api"].get(f"/v1/approvals/{aid}", headers=hdr(env, "viewer")).json()
    assert d["subject_type"] == "reply" and d["context"]["username"] == "budi_customer"
    assert d["context"]["messages"][-1]["text"] == "Halo, berapa harga Corevo?"
    assert d["decided_via"] is None and d["edited_by_human"] is False
    assert env["api"].get("/v1/approvals/999999", headers=hdr(env, "viewer")).status_code == 404


# ------------------------------------------------------------------ leads
def test_leads_list_detail_and_patch(env):
    lead = env["seed"]["lead"]
    items = env["api"].get("/v1/leads", headers=hdr(env, "viewer")).json()["items"]
    assert [i["id"] for i in items] == [lead] and items[0]["stage"] == "NEW"

    r = env["api"].patch(f"/v1/leads/{lead}", json={"stage": "WON", "assigned_to": env["uid"]["approver"]},
                         headers=hdr(env, "approver"))
    assert r.status_code == 200
    body = r.json()
    assert body["stage"] == "WON" and body["won_at"] and body["assigned_to"]["id"] == env["uid"]["approver"]
    audit = env["db"].execute("SELECT hashes_json FROM audit_log WHERE action='lead_update'").fetchone()[0]
    assert audit == {"stage": ["NEW", "WON"], "assigned_to": [None, env["uid"]["approver"]]}

    mine = env["api"].get("/v1/leads?assigned_to_me=true", headers=hdr(env, "approver")).json()["items"]
    assert [i["id"] for i in mine] == [lead]
    assert env["api"].get("/v1/leads?stage=WON", headers=hdr(env, "viewer")).json()["items"]

    r = env["api"].patch(f"/v1/leads/{lead}", json={"stage": "NURTURING", "unassign": True},
                         headers=hdr(env, "admin"))
    assert r.json()["won_at"] is None and r.json()["assigned_to"] is None


def test_lead_patch_rejects_bad_input(env):
    lead = env["seed"]["lead"]
    for body, err in [({"stage": "MENANG"}, "BAD_STAGE"), ({}, "NOTHING_TO_UPDATE"),
                      ({"assigned_to": env["uid"]["viewer"]}, "BAD_ASSIGNEE"),
                      ({"assigned_to": env["seed"]["approver"]}, "BAD_ASSIGNEE")]:  # tanpa password = bukan user dashboard
        r = env["api"].patch(f"/v1/leads/{lead}", json=body, headers=hdr(env, "admin"))
        assert r.status_code == 422 and r.json()["detail"]["error"] == err, body
    # gagal di tengah → tidak ada yang berubah (satu transaksi)
    r = env["api"].patch(f"/v1/leads/{lead}", json={"stage": "WON", "assigned_to": env["uid"]["viewer"]},
                         headers=hdr(env, "admin"))
    assert r.status_code == 422
    assert env["db"].execute("SELECT stage FROM leads WHERE id=%s", (lead,)).fetchone()[0] == "NEW"
    env["db"].execute("UPDATE leads SET anonymized_at = now() WHERE id=%s", (lead,))
    r = env["api"].patch(f"/v1/leads/{lead}", json={"stage": "WON"}, headers=hdr(env, "admin"))
    assert r.status_code == 409


def test_assignable_excludes_system_and_viewer(env):
    names = [u["name"] for u in env["api"].get("/v1/users/assignable", headers=hdr(env, "viewer")).json()["items"]]
    assert sorted(names) == ["Web admin", "Web approver"]


# ------------------------------------------------------------------ content
def test_content_list_hides_eval(env):
    w = env["w"]
    for status, cap in [("SCHEDULED", "Post A"), ("EVAL", "uji massal"), ("PUBLISHED", "Post B")]:
        w.execute("INSERT INTO content_items (format, caption, status) VALUES ('feed', %s, %s)", (cap, status))
    items = env["api"].get("/v1/content", headers=hdr(env, "viewer")).json()["items"]
    assert [i["caption_preview"] for i in items] == ["Post B", "Post A"]
    only = env["api"].get("/v1/content?status=PUBLISHED", headers=hdr(env, "viewer")).json()["items"]
    assert [i["status"] for i in only] == ["PUBLISHED"]


# ------------------------------------------------------------------ paginasi, jumlah, ringkasan
def test_pagination_offset_and_counts(env):
    ids = [pending(env, text=f"item {i}", days=i + 1)[0] for i in range(3)]
    p1 = env["api"].get("/v1/approvals?limit=2", headers=hdr(env, "viewer")).json()
    assert [i["id"] for i in p1["items"]] == ids[:2] and p1["has_more"] is True
    p2 = env["api"].get("/v1/approvals?limit=2&offset=2", headers=hdr(env, "viewer")).json()
    assert [i["id"] for i in p2["items"]] == ids[2:] and p2["has_more"] is False
    assert p1["counts"]["PENDING"] == 3 and p1["counts"]["APPROVED"] == 0
    leads = env["api"].get("/v1/leads", headers=hdr(env, "viewer")).json()
    assert leads["counts"]["NEW"] == 1 and leads["has_more"] is False


def test_content_full_caption_and_counts(env):
    long = "A" * 900
    env["w"].execute("INSERT INTO content_items (format, caption, hashtags, status) "
                     "VALUES ('feed', %s, '{#ara,#corevo}', 'SCHEDULED')", (long,))
    body = env["api"].get("/v1/content", headers=hdr(env, "viewer")).json()
    item = body["items"][0]
    assert len(item["caption_preview"]) == 200 and item["caption"] == long
    assert item["hashtags"] == ["#ara", "#corevo"] and body["counts"] == {"SCHEDULED": 1}


def test_me_has_pending_badge_ignoring_expired(env):
    pending(env)
    old, _ = pending(env)
    bypass(env, "UPDATE approvals SET expires_at = now() - interval '1 minute' WHERE id=%s", old)
    assert env["api"].get("/v1/me", headers=hdr(env, "viewer")).json()["pending_approvals"] == 1


def test_summary(env):
    soon, _ = pending(env, subject_type="reply", text="balas segera", days=1)
    pending(env, text="konten nanti", days=3)
    env["db"].execute("UPDATE leads SET stage = 'QUALIFIED'")
    env["w"].execute("INSERT INTO content_items (format, caption, status) VALUES ('feed','x','PUBLISHED'), "
                     "('feed','y','EVAL')")
    s = env["api"].get("/v1/summary", headers=hdr(env, "viewer")).json()
    assert s["approvals"]["pending"] == 2 and s["approvals"]["by_type"] == {"reply": 1, "content": 1}
    assert s["approvals"]["urgent"][0]["id"] == soon and s["approvals"]["urgent"][0]["preview"] == "balas segera"
    assert s["leads"]["by_stage"]["QUALIFIED"] == 1 and s["leads"]["qualified_unassigned"] == 1
    assert s["content"]["by_status"] == {"PUBLISHED": 1} and s["content"]["published_30d"] == 1
    assert s["cost"]["month_total_idr"] == 0 and "budgets" in s["cost"]
    assert env["api"].get("/v1/summary").status_code == 401


def test_usage_split_by_kind(env):
    db = env["db"]
    for svc, model, unit, qty, idr in [("deepseek", "m", None, None, 30), ("seedream", "fake-image", "image", 2, 1140),
                                       ("seedance", "fake-video", "video_token", 216000, 10246)]:
        db.execute("INSERT INTO usage_events (service, model, unit, quantity, input_tokens, output_tokens, cost_usd, "
                   "fx_rate, fx_markup, cost_idr) VALUES (%s,%s,%s,%s,%s,%s,0.01,18420,0.03,%s)",
                   (svc, model, unit, qty, 100 if unit is None else None, 50 if unit is None else None, idr))
    db.execute("INSERT INTO media_jobs (kind, provider, model, status, prompt_hash, params_json, cost_idr) "
               "VALUES ('video','fake','fake-video','SUCCEEDED','h','{\"seconds\": 10}', 10246)")
    u = env["api"].get("/v1/usage", headers=hdr(env, "viewer")).json()
    k = {x["kind"]: x for x in u["by_kind"]}
    assert k["llm"]["cost_idr"] == 30 and k["llm"]["input_tokens"] == 100 and k["llm"]["output_tokens"] == 50
    assert k["image"]["cost_idr"] == 1140 and k["image"]["images"] == 2
    assert k["video"]["cost_idr"] == 10246 and k["video"]["video_seconds"] == 10
    assert {d["kind"] for d in u["daily"]} == {"llm", "image", "video"}
    assert u["media_jobs"][0]["kind"] == "video" and u["media_jobs"][0]["seconds"] == 10
    assert env["api"].get("/v1/usage").status_code == 401


def test_media_preview_endpoint(env, tmp_path, monkeypatch):
    from app.core.media import DirMediaStore
    from app.cost_gateway.media import fake_png
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    store = DirMediaStore(tmp_path)
    key = store.put_bytes(fake_png("x"))
    import app.core.media as m
    monkeypatch.setattr(m, "media_store_from_env", lambda: store)
    r = env["api"].get("/v1/media", params={"key": key}, headers=hdr(env, "viewer"))
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content.startswith(b"\x89PNG")
    assert "immutable" in r.headers["cache-control"]
    assert env["api"].get("/v1/media", params={"key": "../etc/passwd"}, headers=hdr(env, "viewer")).status_code == 422
    missing = "media/" + "0" * 64 + ".png"
    assert env["api"].get("/v1/media", params={"key": missing}, headers=hdr(env, "viewer")).status_code == 404
    assert env["api"].get("/v1/media", params={"key": key}).status_code == 401


def test_script_approval_has_video_estimate(env):
    db = env["db"]
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES (current_date, 18420)")
    db.execute("INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) "
               "VALUES ('seedance','fake-video','video_token','per_1m',2.50, now() - interval '1 day')")
    aid, _hp = pending(env, subject_type="script", text="naskah presenter")
    bypass(env, "UPDATE approvals SET payload_json = payload_json || '{\"seconds\": 10}' WHERE id=%s", aid)
    d = env["api"].get(f"/v1/approvals/{aid}", headers=hdr(env, "viewer")).json()
    # 10 dtk × 21.600 token × $2,5/1M = $0,54 × 18420 × 1,03 = 10.245,2 → 10.246
    assert d["video_estimate"] == {"seconds": 10, "est_cost_idr": 10246}
