"""CLI OAuth awal Instagram Login — dijalankan DI DALAM container ig-gateway (ARCHITECTURE.md §4.4).

    docker compose exec ig-gateway python -m app.ig_gateway.oauth_cli start
    docker compose exec -it ig-gateway python -m app.ig_gateway.oauth_cli finish --code <CODE>

- `start` mencetak URL izin. Admin membukanya, menyetujui, lalu Meta me-redirect ke
  https://agentsales.aratechnology.id/oauth/ig yang hanya MENAMPILKAN code.
- `finish` menukar code → long-lived token. App secret diminta lewat input tersembunyi (getpass),
  dipakai sekali, TIDAK disimpan. Akun yang terhubung harus sama dengan baris ig_accounts yang sudah
  didaftarkan admin (ig_user_id cocok), supaya tidak salah menghubungkan akun lain.
- `refresh-due` dipanggil cron harian di dalam ig-gateway.

Env: IGGW_DATABASE_URL (user app_iggw), META_APP_ID. Secret: ig_fernet_keys.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from datetime import datetime, timedelta, timezone

import httpx
import psycopg

from . import instagram_oauth as ig
from .tokens import TokenUnavailable, get_token, save_token

REFRESH_WITHIN = timedelta(days=14)


def finish(conn: psycopg.Connection, http: httpx.Client, *, app_id: str, app_secret: str, code: str) -> dict:
    short, user_id = ig.exchange_code(http, app_id=app_id, app_secret=app_secret, code=code)
    long_lived = ig.exchange_long_lived(http, app_secret=app_secret, short_token=short)
    profile = ig.me(http, long_lived.access_token)
    ig_user_id = str(profile.get("user_id") or user_id)
    row = conn.execute("SELECT id, username FROM ig_accounts WHERE ig_user_id = %s AND active",
                       (ig_user_id,)).fetchone()
    if row is None:
        raise ig.OAuthError(f"akun IG {profile.get('username')} ({ig_user_id}) belum terdaftar di ig_accounts; "
                            "minta admin mendaftarkannya dulu")
    save_token(conn, row[0], long_lived.access_token, long_lived.expires_at)
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id) "
                 "VALUES ('cli:ig_gateway', 'ig_token.connected', 'ig_account', %s)", (row[0],))
    return {"ig_account_id": row[0], "username": profile.get("username"), "expires_at": long_lived.expires_at}


def refresh_due(conn: psycopg.Connection, http: httpx.Client, *, within: timedelta = REFRESH_WITHIN,
                now: datetime | None = None, failed: list[int] | None = None) -> list[int]:
    """Refresh token yang kedaluwarsa dalam `within`. Mengembalikan id akun yang di-refresh;
    akun yang gagal ditambahkan ke `failed` (bila diberikan). Token lama dipertahankan bila gagal."""
    now = now or datetime.now(timezone.utc)
    ids = [r[0] for r in conn.execute(
        "SELECT ig_account_id FROM ig_tokens WHERE revoked_at IS NULL AND expires_at IS NOT NULL "
        "AND expires_at > %s AND expires_at <= %s", (now, now + within)).fetchall()]
    done = []
    for account_id in ids:
        try:
            new = ig.refresh(http, get_token(conn, account_id, now=now), now=now)
        except (ig.OAuthError, TokenUnavailable, httpx.HTTPError):
            if failed is not None:
                failed.append(account_id)
            continue  # notifikasi Telegram ditangani pemanggil (app/ig_gateway/cron.py)
        save_token(conn, account_id, new.access_token, new.expires_at)
        done.append(account_id)
    return done


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="oauth_cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start")
    f = sub.add_parser("finish")
    f.add_argument("--code", required=True)
    sub.add_parser("refresh-due")
    args = p.parse_args(argv)

    app_id = os.environ.get("META_APP_ID", "")
    if args.cmd == "start":
        if not app_id:
            sys.exit("set META_APP_ID")
        print("Buka URL ini di browser, setujui, lalu salin code dari halaman /oauth/ig:\n")
        print(ig.authorize_url(app_id, ig.new_state()))
        return 0

    with psycopg.connect(os.environ["IGGW_DATABASE_URL"], autocommit=True) as conn, httpx.Client(timeout=30) as http:
        if args.cmd == "finish":
            secret = getpass.getpass("Meta App Secret (tidak disimpan): ")
            out = finish(conn, http, app_id=app_id, app_secret=secret, code=args.code)
            print(f"Terhubung: @{out['username']} (ig_account_id={out['ig_account_id']}), "
                  f"token berlaku sampai {out['expires_at']:%Y-%m-%d}")
        else:
            print("di-refresh:", refresh_due(conn, http))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
