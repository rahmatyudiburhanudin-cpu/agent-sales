"""lead forget + retensi terjadwal, dijalankan sebagai app_retention (trigger DB aktif)."""
import json

import pytest
from ara_common import payload_hash

from app.engine.retention import forget_lead, run_scheduled

KEY = b"k"


def _lead(db, ig, username, *, stage="NEW", age="0 days"):
    return db.execute("INSERT INTO leads (ig_account_id, username, stage, created_at) "
                      f"VALUES (%s,%s,%s, now() - interval '{age}') RETURNING id", (ig, username, stage)).fetchone()[0]


def _populate(db, seed, lead, tag, *, age="0 days"):
    db.execute("INSERT INTO lead_identities (lead_id, kind, external_id) VALUES (%s,'dm_sender',%s)",
               (lead, f"ext-{tag}"))
    for i, d in enumerate(("in", "out")):
        db.execute("INSERT INTO messages (lead_id, thread, direction, text, ig_message_id, created_at) "
                   f"VALUES (%s,'dm',%s,%s,%s, now() - interval '{age}')", (lead, d, f"pesan {tag} {d}", f"m-{tag}-{i}"))
    run = db.execute("INSERT INTO pipeline_runs (kind, lead_id, status) VALUES ('lead',%s,'DONE') RETURNING id",
                     (lead,)).fetchone()[0]
    db.execute("INSERT INTO run_steps (run_id, agent_role, status, input_json, output_json) "
               "VALUES (%s,'lead_responder','done','{\"pesan\":\"x\"}','{\"draf\":\"y\"}')", (run,))
    payload = {"action": "send_dm", "ig_account_id": "17841400000000001", "target": {"recipient_id": f"ext-{tag}"},
               "text": f"balasan {tag}", "asset_keys": []}
    db.execute("INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, status, note, expires_at) "
               "VALUES ('reply',%s,%s,%s,'PENDING','catatan', now() + interval '1 day')",
               (run, json.dumps(payload), payload_hash(payload, KEY)))
    return run


def _dump(db, lead):
    return {
        "username": db.execute("SELECT username FROM leads WHERE id=%s", (lead,)).fetchone()[0],
        "texts": [r[0] for r in db.execute("SELECT text FROM messages WHERE lead_id=%s", (lead,))],
        "ext": [r[0] for r in db.execute("SELECT external_id FROM lead_identities WHERE lead_id=%s", (lead,))],
        "steps": [r for r in db.execute("SELECT s.input_json, s.output_json FROM run_steps s "
                                        "JOIN pipeline_runs p ON p.id=s.run_id WHERE p.lead_id=%s", (lead,))],
        "approvals": [r for r in db.execute("SELECT a.payload_json->'text', a.payload_json->'target', a.note, "
                                            "a.status FROM approvals a JOIN pipeline_runs p ON p.id=a.subject_id "
                                            "WHERE a.subject_type='reply' AND p.lead_id=%s", (lead,))],
    }


def test_forget_lead_anonymizes_everything_including_won(seed, db, as_role):
    won = _lead(db, seed["ig"], "pelanggan_setia", stage="WON")
    other = _lead(db, seed["ig"], "lead_lain")
    _populate(db, seed, won, "a")
    _populate(db, seed, other, "b")

    counts = forget_lead(as_role("app_retention"), won)
    assert counts == {"messages": 2, "run_steps": 1, "approvals": 1, "lead_identities": 1, "leads": 1}
    d = _dump(db, won)
    assert d["username"] is None and d["texts"] == [None, None] and d["ext"] == [None]
    assert d["steps"] == [(None, None)]
    assert d["approvals"] == [(None, None, None, "PENDING")]          # status tidak berubah
    assert _dump(db, other)["username"] == "lead_lain"                 # lead lain tidak tersentuh

    kind, lead_id, rows = db.execute("SELECT kind, lead_id, rows_anonymized_json FROM retention_runs").fetchone()
    assert (kind, lead_id, rows["messages"]) == ("deletion_request", won, 2)
    audit = db.execute("SELECT action, subject_id, hashes_json::text FROM audit_log "
                       "WHERE action='lead_forget'").fetchone()
    assert audit[:2] == ("lead_forget", won) and "pesan" not in audit[2] and "pelanggan" not in audit[2]

    assert forget_lead(as_role("app_retention"), won)["messages"] == 0  # idempoten


def test_forget_unknown_lead(seed, as_role):
    with pytest.raises(LookupError):
        forget_lead(as_role("app_retention"), 999_999)


def test_scheduled_retention(seed, db, as_role):
    old = _lead(db, seed["ig"], "lama", age="400 days")
    _populate(db, seed, old, "old", age="400 days")
    old_won = _lead(db, seed["ig"], "lama_won", stage="WON", age="400 days")
    _populate(db, seed, old_won, "won", age="400 days")
    fresh = _lead(db, seed["ig"], "baru")
    run = _populate(db, seed, fresh, "new")
    db.execute("UPDATE run_steps SET started_at = now() - interval '100 days' WHERE run_id=%s", (run,))

    s = run_scheduled(as_role("app_retention"))
    assert s["leads_expired"] == 1 and s["run_steps"] == 2              # 1 dari lead lama + 1 step > 90 hari
    assert _dump(db, old)["username"] is None
    assert _dump(db, old_won)["username"] == "lama_won"                # WON tidak otomatis
    f = _dump(db, fresh)
    assert f["username"] == "baru" and f["texts"] == ["pesan new in", "pesan new out"] and f["steps"] == [(None, None)]
    assert db.execute("SELECT kind FROM retention_runs").fetchone()[0] == "scheduled"
    assert run_scheduled(as_role("app_retention"))["leads_expired"] == 0


def test_retention_role_cannot_bypass(seed, db, as_role):
    lead = _lead(db, seed["ig"], "x")
    _populate(db, seed, lead, "x")
    import psycopg
    with pytest.raises(psycopg.Error):
        as_role("app_retention").execute("UPDATE leads SET stage='WON', anonymized_at=now() WHERE id=%s", (lead,))
    with pytest.raises(psycopg.Error):
        as_role("app_retention").execute("DELETE FROM messages WHERE lead_id=%s", (lead,))


def test_worker_retention_job(seed, db, pg_cluster):
    from app.core.notify import ListPublisher
    from app.engine.worker import retention_job
    old = _lead(db, seed["ig"], "lama", age="400 days")
    _populate(db, seed, old, "old", age="400 days")
    pub = ListPublisher()
    ok = retention_job(f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_retention", pub)
    assert ok and pub.events == [] and _dump(db, old)["username"] is None
    bad = retention_job("host=127.0.0.1 port=1 dbname=x user=app_retention", pub)
    assert bad is False and pub.events[0]["kind"] == "retention_failed"
