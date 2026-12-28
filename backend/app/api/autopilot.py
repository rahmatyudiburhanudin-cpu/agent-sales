"""Autopilot balasan lead (keputusan user 2026-12-17) — endpoint internal api.

Keputusan otomatis tetap ditulis api_role (trigger DB tidak dilonggarkan) atas nama user sistem "Autopilot"
(decided_via = 'auto_policy'). api MEMERIKSA ULANG semua syarat secara independen; worker hanya mengusulkan.
Didaftarkan di main.py (include_router di akhir file).
"""
from __future__ import annotations

import hmac
import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from ara_common import verify_payload_hash
from pydantic import BaseModel, Field

from app.core import reply_policy
from app.core.db import pooled
from app.core.secrets import get_secret

from .main import _APPROVAL_SQL, _approval_view, _approver, _telegram_user, dsn, require_service_token

router = APIRouter()
_KNOWLEDGE_CACHE: dict[str, str] = {}


def knowledge() -> str:
    """Knowledge pack yang sama dengan worker (ikut image). Di-cache per proses."""
    if "pack" not in _KNOWLEDGE_CACHE:
        from app.engine.knowledge import build_pack
        _KNOWLEDGE_CACHE["pack"] = build_pack()
    return _KNOWLEDGE_CACHE["pack"]


def state(conn) -> dict[str, Any]:
    row = conn.execute("SELECT enabled, delay_s, daily_cap_per_lead, updated_at, comments_auto FROM autopilot_settings "
                       "WHERE id = 1").fetchone()
    if row is None:
        return {"enabled": False, "delay_s": 90, "daily_cap_per_lead": 3, "updated_at": None, "comments_auto": False}
    return {"enabled": row[0], "delay_s": row[1], "daily_cap_per_lead": row[2],
            "updated_at": row[3].isoformat() if row[3] else None, "comments_auto": row[4]}


def attach(conn, view: dict[str, Any]) -> None:
    """Status autopilot untuk tampilan approval (kandidat, jadwal kirim, diambil alih)."""
    if view.get("subject_type") != "reply" or "autopilot" not in view.get("risk_flags", []):
        return
    st = state(conn)
    row = conn.execute("SELECT created_at + make_interval(secs => %s), EXISTS (SELECT 1 FROM autopilot_holds "
                       "WHERE approval_id = %s) FROM approvals WHERE id = %s",
                       (st["delay_s"], view["id"], view["id"])).fetchone()
    view["autopilot"] = {"enabled": st["enabled"], "send_at": row[0].isoformat(), "held": row[1]}


