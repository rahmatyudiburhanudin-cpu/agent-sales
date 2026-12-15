"""Backup: pg_dump sungguhan sebagai app_backup (pg_read_all_data) → verifikasi → store → rotasi → restore."""
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

from app.ops.backup import DirStore, backup_once, run_and_report

pytestmark = pytest.mark.skipif(not shutil.which("pg_dump"), reason="pg_dump tidak ada di PATH")


@pytest.fixture()
def backup_dsn(pg_cluster, db):
    with psycopg.connect(pg_cluster["dsn"], autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname='app_backup'").fetchone():
            c.execute("CREATE ROLE app_backup LOGIN IN ROLE pg_read_all_data")
    db.execute("INSERT INTO brands (name) VALUES ('ARA Backup Test')")
    return f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_backup"


def test_backup_restore_roundtrip(backup_dsn, pg_cluster, tmp_path):
    store = DirStore(tmp_path / "store")
    r = backup_once(backup_dsn, store)
    assert r["key"].startswith("postgres/ara-") and r["size"] > 1000
    [(key, _, size)] = store.list()
    # restore ke database baru → data sama
    with psycopg.connect(pg_cluster["dsn"].replace("dbname=ara_test", "dbname=postgres"), autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS ara_restore")
        c.execute("CREATE DATABASE ara_restore")
    f = tmp_path / "dl.dump"
    store.get(key, f)
    subprocess.run(["pg_restore", "--no-owner", "--no-privileges", f"--dbname=host=127.0.0.1 port={pg_cluster['port']} "
                    "dbname=ara_restore user=postgres", str(f)], check=True, capture_output=True)
    with psycopg.connect(f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_restore user=postgres") as c:
        assert c.execute("SELECT name FROM brands").fetchone()[0] == "ARA Backup Test"


def test_backup_role_is_read_only(backup_dsn):
    with psycopg.connect(backup_dsn, autocommit=True) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("INSERT INTO brands (name) VALUES ('x')")


def test_rotation_keeps_recent(backup_dsn, tmp_path):
    store = DirStore(tmp_path)
    old = tmp_path / "postgres" / "ara-20250101-020000.dump"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"lama")
    import os
    ts = (datetime.now(timezone.utc) - timedelta(days=40)).timestamp()
    os.utime(old, (ts, ts))
    r = backup_once(backup_dsn, store, retention_days=30)
    assert r["removed"] == ["postgres/ara-20250101-020000.dump"]
    assert [k for k, _, _ in store.list()] == [r["key"]]


def test_failure_is_reported(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr("app.ops.backup._notify", lambda ev: sent.append(ev))
    ok = run_and_report("host=127.0.0.1 port=1 dbname=x user=app_backup password=rahasia", DirStore(tmp_path), 30)
    assert ok is False and sent[0]["kind"] == "backup_failed" and "rahasia" not in sent[0]["reason"]


def test_daily_schedule_retries_failed_backup():
    from zoneinfo import ZoneInfo

    from app.ops.backup import DailySchedule
    wib = ZoneInfo("Asia/Jakarta")
    s = DailySchedule(hour=2)
    t = datetime(2026, 12, 15, 1, 59, tzinfo=wib)
    assert not s.due(t)                                         # belum jam 02:00
    t = t.replace(hour=2, minute=0)
    assert s.due(t)
    s.record(t, False)                                          # gagal (mis. user DB belum ada)
    assert not s.due(t + timedelta(minutes=29))
    assert s.due(t + timedelta(minutes=30))                     # dicoba ulang 30 menit kemudian
    s.record(t + timedelta(minutes=30), False)
    s.record(t + timedelta(minutes=60), False)
    assert not s.due(t + timedelta(hours=5))                    # maks 3x per hari
    nxt = t + timedelta(days=1)
    assert s.due(nxt)                                           # hari berikutnya mulai lagi
    s.record(nxt, True)
    assert not s.due(nxt + timedelta(hours=1))                  # sukses → selesai hari itu
