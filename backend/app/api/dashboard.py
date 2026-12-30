"""Endpoint dashboard (ARCHITECTURE §7: Approvals, Leads, daftar Content). Dipanggil BFF Next.js dengan
`Authorization: Bearer <access_token>`; path /v1/* internal (middleware `public_path_guard`).

Baca: semua role yang login (admin, approver, viewer). Tulis: admin + approver saja.
Keputusan approval memakai fungsi yang SAMA dengan Telegram (`decide_core`, `edit_approve_core`):
PENDING + belum kedaluwarsa + hash_prefix cocok + HMAC isi valid; trigger DB tetap lapis kedua.
Didaftarkan di main.py (include_router di akhir file).
"""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.db import pooled

from .auth import current_user, require_role
from .main import (_APPROVAL_SQL, _approval_view, _lead_summary, attach_reply_context, decide_core, dsn,
                   edit_approve_core)

router = APIRouter()
writer = require_role("admin", "approver")

APPROVAL_STATUSES = ("PENDING", "APPROVED", "REJECTED", "REVISION", "STALE", "SUPERSEDED", "EXPIRED")
LEAD_STAGES = ("NEW", "ENGAGED", "QUALIFIED", "NURTURING", "WON", "LOST")


def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None else None


# ------------------------------------------------------------------ approvals
@router.get("/v1/approvals")
def list_approvals(status: str = Query(default="PENDING"), subject_type: str | None = Query(default=None),
                   limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0, le=100_000),
                   _user: dict = Depends(current_user)) -> dict[str, Any]:
    if status not in APPROVAL_STATUSES:
        raise HTTPException(status_code=422, detail={"error": "BAD_STATUS"})
    where, args = ["a.status = %s"], [status]
    if subject_type:
        where.append("a.subject_type = %s")
        args.append(subject_type)
    # antrean PENDING: yang paling cepat kedaluwarsa di atas; status lain: terbaru di atas
    order = "a.expires_at ASC, a.id ASC" if status == "PENDING" else "a.id DESC"
    with pooled(dsn(), autocommit=True) as conn:
        rows = conn.execute(
            f"SELECT a.id, a.subject_type, a.subject_id, a.status, left(coalesce(a.payload_json->>'text', ''), 160), "
            f"a.risk_flags, a.edited_by_human, a.created_at, a.expires_at, u.name, a.decided_via, a.decided_at "
            f"FROM approvals a LEFT JOIN users u ON u.id = a.decided_by WHERE {' AND '.join(where)} "
            f"ORDER BY {order} LIMIT %s OFFSET %s", (*args, limit + 1, offset)).fetchall()
        counts = dict(conn.execute("SELECT status, count(*) FROM approvals GROUP BY status").fetchall())
    return {"items": [{"id": r[0], "subject_type": r[1], "subject_id": r[2], "status": r[3], "preview": r[4],
                       "risk_flags": list(r[5] or []), "edited_by_human": r[6], "created_at": _iso(r[7]),
                       "expires_at": _iso(r[8]), "decided_by": r[9], "decided_via": r[10],
                       "decided_at": _iso(r[11])} for r in rows[:limit]],
            "has_more": len(rows) > limit, "counts": {k: counts.get(k, 0) for k in APPROVAL_STATUSES}}


def conn_rows(sql: str, args: tuple) -> list[tuple]:
    with pooled(dsn(), autocommit=True) as conn:
        return conn.execute(sql, args).fetchall()


