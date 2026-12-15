"""Connection pool PostgreSQL per proses (psycopg_pool). Dipakai api & cost-gateway.

    with pooled(dsn, autocommit=True) as conn: ...    # pengganti psycopg.connect(dsn, autocommit=True)
    with pooled(dsn) as conn: ...                     # transaksi: commit di akhir blok, rollback bila error

Satu pool per (dsn, autocommit). Koneksi dicek sebelum dipakai (aman setelah DB restart).
Ukuran: DB_POOL_MAX (default 5) — Railway/Postgres kecil, jangan besar.
"""
from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg_pool import ConnectionPool

_pools: dict[tuple[str, bool], ConnectionPool] = {}
_lock = threading.Lock()


def get_pool(dsn: str, autocommit: bool) -> ConnectionPool:
    key = (dsn, autocommit)
    pool = _pools.get(key)
    if pool is None:
        with _lock:
            pool = _pools.get(key)
            if pool is None:
                pool = ConnectionPool(dsn, min_size=1, max_size=int(os.environ.get("DB_POOL_MAX", "5")),
                                      kwargs={"autocommit": autocommit}, check=ConnectionPool.check_connection,
                                      timeout=10, open=True, name=f"ara-{'ac' if autocommit else 'tx'}")
                _pools[key] = pool
    return pool


@contextmanager
def pooled(dsn: str, *, autocommit: bool = False) -> Iterator[psycopg.Connection]:
    with get_pool(dsn, autocommit).connection() as conn:
        yield conn


def close_all() -> None:
    with _lock:
        for p in _pools.values():
            p.close()
        _pools.clear()
