"""CLI OAuth Instagram — dijalankan di dalam container ig-gateway (ARCHITECTURE.md §4.4).

Unified login (Meta App baru; dipakai bila env META_LOGIN_CONFIG_ID diset):
    python -m app.ig_gateway.oauth_cli start                 # cetak URL login Facebook (config_id)
    python -m app.ig_gateway.oauth_cli finish --code <CODE>  # tukar code -> system-user token (tidak kedaluwarsa)
  `finish` membaca akun IG yang dibagikan admin di dialog Meta, mendaftarkannya ke ig_accounts
  (login_path='facebook', brand tunggal atau --brand-id) dan menyimpan token terenkripsi.

Instagram login (app lama, tanpa META_LOGIN_CONFIG_ID): akun harus sudah terdaftar di ig_accounts;
long-lived token 60 hari; `refresh-due` dipanggil cron harian.

App secret: env META_APP_SECRET bila ada, kalau tidak diminta lewat input tersembunyi (tidak disimpan).
Halaman redirect /oauth/ig hanya MENAMPILKAN code untuk disalin.
Env: IGGW_DATABASE_URL (user app_iggw), META_APP_ID, IG_REDIRECT_URI. Secret: ig_fernet_keys.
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


def finish_unified(conn: psycopg.Connection, http: httpx.Client, *, app_id: str, app_secret: str, code: str,
                   brand_id: int | None = None) -> list[dict]:
    token, expires_at = ig.unified_exchange_code(http, app_id=app_id, app_secret=app_secret, code=code)
    accounts = ig.assigned_instagram_accounts(http, token)
    if not accounts:
        raise ig.OAuthError("tidak ada akun Instagram yang dibagikan saat login; ulangi dan pilih akun IG ARA")
    if brand_id is None:
        brands = [r[0] for r in conn.execute("SELECT id FROM brands ORDER BY id").fetchall()]
        if len(brands) != 1:
            raise ig.OAuthError(f"ada {len(brands)} brand; pilih dengan --brand-id")
        brand_id = brands[0]
    out = []
    for a in accounts:
        row = conn.execute(
            "INSERT INTO ig_accounts (brand_id, ig_user_id, username, login_path) VALUES (%s, %s, %s, 'facebook') "
            "ON CONFLICT (ig_user_id) DO UPDATE SET username = EXCLUDED.username, login_path = 'facebook' "
            "RETURNING id, active", (brand_id, a["id"], a["username"] or a["id"])).fetchone()
        save_token(conn, row[0], token, expires_at)
        conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id) "
                     "VALUES ('cli:ig_gateway', 'ig_token.connected', 'ig_account', %s)", (row[0],))
        out.append({"ig_account_id": row[0], "ig_user_id": a["id"], "username": a["username"],
                    "active": row[1], "expires_at": expires_at})
    return out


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
    f.add_argument("--brand-id", type=int)
    sub.add_parser("refresh-due")
    args = p.parse_args(argv)

    app_id = os.environ.get("META_APP_ID", "")
    config_id = os.environ.get("META_LOGIN_CONFIG_ID", "")
    if args.cmd == "start":
        if not app_id:
            sys.exit("set META_APP_ID")
        print("Buka URL ini di browser, setujui (pilih akun Instagram ARA), lalu salin code dari halaman /oauth/ig:\n")
        print(ig.unified_authorize_url(app_id, config_id, ig.new_state()) if config_id
              else ig.authorize_url(app_id, ig.new_state()))
        return 0

    with psycopg.connect(os.environ["IGGW_DATABASE_URL"], autocommit=True) as conn, httpx.Client(timeout=30) as http:
        if args.cmd == "finish":
            secret = os.environ.get("META_APP_SECRET") or getpass.getpass("Meta App Secret (tidak disimpan): ")
            if config_id:
                for a in finish_unified(conn, http, app_id=app_id, app_secret=secret, code=args.code,
                                        brand_id=args.brand_id):
                    exp = f"{a['expires_at']:%Y-%m-%d}" if a["expires_at"] else "tidak kedaluwarsa"
                    print(f"Terhubung: @{a['username']} (ig_user_id={a['ig_user_id']}, ig_account_id="
                          f"{a['ig_account_id']}{'' if a['active'] else ', NONAKTIF'}), token {exp}")
                return 0
            out = finish(conn, http, app_id=app_id, app_secret=secret, code=args.code)
            print(f"Terhubung: @{out['username']} (ig_account_id={out['ig_account_id']}), "
                  f"token berlaku sampai {out['expires_at']:%Y-%m-%d}")
        else:
            print("di-refresh:", refresh_due(conn, http))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