@router.get("/v1/approvals/{approval_id}")
def get_approval(approval_id: int, _user: dict = Depends(current_user)) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        row = conn.execute(_APPROVAL_SQL, (approval_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
        view = _approval_view(row)
        extra = conn.execute("SELECT created_at, decided_via, note, edited_by_human, supersedes_approval_id "
                             "FROM approvals WHERE id = %s", (approval_id,)).fetchone()
        view.update(created_at=_iso(extra[0]), decided_via=extra[1], note=extra[2], edited_by_human=extra[3],
                    supersedes_approval_id=extra[4])
        attach_reply_context(conn, view)
    return view


class WebDecideBody(BaseModel):
    decision: str = Field(pattern="^(approve|reject|revise)$")
    hash_prefix: str = Field(min_length=16, max_length=16)
    note: str | None = Field(default=None, max_length=2000)


@router.post("/v1/approvals/{approval_id}/decide")
def web_decide(approval_id: int, body: WebDecideBody, user: dict = Depends(writer)) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        return decide_core(conn, user, approval_id=approval_id, decision=body.decision,
                           hash_prefix=body.hash_prefix, note=body.note, via="web", telegram_user_id=None)


class WebEditBody(BaseModel):
    hash_prefix: str = Field(min_length=16, max_length=16)
    text: str = Field(min_length=1, max_length=2200)


@router.post("/v1/approvals/{approval_id}/edit-approve")
def web_edit_approve(approval_id: int, body: WebEditBody, user: dict = Depends(writer)) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        return edit_approve_core(conn, user, approval_id=approval_id, hash_prefix=body.hash_prefix,
                                 text=body.text, via="web", telegram_user_id=None)


# ------------------------------------------------------------------ leads
@router.get("/v1/leads")
def list_leads(stage: str | None = Query(default=None), assigned_to_me: bool = Query(default=False),
               limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0, le=100_000),
               user: dict = Depends(current_user)) -> dict[str, Any]:
    if stage is not None and stage not in LEAD_STAGES:
        raise HTTPException(status_code=422, detail={"error": "BAD_STAGE"})
    where, args = ["true"], []
    if stage:
        where.append("l.stage = %s")
        args.append(stage)
    if assigned_to_me:
        where.append("l.assigned_to = %s")
        args.append(user["id"])
    with pooled(dsn(), autocommit=True) as conn:
        # pesan masuk terbaru di atas (lead yang baru menghubungi paling penting)
        rows = conn.execute(
            f"SELECT l.id, l.username, l.intent, l.score, l.stage, l.assigned_to, u.name, l.last_inbound_at, "
            f"l.created_at, l.anonymized_at IS NOT NULL "
            f"FROM leads l LEFT JOIN users u ON u.id = l.assigned_to WHERE {' AND '.join(where)} "
            f"ORDER BY l.last_inbound_at DESC NULLS LAST, l.id DESC LIMIT %s OFFSET %s",
            (*args, limit + 1, offset)).fetchall()
        counts = dict(conn.execute("SELECT stage, count(*) FROM leads GROUP BY stage").fetchall())
    return {"items": [{"id": r[0], "username": r[1], "intent": r[2], "score": r[3], "stage": r[4],
                       "assigned_to": {"id": r[5], "name": r[6]} if r[5] else None,
                       "last_inbound_at": _iso(r[7]), "created_at": _iso(r[8]), "anonymized": r[9]}
                      for r in rows[:limit]],
            "has_more": len(rows) > limit, "counts": {k: counts.get(k, 0) for k in LEAD_STAGES}}


@router.get("/v1/leads/{lead_id}")
def get_lead(lead_id: int, _user: dict = Depends(current_user)) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        out = _lead_summary(conn, lead_id, n=100)
        if out is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
        row = conn.execute("SELECT l.assigned_to, u.name, l.last_inbound_at, l.won_at, l.created_at, "
                           "l.anonymized_at IS NOT NULL FROM leads l LEFT JOIN users u ON u.id = l.assigned_to "
                           "WHERE l.id = %s", (lead_id,)).fetchone()
    out.update(assigned_to={"id": row[0], "name": row[1]} if row[0] else None, last_inbound_at=_iso(row[2]),
               won_at=_iso(row[3]), created_at=_iso(row[4]), anonymized=row[5])
    return out


class LeadPatch(BaseModel):
    stage: str | None = None
    assigned_to: int | None = None
    unassign: bool = False


@router.patch("/v1/leads/{lead_id}")
def patch_lead(lead_id: int, body: LeadPatch, user: dict = Depends(writer)) -> dict[str, Any]:
    if body.stage is not None and body.stage not in LEAD_STAGES:
        raise HTTPException(status_code=422, detail={"error": "BAD_STAGE"})
    if body.stage is None and body.assigned_to is None and not body.unassign:
        raise HTTPException(status_code=422, detail={"error": "NOTHING_TO_UPDATE"})
    with pooled(dsn()) as conn:
        cur = conn.execute("SELECT stage, assigned_to, anonymized_at FROM leads WHERE id = %s FOR UPDATE",
                           (lead_id,)).fetchone()
        if cur is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
        if cur[2] is not None:
            raise HTTPException(status_code=409, detail={"error": "ANONYMIZED"})
        changes: dict[str, Any] = {}
        if body.stage is not None and body.stage != cur[0]:
            conn.execute("UPDATE leads SET stage = %s, won_at = CASE WHEN %s = 'WON' THEN now() ELSE NULL END "
                         "WHERE id = %s", (body.stage, body.stage, lead_id))
            changes["stage"] = [cur[0], body.stage]
        if body.unassign or body.assigned_to is not None:
            target = None if body.unassign else body.assigned_to
            if target is not None and conn.execute(
                    "SELECT 1 FROM users WHERE id = %s AND active AND role IN ('admin', 'approver') "
                    "AND password_hash LIKE 'scrypt$%%'", (target,)).fetchone() is None:
                raise HTTPException(status_code=422, detail={"error": "BAD_ASSIGNEE"})
            if target != cur[1]:
                conn.execute("UPDATE leads SET assigned_to = %s WHERE id = %s", (target, lead_id))
                changes["assigned_to"] = [cur[1], target]
        if changes:  # audit tanpa data pribadi: hanya ID & nilai stage
            conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                         "VALUES (%s, 'lead_update', 'lead', %s, %s)",
                         (f"user:{user['id']}", lead_id, json.dumps(changes)))
    return get_lead(lead_id, user)


