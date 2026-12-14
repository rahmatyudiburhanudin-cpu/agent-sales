"""Penyimpanan token Instagram terenkripsi (ARCHITECTURE.md §4.4).

Token disimpan di tabel ig_tokens sebagai ciphertext Fernet. Kuncinya (secret `ig_fernet_keys`,
beberapa kunci dipisah koma, kunci AKTIF di depan) hanya di-mount ke ig-gateway.
MultiFernet: dekripsi mencoba semua kunci; enkripsi selalu memakai kunci pertama → rotasi tanpa downtime.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import psycopg
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.secrets import get_secret


class TokenUnavailable(RuntimeError):
    """Token tidak ada, dicabut, kedaluwarsa, atau tidak bisa didekripsi."""


def _keys(raw: str | None = None) -> list[bytes]:
    raw = raw if raw is not None else get_secret("ig_fernet_keys")
    keys = [k.strip().encode() for k in raw.split(",") if k.strip()]
    if not keys:
        raise TokenUnavailable("ig_fernet_keys kosong")
    return keys


def fernet(raw: str | None = None) -> MultiFernet:
    return MultiFernet([Fernet(k) for k in _keys(raw)])


def active_key_id(raw: str | None = None) -> str:
    """Sidik jari kunci aktif (bukan kuncinya), untuk mencatat kunci mana yang mengenkripsi."""
    return hashlib.sha256(_keys(raw)[0]).hexdigest()[:12]


def save_token(conn: psycopg.Connection, ig_account_id: int, token: str, expires_at: datetime | None,
               *, keys: str | None = None) -> None:
    ciphertext = fernet(keys).encrypt(token.encode()).decode()
    conn.execute(
        """INSERT INTO ig_tokens (ig_account_id, ciphertext, key_id, expires_at, refreshed_at, revoked_at)
           VALUES (%s, %s, %s, %s, now(), NULL)
           ON CONFLICT (ig_account_id) DO UPDATE
             SET ciphertext = EXCLUDED.ciphertext, key_id = EXCLUDED.key_id,
                 expires_at = EXCLUDED.expires_at, refreshed_at = now(), revoked_at = NULL""",
        (ig_account_id, ciphertext, active_key_id(keys), expires_at),
    )


def get_token(conn: psycopg.Connection, ig_account_id: int, *, keys: str | None = None,
              now: datetime | None = None) -> str:
    row = conn.execute("SELECT ciphertext, expires_at, revoked_at FROM ig_tokens WHERE ig_account_id = %s",
                       (ig_account_id,)).fetchone()
    if row is None:
        raise TokenUnavailable(f"belum ada token untuk akun IG {ig_account_id} (jalankan OAuth CLI)")
    ciphertext, expires_at, revoked_at = row
    if revoked_at is not None:
        raise TokenUnavailable(f"token akun IG {ig_account_id} sudah dicabut")
    if expires_at is not None and expires_at <= (now or datetime.now(timezone.utc)):
        raise TokenUnavailable(f"token akun IG {ig_account_id} kedaluwarsa {expires_at:%Y-%m-%d}")
    try:
        return fernet(keys).decrypt(ciphertext.encode()).decode()
    except InvalidToken as e:
        raise TokenUnavailable("token tidak bisa didekripsi (kunci Fernet tidak cocok)") from e


def mark_revoked(conn: psycopg.Connection, ig_account_id: int) -> None:
    conn.execute("UPDATE ig_tokens SET revoked_at = now() WHERE ig_account_id = %s", (ig_account_id,))


def rotate_all(conn: psycopg.Connection, *, keys: str | None = None) -> int:
    """Enkripsi ulang semua token dengan kunci aktif (setelah kunci baru ditaruh di depan)."""
    mf = fernet(keys)
    kid = active_key_id(keys)
    rows = conn.execute("SELECT ig_account_id, ciphertext FROM ig_tokens WHERE key_id <> %s", (kid,)).fetchall()
    for account_id, ciphertext in rows:
        conn.execute("UPDATE ig_tokens SET ciphertext = %s, key_id = %s WHERE ig_account_id = %s",
                     (mf.rotate(ciphertext.encode()).decode(), kid, account_id))
    return len(rows)
