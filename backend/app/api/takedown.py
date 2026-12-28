"""Batalkan posting terjadwal / hapus postingan yang sudah terbit (migrasi 0013; keputusan user 2026-12-28).

- HANYA konten buatan sistem (baris content_items). Postingan manual di aplikasi Instagram tidak bisa disentuh.
- Cukup 1 orang (admin/approver) yang menekan konfirmasi; identitasnya dicatat sebagai decided_by + audit_log.
- Batal (SCHEDULED → CANCELLED): tidak menyentuh Instagram.
- Hapus (PUBLISHED): approval baru action 'delete_media' langsung APPROVED atas nama user → worker → ig-gateway
  (write-ahead publish_jobs) → DELETE ke Instagram. Status konten diubah worker: DELETING → DELETED / kembali PUBLISHED.

Fungsi inti dipakai endpoint Telegram (token service) dan dashboard (/v1, login JWT).
"""
from __future__ import annotations

import json
from typing import Any

import psycopg
from ara_common import payload_hash
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.core.db import pooled
from app.core.secrets import get_secret

from .auth import require_role
from .main import _approver, dsn, require_service_token

router = APIRouter()
writer = require_role("admin", "approver")
DELETE_WINDOW = "1 day"   # approval hapus kedaluwarsa bila worker tidak sempat menjalankannya