@router.get("/v1/users/assignable")
def assignable_users(_user: dict = Depends(current_user)) -> dict[str, Any]:
    """Sales yang bisa ditugasi lead (user sistem seperti Autopilot tidak termasuk)."""
    rows = conn_rows("SELECT id, name, role FROM users WHERE active AND role IN ('admin', 'approver') "
                     "AND password_hash LIKE 'scrypt$%%' ORDER BY name", ())
    return {"items": [{"id": r[0], "name": r[1], "role": r[2]} for r in rows]}


# ------------------------------------------------------------------ content
@router.get("/v1/content")
def list_content(status: str | None = Query(default=None, max_length=32),
                 limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0, le=100_000),
                 _user: dict = Depends(current_user)) -> dict[str, Any]:
    where, args = ["c.status <> 'EVAL'"], []  # hasil uji massal (eval) tidak pernah tampil
    if status:
        where.append("c.status = %s")
        args.append(status)
    with pooled(dsn(), autocommit=True) as conn:
        rows = conn.execute(
            f"SELECT c.id, c.format, c.status, left(coalesce(c.caption, ''), 200), cardinality(c.asset_keys), "
            f"c.scheduled_at, c.ig_media_id, c.created_at, c.brief_id, coalesce(c.caption, ''), c.hashtags, "
            f"c.asset_keys, (SELECT b.media_kind FROM briefs b WHERE b.id = c.brief_id) "
            f"FROM content_items c WHERE {' AND '.join(where)} ORDER BY c.id DESC LIMIT %s OFFSET %s",
            (*args, limit + 1, offset)).fetchall()
        counts = dict(conn.execute("SELECT status, count(*) FROM content_items WHERE status <> 'EVAL' "
                                   "GROUP BY status").fetchall())
    return {"items": [{"id": r[0], "format": r[1], "status": r[2], "caption_preview": r[3], "images": r[4],
                       "scheduled_at": _iso(r[5]), "ig_media_id": r[6], "created_at": _iso(r[7]),
                       "brief_id": r[8], "caption": r[9], "hashtags": list(r[10] or []),
                       "asset_keys": list(r[11] or [])[:10], "media_kind": r[12] or "none"} for r in rows[:limit]],
            "has_more": len(rows) > limit, "counts": counts}