def require_autopilot_token(authorization: str = Header(default="")) -> None:
    expected = get_secret("autopilot_token")
    given = authorization.removeprefix("Bearer ").strip()
    if not given or not hmac.compare_digest(given, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


class ApproveBody(BaseModel):
    approval_id: int


@router.post("/internal/autopilot/approve", dependencies=[Depends(require_autopilot_token)])
def autopilot_approve(body: ApproveBody) -> dict[str, Any]:
    """Dipanggil worker setelah jeda pembatalan."""
    key = get_secret("payload_hmac_key").encode()
    with pooled(dsn()) as conn:
        st = state(conn)
        if not st["enabled"] and not st["comments_auto"]:
            raise HTTPException(status_code=409, detail={"error": "AUTOPILOT_OFF"})
        row = conn.execute(
            "SELECT a.subject_type, a.payload_json, a.payload_hash, a.status, a.risk_flags, a.anonymized_at, "
            "a.created_at <= now() - make_interval(secs => %s), a.expires_at <= now(), p.lead_id, "
            "EXISTS (SELECT 1 FROM autopilot_holds h WHERE h.approval_id = a.id) "
            "FROM approvals a LEFT JOIN pipeline_runs p ON p.id = a.subject_id AND a.subject_type = 'reply' "
            "WHERE a.id = %s FOR UPDATE OF a", (st["delay_s"], body.approval_id)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
        stype, payload, h, status, flags, anonymized, delay_over, expired, lead_id, held = row
        reject = None
        is_comment = payload.get("action") == "reply_comment"
        if not (st["comments_auto"] if is_comment else st["enabled"]):
            reject = "AUTOPILOT_OFF"
        elif stype != "reply" or lead_id is None:
            reject = "NOT_REPLY"
        elif status != "PENDING":
            reject = "ALREADY_DECIDED"
        elif held:
            reject = "HELD"
        elif expired or anonymized:
            reject = "EXPIRED"
        elif not delay_over:
            reject = "TOO_EARLY"
        elif not reply_policy.eligible(flags or []):
            reject = "NOT_ELIGIBLE"
        elif is_comment and not reply_policy.comment_template_ok(flags or [], payload.get("text") or ""):
            reject = "COMMENT_NOT_TEMPLATE"    # komentar otomatis hanya template tetap (bukan teks AI)
        elif not is_comment and set(flags or []) & set(reply_policy.COMMENT_TEXTS):
            reject = "COMMENT_NOT_TEMPLATE"    # flag template hanya untuk komentar
        elif not verify_payload_hash(payload, h, key):
            reject = "PAYLOAD_TAMPERED"
        else:
            banned = [b for (arr,) in conn.execute("SELECT banned_claims FROM brands") for b in arr]
            if reply_policy.code_flags(payload.get("text") or "", knowledge(), banned,
                                       action=payload.get("action", "")):
                reject = "POLICY_CHECK_FAILED"
            elif conn.execute(
                    "SELECT count(*) FROM approvals a JOIN pipeline_runs p ON p.id = a.subject_id "
                    "WHERE a.subject_type = 'reply' AND p.lead_id = %s AND a.decided_via = 'auto_policy' "
                    "AND a.decided_at > now() - interval '24 hours'", (lead_id,)).fetchone()[0] \
                    >= st["daily_cap_per_lead"]:
                reject = "DAILY_CAP"
        if reject:
            raise HTTPException(status_code=409, detail={"error": reject})
        bot = conn.execute("SELECT id FROM users WHERE email = 'autopilot@system.local' AND active").fetchone()
        if bot is None:
            raise HTTPException(status_code=503, detail={"error": "NO_AUTOPILOT_USER"})
        conn.execute("UPDATE approvals SET status = 'APPROVED', decided_by = %s, decided_via = 'auto_policy', "
                     "decided_at = now() WHERE id = %s", (bot[0], body.approval_id))
        conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                     "VALUES ('autopilot', 'approval_autopilot', 'approval', %s, %s)",
                     (body.approval_id, json.dumps({"payload_hash": h, "delay_s": st["delay_s"]})))
        out = conn.execute(_APPROVAL_SQL, (body.approval_id,)).fetchone()
    return _approval_view(out)


class HoldBody(BaseModel):
    telegram_user_id: int
    approval_id: int


@router.post("/internal/telegram/approval/hold", dependencies=[Depends(require_service_token)])
def telegram_hold(body: HoldBody) -> dict[str, Any]:
    """✋ Ambil alih: autopilot tidak akan menyetujui approval ini; approver memutuskan sendiri."""
    from .main import attach_reply_context
    with pooled(dsn()) as conn:
        user = _approver(conn, body.telegram_user_id, "approval_hold")
        st = conn.execute("SELECT status FROM approvals WHERE id = %s", (body.approval_id,)).fetchone()
        if st is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
        if st[0] != "PENDING":
            raise HTTPException(status_code=409, detail={"error": "ALREADY_DECIDED", "status": st[0]})
        conn.execute("INSERT INTO autopilot_holds (approval_id, held_by) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                     (body.approval_id, user["id"]))
        conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id) "
                     "VALUES (%s, 'autopilot_hold', 'approval', %s)", (f"user:{user['id']}", body.approval_id))
        view = _approval_view(conn.execute(_APPROVAL_SQL, (body.approval_id,)).fetchone())
        attach_reply_context(conn, view)
    return view


class SetBody(BaseModel):
    telegram_user_id: int
    enabled: bool | None = None
    delay_s: int | None = Field(default=None, ge=30, le=900)
    comments_auto: bool | None = None


@router.get("/internal/telegram/autopilot", dependencies=[Depends(require_service_token)])
def telegram_autopilot_get(telegram_user_id: int = Query(...)) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        _approver(conn, telegram_user_id, "autopilot_view")
        st = state(conn)
        st["auto_sent_24h"] = conn.execute(
            "SELECT count(*) FROM approvals WHERE decided_via = 'auto_policy' AND decided_at > now() - interval '24 hours'"
        ).fetchone()[0]
        st["held_24h"] = conn.execute(
            "SELECT count(*) FROM autopilot_holds WHERE held_at > now() - interval '24 hours'").fetchone()[0]
    return st


@router.post("/internal/telegram/autopilot", dependencies=[Depends(require_service_token)])
def telegram_autopilot_set(body: SetBody) -> dict[str, Any]:
    """Hanya admin. /autopilot off = tombol darurat (semua balasan kembali ke persetujuan manual)."""
    with pooled(dsn()) as conn:
        user = _telegram_user(conn, body.telegram_user_id, "autopilot_set")
        if user["role"] != "admin":
            raise HTTPException(status_code=403, detail={"error": "FORBIDDEN_ROLE"})
        old = state(conn)
        conn.execute("UPDATE autopilot_settings SET enabled = coalesce(%s, enabled), delay_s = coalesce(%s, delay_s), "
                     "comments_auto = coalesce(%s, comments_auto), updated_by = %s, updated_at = now() WHERE id = 1",
                     (body.enabled, body.delay_s, body.comments_auto, user["id"]))
        conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                     "VALUES (%s, 'autopilot_set', 'autopilot', 1, %s)",
                     (f"user:{user['id']}", json.dumps({"old": old["enabled"], "new": body.enabled,
                                                         "delay_s": body.delay_s,
                                                         "comments_old": old["comments_auto"],
                                                         "comments_new": body.comments_auto})))
        return state(conn)