def find_content(conn: psycopg.Connection, ref: str) -> int:
    """`ref` = nomor konten (#12) atau media id Instagram (angka panjang). Media id yang tidak ada di
    content_items = postingan manual → ditolak."""
    ref = ref.strip().lstrip("#")
    if not ref.isdigit() or len(ref) > 30:
        raise HTTPException(status_code=422, detail={"error": "BAD_REF"})
    if len(ref) >= 10:
        row = conn.execute("SELECT id FROM content_items WHERE ig_media_id = %s", (ref,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_SYSTEM_CONTENT"})
        return row[0]
    row = conn.execute("SELECT id FROM content_items WHERE id = %s AND status <> 'EVAL'", (int(ref),)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
    return row[0]


def _pending_delete(conn: psycopg.Connection, content_id: int) -> bool:
    """Ada permintaan hapus yang masih berjalan (belum ada job, atau job belum selesai/gagal)."""
    return conn.execute(
        "SELECT 1 FROM approvals a LEFT JOIN publish_jobs j ON j.approval_id = a.id "
        "WHERE a.subject_type = 'content' AND a.subject_id = %s AND a.status = 'APPROVED' "
        "AND a.payload_json->>'action' = 'delete_media' AND a.expires_at > now() "
        "AND (j.id IS NULL OR j.send_state NOT IN ('FAILED', 'DELETED'))", (content_id,)).fetchone() is not None


def content_view(conn: psycopg.Connection, content_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT id, status, format, left(coalesce(caption, ''), 300), ig_media_id, scheduled_at "
                       "FROM content_items WHERE id = %s", (content_id,)).fetchone()
    cid, status, fmt, caption, media_id, sched = row
    deleting = status == "PUBLISHED" and _pending_delete(conn, cid)
    allowed = ("cancel" if status == "SCHEDULED" else
               "delete" if status == "PUBLISHED" and media_id and not deleting else None)
    return {"id": cid, "status": "DELETING" if deleting else status, "format": fmt, "caption": caption,
            "ig_media_id": media_id, "scheduled_at": sched.isoformat() if sched else None, "allowed": allowed}


def cancel_core(conn: psycopg.Connection, user: dict[str, Any], content_id: int, *, via: str) -> dict[str, Any]:
    """SCHEDULED → CANCELLED secara atomik. Worker yang sudah mulai memposting (PUBLISHING) menang → 409."""
    row = conn.execute("UPDATE content_items SET status = 'CANCELLED' WHERE id = %s AND status = 'SCHEDULED' "
                       "RETURNING id", (content_id,)).fetchone()
    if row is None:
        status = conn.execute("SELECT status FROM content_items WHERE id = %s", (content_id,)).fetchone()[0]
        raise HTTPException(status_code=409, detail={"error": "NOT_CANCELLABLE", "status": status})
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                 "VALUES (%s, 'content_cancel', 'content', %s, %s)",
                 (f"user:{user['id']}", content_id, json.dumps({"via": via})))
    return content_view(conn, content_id)


def delete_core(conn: psycopg.Connection, user: dict[str, Any], content_id: int, *, via: str,
                telegram_user_id: int | None) -> dict[str, Any]:
    """Konten PUBLISHED buatan sistem → approval delete_media APPROVED (decided_by = user). Satu permintaan aktif
    per konten; permintaan yang GAGAL boleh diulang."""
    row = conn.execute("SELECT status, ig_media_id FROM content_items WHERE id = %s FOR UPDATE",
                       (content_id,)).fetchone()
    status, media_id = row
    if status != "PUBLISHED" or not media_id:
        raise HTTPException(status_code=409, detail={"error": "NOT_DELETABLE", "status": status})
    if _pending_delete(conn, content_id):
        raise HTTPException(status_code=409, detail={"error": "ALREADY_DELETING"})
    acc = conn.execute(
        "SELECT payload_json->>'ig_account_id' FROM approvals WHERE subject_type = 'content' AND subject_id = %s "
        "AND status = 'APPROVED' AND payload_json->>'action' = 'publish_post' ORDER BY id DESC LIMIT 1",
        (content_id,)).fetchone()
    if acc is None or not acc[0]:
        raise HTTPException(status_code=409, detail={"error": "NO_PUBLISH_RECORD"})
    payload = {"action": "delete_media", "ig_account_id": acc[0], "ig_media_id": str(media_id),
               "content_id": content_id, "text": f"Hapus postingan konten #{content_id} dari Instagram"}
    h = payload_hash(payload, get_secret("payload_hmac_key").encode())
    aid = conn.execute(
        "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, status, decided_by, decided_via, "
        "telegram_user_id, decided_at, expires_at) VALUES ('content', %s, %s, %s, 'APPROVED', %s, %s, %s, now(), "
        f"now() + interval '{DELETE_WINDOW}') RETURNING id",
        (content_id, json.dumps(payload, ensure_ascii=False), h, user["id"], via, telegram_user_id)).fetchone()[0]
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                 "VALUES (%s, 'content_delete_requested', 'approval', %s, %s)",
                 (f"user:{user['id']}", aid, json.dumps({"payload_hash": h, "content_id": content_id, "via": via})))
    return {**content_view(conn, content_id), "approval_id": aid}


# ------------------------------------------------------------------ Telegram (token service, identitas from_user.id)
class TgBody(BaseModel):
    telegram_user_id: int


@router.get("/internal/telegram/content", dependencies=[Depends(require_service_token)])
def tg_content(ref: str = Query(max_length=40), telegram_user_id: int = Query(...)) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        _approver(conn, telegram_user_id, "content_view")
        return content_view(conn, find_content(conn, ref))


@router.post("/internal/telegram/content/{content_id}/cancel", dependencies=[Depends(require_service_token)])
def tg_cancel(content_id: int, body: TgBody) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        user = _approver(conn, body.telegram_user_id, "content_cancel")
        return cancel_core(conn, user, find_content(conn, str(content_id)), via="telegram")


@router.post("/internal/telegram/content/{content_id}/delete", dependencies=[Depends(require_service_token)])
def tg_delete(content_id: int, body: TgBody) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        user = _approver(conn, body.telegram_user_id, "content_delete")
        return delete_core(conn, user, find_content(conn, str(content_id)), via="telegram",
                           telegram_user_id=body.telegram_user_id)


# ------------------------------------------------------------------ dashboard
@router.post("/v1/content/{content_id}/cancel")
def web_cancel(content_id: int, user: dict = Depends(writer)) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        return cancel_core(conn, user, find_content(conn, str(content_id)), via="web")


@router.post("/v1/content/{content_id}/delete")
def web_delete(content_id: int, user: dict = Depends(writer)) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        return delete_core(conn, user, find_content(conn, str(content_id)), via="web", telegram_user_id=None)