# ------------------------------------------------------------------ ringkasan (beranda)
@router.get("/v1/summary")
def summary(_user: dict = Depends(current_user)) -> dict[str, Any]:
    """Satu panggilan untuk beranda: antrean approval, lead per stage, konten per status, biaya bulan ini."""
    from .cost_summary import cost_summary
    with pooled(dsn(), autocommit=True) as conn:
        pending = conn.execute(
            "SELECT subject_type, count(*), min(expires_at) FROM approvals "
            "WHERE status = 'PENDING' AND expires_at > now() GROUP BY subject_type").fetchall()
        urgent = conn.execute(
            "SELECT id, subject_type, left(coalesce(payload_json->>'text', ''), 120), expires_at, risk_flags "
            "FROM approvals WHERE status = 'PENDING' AND expires_at > now() "
            "ORDER BY expires_at ASC, id ASC LIMIT 5").fetchall()
        stages = dict(conn.execute("SELECT stage, count(*) FROM leads WHERE anonymized_at IS NULL "
                                   "GROUP BY stage").fetchall())
        unassigned = conn.execute("SELECT count(*) FROM leads WHERE stage = 'QUALIFIED' AND assigned_to IS NULL "
                                  "AND anonymized_at IS NULL").fetchone()[0]
        content = dict(conn.execute("SELECT status, count(*) FROM content_items WHERE status <> 'EVAL' "
                                    "GROUP BY status").fetchall())
        published_30d = conn.execute("SELECT count(*) FROM content_items WHERE status = 'PUBLISHED' "
                                     "AND created_at > now() - interval '30 days'").fetchone()[0]
        cost = cost_summary(conn)
    return {
        "approvals": {"pending": sum(n for _t, n, _e in pending),
                      "by_type": {t: n for t, n, _e in pending},
                      "next_expiry": _iso(min((e for _t, _n, e in pending), default=None)),
                      "urgent": [{"id": i, "subject_type": t, "preview": pv, "expires_at": _iso(e),
                                  "risk_flags": list(f or [])} for i, t, pv, e, f in urgent]},
        "leads": {"by_stage": {k: stages.get(k, 0) for k in LEAD_STAGES}, "qualified_unassigned": unassigned},
        "content": {"by_status": content, "published_30d": published_30d},
        "cost": {"period": cost["period"], "budgets": cost["budgets"],
                 "month_total_idr": sum(g["cost_idr"] for g in cost["month_by_service"]),
                 "month_by_service": cost["month_by_service"]},
    }


# ------------------------------------------------------------------ usage: teks / gambar / video dipisah
@router.get("/v1/usage")
def usage(_user: dict = Depends(current_user)) -> dict[str, Any]:
    """Halaman Usage (MEDIA_ARCHITECTURE §8): biaya & kuantitas per jenis, budget, tren 30 hari, job media terakhir."""
    from .cost_summary import KIND_SQL, cost_summary
    with pooled(dsn(), autocommit=True) as conn:
        s = cost_summary(conn)
        daily = conn.execute(
            f"SELECT (created_at AT TIME ZONE 'Asia/Jakarta')::date, {KIND_SQL}, coalesce(sum(cost_idr), 0) "
            f"FROM usage_events WHERE created_at > now() - interval '30 days' AND kind = 'usage' "
            f"GROUP BY 1, 2 ORDER BY 1").fetchall()
        jobs = conn.execute(
            "SELECT id, kind, provider, model, status, cost_idr, content_id, created_at, finished_at, "
            "coalesce(params_json->>'seconds', ''), left(coalesce(error, ''), 160) "
            "FROM media_jobs ORDER BY id DESC LIMIT 20").fetchall()
    return {
        "period": s["period"], "budgets": s["budgets"], "by_kind": s["month_by_kind"], "fx": s["fx"],
        "month_by_model": s["month_by_service"],
        "daily": [{"date": d.isoformat(), "kind": k, "cost_idr": int(c)} for d, k, c in daily],
        "media_jobs": [{"id": r[0], "kind": r[1], "provider": r[2], "model": r[3], "status": r[4], "cost_idr": r[5],
                        "content_id": r[6], "created_at": _iso(r[7]), "finished_at": _iso(r[8]),
                        "seconds": int(r[9]) if r[9] else None, "error": r[10] or None} for r in jobs],
    }


# ------------------------------------------------------------------ media untuk pratinjau dashboard
_MEDIA_KEY = re.compile(r"^media/[0-9a-f]{64}\.(png|jpg|webp|mp4)$")
_MEDIA_TYPE = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "mp4": "video/mp4"}


@router.get("/v1/media")
def media_file(key: str = Query(max_length=120), _user: dict = Depends(current_user)):
    """Bytes aset (gambar/video) untuk pratinjau di dashboard. Key = hash isi (tidak bisa ditebak dari luar);
    hanya user login. Di-cache privat di browser (isi immutable)."""
    from fastapi.responses import Response
    from app.core.media import MediaError, media_store_from_env
    if not _MEDIA_KEY.match(key):
        raise HTTPException(status_code=422, detail={"error": "BAD_KEY"})
    try:
        data = media_store_from_env().get_bytes(key)
    except (MediaError, FileNotFoundError, KeyError):
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
    except Exception:  # noqa: BLE001 — storage tidak bisa dihubungi
        raise HTTPException(status_code=503, detail={"error": "STORAGE_UNAVAILABLE"})
    return Response(data, media_type=_MEDIA_TYPE[key.rsplit(".", 1)[1]],
                    headers={"Cache-Control": "private, max-age=86400, immutable", "X-Content-Type-Options": "nosniff"})
