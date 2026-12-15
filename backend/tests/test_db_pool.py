"""Connection pool: koneksi dipakai ulang, transaksi commit/rollback benar."""
import pytest

from app.core.db import close_all, pooled


@pytest.fixture()
def dsn(pg_cluster, db):
    yield f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=postgres"
    close_all()


def test_connection_reused(dsn):
    with pooled(dsn, autocommit=True) as c:
        pid1 = c.execute("SELECT pg_backend_pid()").fetchone()[0]
    with pooled(dsn, autocommit=True) as c:
        pid2 = c.execute("SELECT pg_backend_pid()").fetchone()[0]
    assert pid1 == pid2                                     # tidak membuka koneksi baru tiap request


def test_transaction_commit_and_rollback(dsn, db):
    with pooled(dsn) as c:
        c.execute("INSERT INTO brands (name) VALUES ('commit')")
    with pytest.raises(RuntimeError):
        with pooled(dsn) as c:
            c.execute("INSERT INTO brands (name) VALUES ('rollback')")
            raise RuntimeError("gagal di tengah")
    assert [r[0] for r in db.execute("SELECT name FROM brands ORDER BY id")] == ["commit"]
