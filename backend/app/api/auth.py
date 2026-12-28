"""Auth dashboard (ARCHITECTURE §7 Login, §8.4). Dipanggil oleh BFF Next.js (`web`) lewat jaringan internal;
cookie HttpOnly dipegang web, api hanya melihat token di body/header. Semua path /v1/* tetap internal
(middleware `public_path_guard`), jadi tidak bisa dipanggil langsung dari internet.

    POST /v1/auth/login    {email, password}   → access_token (JWT 15 menit) + refresh_token (7 hari)
    POST /v1/auth/refresh  {refresh_token}     → pasangan token baru (rotasi; token lama dipakai ulang → family dicabut)
    POST /v1/auth/logout   {refresh_token}     → family dicabut
    GET  /v1/me            Authorization: Bearer <access_token>

Password: scrypt (`app.api.users`; §8.4 menyebut Argon2id — scrypt dipilih sejak Fase 0 agar tanpa dependensi).
Secret: `jwt_signing_key` (env JWT_SIGNING_KEY atau file, minimal 32 karakter; lihat infra/secrets/README.md).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from typing import Any, Callable

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from app.core.db import pooled
from app.core.secrets import get_secret

from .users import hash_password, verify_password

router = APIRouter()

ACCESS_TTL_S = 15 * 60
REFRESH_TTL_S = 7 * 24 * 3600
MAX_FAILURES = 5
FAILURE_WINDOW = "15 minutes"
# hash scrypt asli untuk dibandingkan bila email tidak ada → waktu respons sama (tidak bocor email terdaftar)
_DUMMY_HASH = "scrypt$16384$8$1$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


def _dsn() -> str:
    return os.environ["API_DATABASE_URL"]


def _jwt_key() -> bytes:
    key = get_secret("jwt_signing_key")
    if len(key) < 32:
        raise RuntimeError("jwt_signing_key minimal 32 karakter")
    return key.encode()


# ------------------------------------------------------------------ JWT HS256 (tanpa dependensi)
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


_HEADER = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())


def encode_access(user_id: int, role: str, family_id: str, now: int | None = None) -> str:
    now = int(time.time()) if now is None else now
    body = _b64(json.dumps({"sub": str(user_id), "role": role, "sid": family_id,
                            "iat": now, "exp": now + ACCESS_TTL_S}, separators=(",", ":")).encode())
    sig = hmac.new(_jwt_key(), f"{_HEADER}.{body}".encode(), hashlib.sha256).digest()
    return f"{_HEADER}.{body}.{_b64(sig)}"


def decode_access(token: str) -> dict[str, Any] | None:
    """None bila format/tanda tangan/alg/kedaluwarsa tidak valid."""
    try:
        h, b, s = token.split(".")
        if json.loads(_unb64(h)) != {"alg": "HS256", "typ": "JWT"}:
            return None
        want = hmac.new(_jwt_key(), f"{h}.{b}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(want, _unb64(s)):
            return None
        claims = json.loads(_unb64(b))
        if not isinstance(claims.get("exp"), int) or claims["exp"] <= int(time.time()):
            return None
        return claims
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


# ------------------------------------------------------------------ helper sesi
def _sha(s: str) -> bytes:
    return hashlib.sha256(s.encode()).digest()


def _audit(conn: psycopg.Connection, action: str, user_id: int | None) -> None:
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id) VALUES ('web', %s, 'user', %s)",
                 (action, user_id))


def _issue(conn: psycopg.Connection, user: dict[str, Any], family_id: str, expires_at: Any = None) -> dict:
    """expires_at None = login baru (7 hari). Saat rotasi, umur family dipertahankan → login ulang tiap 7 hari."""
    refresh = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO auth_sessions (user_id, family_id, refresh_hash, expires_at) "
                 "VALUES (%s, %s, %s, COALESCE(%s::timestamptz, now() + make_interval(secs => %s)))",
                 (user["id"], family_id, _sha(refresh), expires_at, REFRESH_TTL_S))
    return {"access_token": encode_access(user["id"], user["role"], family_id),
            "refresh_token": refresh, "expires_in": ACCESS_TTL_S,
            "user": {"id": user["id"], "name": user["name"], "email": user["email"], "role": user["role"]}}


def _revoke_family(conn: psycopg.Connection, family_id: Any) -> None:
    conn.execute("UPDATE auth_sessions SET revoked_at = now() WHERE family_id = %s AND revoked_at IS NULL",
                 (family_id,))


def _unauthorized(error: str = "INVALID_CREDENTIALS") -> HTTPException:
    return HTTPException(status_code=401, detail={"error": error})


# ------------------------------------------------------------------ endpoint
class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class RefreshBody(BaseModel):
    refresh_token: str = Field(min_length=20, max_length=200)


@router.post("/v1/auth/login")
def login(body: LoginBody) -> dict[str, Any]:
    email = body.email.strip().lower()
    email_hash = _sha("login:" + email)
    with pooled(_dsn(), autocommit=True) as conn:
        fails = conn.execute(f"SELECT count(*) FROM auth_login_failures WHERE email_hash = %s "
                             f"AND at > now() - interval '{FAILURE_WINDOW}'", (email_hash,)).fetchone()[0]
        if fails >= MAX_FAILURES:
            raise HTTPException(status_code=429, detail={"error": "TOO_MANY_ATTEMPTS"})
        row = conn.execute("SELECT id, name, email, role, password_hash, active FROM users WHERE email = %s",
                           (email,)).fetchone()
        ok = verify_password(body.password, row[4] if row else _DUMMY_HASH)
        if not (row and ok and row[5]):
            conn.execute("INSERT INTO auth_login_failures (email_hash) VALUES (%s)", (email_hash,))
            _audit(conn, "login_failed", row[0] if row else None)
            raise _unauthorized()
        user = {"id": row[0], "name": row[1], "email": row[2], "role": row[3]}
        with conn.transaction():
            out = _issue(conn, user, str(uuid.uuid4()))
            _audit(conn, "login", user["id"])
        return out


@router.post("/v1/auth/refresh")
def refresh(body: RefreshBody) -> dict[str, Any]:
    h = _sha(body.refresh_token)
    out: dict[str, Any] | None = None
    # Jangan raise di dalam blok transaksi: pencabutan family harus ter-COMMIT walau request ditolak.
    with pooled(_dsn(), autocommit=True) as conn, conn.transaction():
        row = conn.execute(
            "UPDATE auth_sessions s SET rotated_at = now() FROM users u "
            "WHERE s.refresh_hash = %s AND s.user_id = u.id AND s.rotated_at IS NULL AND s.revoked_at IS NULL "
            "AND s.expires_at > now() RETURNING u.id, u.name, u.email, u.role, u.active, s.family_id, s.expires_at",
            (h,)).fetchone()
        if row is None:
            old = conn.execute("SELECT family_id, user_id, rotated_at FROM auth_sessions WHERE refresh_hash = %s",
                               (h,)).fetchone()
            if old is not None:
                _revoke_family(conn, old[0])
                if old[2] is not None:  # token yang sudah ditukar dipakai lagi → kemungkinan dicuri
                    _audit(conn, "refresh_reuse", old[1])
        elif not row[4]:
            _revoke_family(conn, row[5])
        else:
            user = {"id": row[0], "name": row[1], "email": row[2], "role": row[3]}
            out = _issue(conn, user, str(row[5]), expires_at=row[6])
    if out is None:
        raise _unauthorized("INVALID_REFRESH")
    return out


@router.post("/v1/auth/logout", status_code=204)
def logout(body: RefreshBody) -> Response:
    with pooled(_dsn(), autocommit=True) as conn, conn.transaction():
        old = conn.execute("SELECT family_id, user_id FROM auth_sessions WHERE refresh_hash = %s",
                           (_sha(body.refresh_token),)).fetchone()
        if old is not None:
            _revoke_family(conn, old[0])
            _audit(conn, "logout", old[1])
    return Response(status_code=204)


def current_user(authorization: str = Header(default="")) -> dict[str, Any]:
    """Dependency untuk semua endpoint dashboard. JWT valid + user masih aktif + sesi (family) belum dicabut,
    jadi nonaktifkan user / logout langsung berlaku tanpa menunggu access token kedaluwarsa."""
    claims = decode_access(authorization.removeprefix("Bearer ").strip())
    if claims is None:
        raise _unauthorized("INVALID_TOKEN")
    with pooled(_dsn(), autocommit=True) as conn:
        row = conn.execute(
            "SELECT u.id, u.name, u.email, u.role FROM users u WHERE u.id = %s AND u.active "
            "AND EXISTS (SELECT 1 FROM auth_sessions s WHERE s.family_id = %s AND s.user_id = u.id "
            "            AND s.revoked_at IS NULL)",
            (int(claims["sub"]), claims["sid"])).fetchone()
    if row is None:
        raise _unauthorized("INVALID_TOKEN")
    return {"id": row[0], "name": row[1], "email": row[2], "role": row[3]}


def require_role(*roles: str) -> Callable[..., dict[str, Any]]:
    def dep(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if user["role"] not in roles:
            raise HTTPException(status_code=403, detail={"error": "FORBIDDEN_ROLE"})
        return user
    return dep


class ChangePasswordBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


MIN_PASSWORD = 10


@router.post("/v1/auth/change-password")
def change_password(body: ChangePasswordBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """User mengganti password SENDIRI. Password lama wajib benar (gagal dihitung ke pembatas tebak password);
    sukses → semua sesi lama dicabut (perangkat lain logout) dan sesi baru diterbitkan untuk perangkat ini."""
    new = body.new_password
    if len(new) < MIN_PASSWORD:
        raise HTTPException(status_code=422, detail={"error": "PASSWORD_TOO_SHORT", "min": MIN_PASSWORD})
    if new.strip().lower() == user["email"]:
        raise HTTPException(status_code=422, detail={"error": "PASSWORD_WEAK"})
    email_hash = _sha("login:" + user["email"])
    out: dict[str, Any] | None = None
    error: str | None = None
    with pooled(_dsn(), autocommit=True) as conn:
        fails = conn.execute(f"SELECT count(*) FROM auth_login_failures WHERE email_hash = %s "
                             f"AND at > now() - interval '{FAILURE_WINDOW}'", (email_hash,)).fetchone()[0]
        if fails >= MAX_FAILURES:
            raise HTTPException(status_code=429, detail={"error": "TOO_MANY_ATTEMPTS"})
        stored = conn.execute("SELECT password_hash FROM users WHERE id = %s", (user["id"],)).fetchone()[0]
        if not verify_password(body.current_password, stored):
            conn.execute("INSERT INTO auth_login_failures (email_hash) VALUES (%s)", (email_hash,))
            _audit(conn, "password_change_failed", user["id"])
            error = "WRONG_PASSWORD"
        elif verify_password(new, stored):
            error = "SAME_PASSWORD"
        else:
            with conn.transaction():
                conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (hash_password(new), user["id"]))
                conn.execute("UPDATE auth_sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL",
                             (user["id"],))
                out = _issue(conn, user, str(uuid.uuid4()))
                _audit(conn, "password_changed", user["id"])
    if error == "WRONG_PASSWORD":
        raise HTTPException(status_code=400, detail={"error": error})
    if error:
        raise HTTPException(status_code=422, detail={"error": error})
    return out


@router.get("/v1/me")
def me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """User + jumlah approval menunggu (badge navigasi) — satu panggilan per halaman dashboard."""
    with pooled(_dsn(), autocommit=True) as conn:
        pending = conn.execute("SELECT count(*) FROM approvals WHERE status = 'PENDING' AND expires_at > now()"
                               ).fetchone()[0]
    return {**user, "pending_approvals": pending}
