"""Kelola user (admin) lewat CLI, sebagai app_api. Belum ada halaman Settings di Fase 0.

    python -m app.api.users add --name "Matt" --email matt@contoh.id --role admin --telegram-id 6119971404
    python -m app.api.users list
    python -m app.api.users set-telegram --email matt@contoh.id --telegram-id 6119971404
    python -m app.api.users deactivate --email matt@contoh.id

`add` membuat password acak untuk login dashboard nanti (ditampilkan SEKALI, disimpan sebagai hash scrypt).
DSN: env API_DATABASE_URL (user app_api).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import os
import secrets
import sys

import psycopg

ROLES = ("admin", "approver", "viewer")
_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_N}${_R}${_P}${b64(salt)}${b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                         dklen=len(base64.b64decode(dk)))
    return hmac.compare_digest(got, base64.b64decode(dk))


def add_user(conn: psycopg.Connection, *, name: str, email: str, role: str,
             telegram_id: int | None) -> tuple[int, str]:
    if role not in ROLES:
        raise ValueError(f"role harus salah satu dari {ROLES}")
    password = secrets.token_urlsafe(12)
    uid = conn.execute(
        "INSERT INTO users (name, email, password_hash, role, telegram_user_id, telegram_chat_id) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (name, email.strip().lower(), hash_password(password), role, telegram_id, telegram_id)).fetchone()[0]
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id) "
                 "VALUES ('cli', 'user_add', 'user', %s)", (uid,))
    return uid, password


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.api.users")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("--name", required=True)
    a.add_argument("--email", required=True)
    a.add_argument("--role", required=True, choices=ROLES)
    a.add_argument("--telegram-id", type=int)
    sub.add_parser("list")
    t = sub.add_parser("set-telegram")
    t.add_argument("--email", required=True)
    t.add_argument("--telegram-id", type=int, required=True)
    d = sub.add_parser("deactivate")
    d.add_argument("--email", required=True)
    args = ap.parse_args(argv)

    with psycopg.connect(os.environ["API_DATABASE_URL"], autocommit=True) as conn:
        if args.cmd == "add":
            uid, pw = add_user(conn, name=args.name, email=args.email, role=args.role,
                               telegram_id=args.telegram_id)
            print(f"user #{uid} dibuat. Password dashboard (simpan, tidak ditampilkan lagi): {pw}")
        elif args.cmd == "list":
            for row in conn.execute("SELECT id, name, email, role, telegram_user_id, active FROM users ORDER BY id"):
                print(*row, sep=" | ")
        elif args.cmd == "set-telegram":
            n = conn.execute("UPDATE users SET telegram_user_id = %s, telegram_chat_id = %s WHERE email = %s",
                             (args.telegram_id, args.telegram_id, args.email.strip().lower())).rowcount
            print("diperbarui" if n else "email tidak ditemukan")
            return 0 if n else 1
        elif args.cmd == "deactivate":
            n = conn.execute("UPDATE users SET active = false WHERE email = %s",
                             (args.email.strip().lower(),)).rowcount
            print("dinonaktifkan" if n else "email tidak ditemukan")
            return 0 if n else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
