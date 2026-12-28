"""Kelola user dari dashboard — KHUSUS admin (permintaan user 2026-12-28). Setara CLI `python -m app.api.users`.

    GET   /v1/admin/users                      daftar user (tanpa user sistem seperti Autopilot)
    POST  /v1/admin/users                      tambah user → password acak DITAMPILKAN SEKALI
    PATCH /v1/admin/users/{id}                 ubah role / aktif / nama / Telegram ID
    POST  /v1/admin/users/{id}/reset-password  password baru (sekali tampil) + cabut semua sesi

Pengaman: admin tidak bisa menurunkan role / menonaktifkan DIRI SENDIRI; minimal satu admin aktif harus tersisa;
user sistem (password_hash bukan scrypt) tidak bisa diubah. Menonaktifkan user / reset password mencabut semua
sesi dashboard-nya; perubahan role langsung berlaku (role dibaca dari DB tiap request). Semua tercatat di audit_log
(hanya ID & nilai role/aktif, tanpa data pribadi).
"""
from __future__ import annotations

import json
import re
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.db import pooled

from .auth import require_role
from .main import dsn
from .users import ROLES, add_user, reset_password

router = APIRouter()
admin_only = require_role("admin")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SYSTEM = "password_hash NOT LIKE 'scrypt$%%'"   # user sistem (Autopilot) — tidak tampil & tidak bisa diubah


def _view(row: tuple) -> dict[str, Any]:
    uid, name, email, role, tg, active, created = row
    return {"id": uid, "name": name, "email": email, "role": role, "telegram_user_id": tg, "active": active,
            "created_at": created.isoformat() if created else None}


_COLS = "id, name, email, role, telegram_user_id, active, created_at"


def _get(conn: psycopg.Connection, uid: int) -> tuple:
    row = conn.execute(f"SELECT {_COLS}, {SYSTEM} FROM users WHERE id = %s", (uid,)).fetchone()
    if row is None or row[-1]:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
    return row[:-1]


def _audit(conn: psycopg.Connection, actor: dict, action: str, uid: int, info: dict | None = None) -> None:
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                 "VALUES (%s, %s, 'user', %s, %s)", (f"user:{actor['id']}", action, uid, json.dumps(info or {})))


def _active_admins(conn: psycopg.Connection) -> int:
    return conn.execute(f"SELECT count(*) FROM users WHERE role = 'admin' AND active AND NOT ({SYSTEM})"
                        ).fetchone()[0]


@router.get("/v1/admin/users")
def list_users(_admin: dict = Depends(admin_only)) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        rows = conn.execute(f"SELECT {_COLS} FROM users WHERE NOT ({SYSTEM}) "
                            "ORDER BY active DESC, role, name").fetchall()
    return {"items": [_view(r) for r in rows]}


class NewUser(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=254)
    role: str
    telegram_user_id: int | None = Field(default=None, gt=0)


def _check_tg(conn: psycopg.Connection, tg: int | None, uid: int | None = None) -> None:
    if tg is not None and conn.execute("SELECT 1 FROM users WHERE telegram_user_id = %s AND id IS DISTINCT FROM %s",
                                       (tg, uid)).fetchone():
        raise HTTPException(status_code=409, detail={"error": "TELEGRAM_TAKEN"})


@router.post("/v1/admin/users")
def create_user(body: NewUser, admin: dict = Depends(admin_only)) -> dict[str, Any]:
    email = body.email.strip().lower()
    if not EMAIL.match(email):
        raise HTTPException(status_code=422, detail={"error": "BAD_EMAIL"})
    if body.role not in ROLES:
        raise HTTPException(status_code=422, detail={"error": "BAD_ROLE"})
    with pooled(dsn()) as conn:
        if conn.execute("SELECT 1 FROM users WHERE email = %s", (email,)).fetchone():
            raise HTTPException(status_code=409, detail={"error": "EMAIL_TAKEN"})
        _check_tg(conn, body.telegram_user_id)
        uid, password = add_user(conn, name=body.name.strip(), email=email, role=body.role,
                                 telegram_id=body.telegram_user_id, actor=f"user:{admin['id']}")
        return {"user": _view(_get(conn, uid)), "password": password}


class PatchUser(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    role: str | None = None
    active: bool | None = None
    telegram_user_id: int | None = Field(default=None, gt=0)
    clear_telegram: bool = False


@router.patch("/v1/admin/users/{uid}")
def update_user(uid: int, body: PatchUser, admin: dict = Depends(admin_only)) -> dict[str, Any]:
    if body.role is not None and body.role not in ROLES:
        raise HTTPException(status_code=422, detail={"error": "BAD_ROLE"})
    with pooled(dsn()) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(740000077)")   # satu perubahan user pada satu waktu (cek admin terakhir)
        cur = _get(conn, uid)
        _id, name, _email, role, tg, active, _c = cur
        self_edit = uid == admin["id"]
        if self_edit and ((body.role is not None and body.role != "admin") or body.active is False):
            raise HTTPException(status_code=409, detail={"error": "CANNOT_DEMOTE_SELF"})
        new_role = body.role if body.role is not None else role
        new_active = body.active if body.active is not None else active
        if role == "admin" and active and (new_role != "admin" or not new_active) and _active_admins(conn) <= 1:
            raise HTTPException(status_code=409, detail={"error": "LAST_ADMIN"})
        new_tg = None if body.clear_telegram else (body.telegram_user_id if body.telegram_user_id is not None else tg)
        _check_tg(conn, new_tg, uid)
        conn.execute("UPDATE users SET name = %s, role = %s, active = %s, telegram_user_id = %s, telegram_chat_id = %s "
                     "WHERE id = %s", ((body.name or name).strip(), new_role, new_active, new_tg, new_tg, uid))
        changes = {k: [o, n] for k, o, n in (("role", role, new_role), ("active", active, new_active)) if o != n}
        if new_tg != tg:
            changes["telegram"] = ["ada" if tg else None, "ada" if new_tg else None]
        if active and not new_active:   # nonaktif → putus semua sesi dashboard
            conn.execute("UPDATE auth_sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL", (uid,))
        if changes or (body.name and body.name.strip() != name):
            _audit(conn, admin, "user_update", uid, changes)
        return _view(_get(conn, uid))


@router.post("/v1/admin/users/{uid}/reset-password")
def admin_reset_password(uid: int, admin: dict = Depends(admin_only)) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        email = _get(conn, uid)[2]
        password = reset_password(conn, email, actor=f"user:{admin['id']}")
        if password is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
        return {"user": _view(_get(conn, uid)), "password": password}
