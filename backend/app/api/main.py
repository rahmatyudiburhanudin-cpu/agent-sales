"""api (Fase 0: hanya endpoint internal untuk telegram-bot).

    uvicorn app.api.main:app --host 0.0.0.0 --port 8000

Endpoint internal (Authorization: Bearer <api_service_token>), dipanggil telegram-bot:
    GET /internal/telegram/me?telegram_user_id=…     → identitas user terdaftar
    GET /internal/telegram/cost?telegram_user_id=…   → ringkasan biaya (/cost)
Identitas dari `from_user.id` dicocokkan ke users.telegram_user_id (aktif). Yang tidak terdaftar → 403
dan dicatat di audit_log (tanpa teks pesan). Bot tidak punya akses DB (ARCHITECTURE.md §7).
Dashboard (login, approvals, leads) menyusul di Fase 1–2.
"""
from __future__ import annotations

import hmac
import os
from typing import Any

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query

from app.core.secrets import get_secret

from .cost_summary import cost_summary

app = FastAPI(title="ara api", docs_url=None, redoc_url=None, openapi_url=None)

COST_ROLES = {"admin", "approver", "viewer"}


def dsn() -> str:
    return os.environ["API_DATABASE_URL"]


def require_service_token(authorization: str = Header(default="")) -> None:
    expected = get_secret("api_service_token")
    given = authorization.removeprefix("Bearer ").strip()
    if not given or not hmac.compare_digest(given, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


def _telegram_user(conn: psycopg.Connection, telegram_user_id: int, action: str) -> dict[str, Any]:
    row = conn.execute("SELECT id, name, role FROM users WHERE telegram_user_id = %s AND active",
                       (telegram_user_id,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id) "
                     "VALUES ('telegram-bot', 'telegram_denied', 'telegram_user', %s)", (telegram_user_id,))
        raise HTTPException(status_code=403, detail={"error": "NOT_REGISTERED", "action": action})
    return {"id": row[0], "name": row[1], "role": row[2]}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/internal/telegram/me", dependencies=[Depends(require_service_token)])
def telegram_me(telegram_user_id: int = Query(...)) -> dict[str, Any]:
    with psycopg.connect(dsn(), autocommit=True) as conn:
        return _telegram_user(conn, telegram_user_id, "me")


@app.get("/internal/telegram/cost", dependencies=[Depends(require_service_token)])
def telegram_cost(telegram_user_id: int = Query(...)) -> dict[str, Any]:
    with psycopg.connect(dsn(), autocommit=True) as conn:
        user = _telegram_user(conn, telegram_user_id, "cost")
        if user["role"] not in COST_ROLES:
            raise HTTPException(status_code=403, detail={"error": "FORBIDDEN_ROLE"})
        return cost_summary(conn)
