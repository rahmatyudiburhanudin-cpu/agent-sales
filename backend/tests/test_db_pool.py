"""Connection pool: koneksi dipakai ulang, transaksi commit/rollback benar."""
import pytest

from app.core.db import close_all, pooled


@pytest.fixture()
def dsn(pg_cluster, db):
    yield f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=postgres"
    close_all()


def test_connection_reused(dsn):
    pids = set()
    for _ in range(20):
        with pooled(dsn, autocommit=True) as c:
            pids.add(c.execute("SELECT pg_backend_pid()").fetchone()[0])
    assert len(pids) <= 2                                   # 20 request ≠ 20 koneksi baru


def test_transaction_commit_and_rollback(dsn, db):
    with pooled(dsn) as c:
        c.execute("INSERT INTO brands (name) VALUES ('commit')")
    with pytest.raises(RuntimeError):
        with pooled(dsn) as c:
            c.execute("INSERT INTO brands (name) VALUES ('rollback')")
            raise RuntimeError("gagal di tengah")
    assert [r[0] for r in db.execute("SELECT name FROM brands ORDER BY id")] == ["commit"]
