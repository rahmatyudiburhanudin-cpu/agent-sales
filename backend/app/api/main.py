"""api (Fase 0: hanya endpoint internal untuk telegram-bot).

    uvicorn app.api.main:app --host 0.0.0.0 --port 8000

Endpoint internal (Authorization: Bearer <api_service_token>), dipanggil telegram-bot:
    GET /internal/telegram/me?telegram_user_id=…     → identitas user terdaftar
    GET /internal/telegram/cost?telegram_user_id=…   → ringkasan biaya (/cost)
    POST /internal/telegram/budget-limit             → ubah limit (admin) lewat cost-gateway
Identitas dari `from_user.id` dicocokkan ke users.telegram_user_id (aktif). Yang tidak terdaftar → 403
dan dicatat di audit_log (tanpa teks pesan). Bot tidak punya akses DB (ARCHITECTURE.md §7).
Dashboard (login, approvals, leads) menyusul di Fase 1–2.
"""
from __future__ import annotations

import base64
import hmac
from decimal import Decimal
import json
import os
import re
from typing import Any

import httpx
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from ara_common import payload_hash, verify_payload_hash
from pydantic import BaseModel, Field

from app.core.db import pooled
from app.core.media import MediaError, media_store_from_env, sniff_type
from app.core.secrets import get_secret

from .cost_summary import cost_summary
from .legal import data_deletion_html, oauth_code_html, privacy_html

app = FastAPI(title="ara api", docs_url=None, redoc_url=None, openapi_url=None,
              max_body_size=40 * 1024 * 1024)  # foto brief (base64) — batasi agar tidak bisa dibanjiri

PUBLIC_PATHS = {"/privacy", "/data-deletion", "/oauth/ig", "/health", "/status"}
INTERNAL_HOSTS = {"localhost", "127.0.0.1", "::1", "api", "testserver"}


def is_internal(request: Request) -> bool:
    """Request dari jaringan privat (bot/worker), bukan dari internet lewat proxy/edge.
    Di server sendiri Caddy hanya meneruskan path publik; di Railway domain publik langsung ke container,
    jadi penyaringan ini lapis pengganti Caddy."""
    if request.headers.get("x-forwarded-for"):
        return False
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
    extra = {h.strip() for h in os.environ.get("API_INTERNAL_HOSTS", "").split(",") if h.strip()}
    return host in INTERNAL_HOSTS | extra or host.endswith(".railway.internal")


def is_trusted_bff(request: Request) -> bool:
    """Dashboard yang di-host DI LUAR jaringan privat (mis. Vercel, untuk staging): hanya path /v1/* dan hanya
    dengan header X-BFF-Token = secret `bff_token`. Secret tidak diset → selalu False (perilaku default:
    /v1/* internal saja). Endpoint /internal/* tidak pernah terbuka lewat jalur ini. Login JWT tetap wajib."""
    if not request.url.path.startswith("/v1/"):
        return False
    expected = get_secret("bff_token", required=False)
    given = request.headers.get("x-bff-token", "")
    return bool(expected) and len(expected) >= 32 and hmac.compare_digest(given.encode(), expected.encode())


@app.middleware("http")
async def public_path_guard(request: Request, call_next):
    if request.url.path not in PUBLIC_PATHS and not is_internal(request) and not is_trusted_bff(request):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return await call_next(request)


@app.get("/privacy", response_class=HTMLResponse)
def privacy() -> str:
    return privacy_html()


@app.get("/oauth/ig", response_class=HTMLResponse)
def oauth_ig(code: str | None = Query(default=None, max_length=2048),
             error_description: str | None = Query(default=None, max_length=500)) -> HTMLResponse:
    return HTMLResponse(oauth_code_html(code, error_description),
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex",
                                 "Referrer-Policy": "no-referrer"})


@app.get("/data-deletion", response_class=HTMLResponse)
def data_deletion(code: str | None = Query(default=None, max_length=64)) -> str:
    status = None
    if code is not None and re.fullmatch(r"[0-9a-f]{16}", code):
        try:
            with pooled(dsn(), autocommit=True) as conn:
                row = conn.execute("SELECT status, completed_at FROM data_deletion_requests WHERE code = %s",
                                   (code,)).fetchone()
        except Exception:  # noqa: BLE001 — halaman publik tetap tampil; status "sedang diproses"
            row = ("RECEIVED", None)
        status = row[0] if row else "UNKNOWN"
    return data_deletion_html(code, status)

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


class BudgetLimitBody(BaseModel):
    telegram_user_id: int
    scope: str
    limit_idr: int


def _costgw_admin(telegram_user_id: int, action: str, path: str, body: dict) -> dict[str, Any]:
    """Hanya admin. Penulisan biaya/budget dilakukan cost-gateway (api tidak punya hak tulis ledger/budget)."""
    with pooled(dsn(), autocommit=True) as conn:
        user = _telegram_user(conn, telegram_user_id, action)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail={"error": "FORBIDDEN_ROLE"})
    try:
        r = httpx.post(os.environ.get("COSTGW_URL", "http://localhost:8100") + path,
                       json={**body, "admin_user_id": user["id"]},
                       headers={"Authorization": f"Bearer {get_secret('costgw_admin_token')}"}, timeout=15)
    except httpx.HTTPError as e:
        raise HTTPException(status_code=503, detail={"error": "COSTGW_UNAVAILABLE", "detail": type(e).__name__})
    if r.status_code != 200:
        detail = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else None
        raise HTTPException(status_code=r.status_code if r.status_code < 500 else 502,
                            detail=detail if isinstance(detail, dict) else {"error": "COSTGW_ERROR"})
    return r.json()


@app.post("/internal/telegram/budget-limit", dependencies=[Depends(require_service_token)])
def telegram_budget_limit(body: BudgetLimitBody) -> dict[str, Any]:
    return _costgw_admin(body.telegram_user_id, "budget_limit", "/v1/admin/budget-limit",
                         {"scope": body.scope, "limit_idr": body.limit_idr})


class MarkupBody(BaseModel):
    telegram_user_id: int
    value: Decimal


@app.post("/internal/telegram/fx-markup", dependencies=[Depends(require_service_token)])
def telegram_fx_markup(body: MarkupBody) -> dict[str, Any]:
    return _costgw_admin(body.telegram_user_id, "fx_markup", "/v1/admin/fx-markup", {"value": str(body.value)})


class AdjustmentBody(BaseModel):
    telegram_user_id: int
    service: str
    amount_usd: Decimal
    note: str = Field(min_length=1, max_length=500)


class TopupBody(BaseModel):
    telegram_user_id: int
    service: str
    amount_usd: Decimal
    amount_idr: int
    reference: str = Field(default="", max_length=100)


@app.post("/internal/telegram/topup", dependencies=[Depends(require_service_token)])
def telegram_topup(body: TopupBody) -> dict[str, Any]:
    return _costgw_admin(body.telegram_user_id, "topup", "/v1/admin/topup",
                         {"service": body.service, "amount_usd": str(body.amount_usd), "amount_idr": body.amount_idr,
                          "reference": body.reference})


@app.post("/internal/telegram/adjustment", dependencies=[Depends(require_service_token)])
def telegram_adjustment(body: AdjustmentBody) -> dict[str, Any]:
    return _costgw_admin(body.telegram_user_id, "adjustment", "/v1/admin/adjustment",
                         {"service": body.service, "amount_usd": str(body.amount_usd), "note": body.note})


APPROVER_ROLES = ("admin", "approver")


def _approver(conn: psycopg.Connection, telegram_user_id: int, action: str) -> dict[str, Any]:
    user = _telegram_user(conn, telegram_user_id, action)
    if user["role"] not in APPROVER_ROLES:
        raise HTTPException(status_code=403, detail={"error": "FORBIDDEN_ROLE"})
    return user


class BriefBody(BaseModel):
    telegram_user_id: int
    text: str = Field(min_length=10, max_length=2000)
    # foto lampiran (base64). Key storage dihitung api dari isi file — bot tidak bisa menentukan key sendiri.
    images_b64: list[str] = Field(default_factory=list, max_length=10)
    read_images: bool = False   # /briefbaca: AI membaca isi foto sebelum menulis caption
    media_kind: str = Field(default="none", pattern="^(none|image|video)$")  # /gambar, /video


@app.post("/internal/telegram/brief", dependencies=[Depends(require_service_token)])
def telegram_brief(body: BriefBody) -> dict[str, Any]:
    """Brief (+ foto) dari Telegram → storage media (key = hash isi) → tabel briefs; worker menjalankan pipeline."""
    with pooled(dsn(), autocommit=True) as conn:
        user = _approver(conn, body.telegram_user_id, "brief")
        brand = conn.execute("SELECT id FROM brands ORDER BY id LIMIT 1").fetchone()
        if brand is None:
            raise HTTPException(status_code=409, detail={"error": "NO_BRAND"})
    keys: list[str] = []
    if body.images_b64:
        store = media_store_from_env()
        for b64 in body.images_b64:
            try:
                data = base64.b64decode(b64, validate=True)
                if not (sniff_type(data) or "").startswith("image/"):   # lampiran brief hanya foto
                    raise MediaError("lampiran brief harus gambar (JPEG/PNG/WebP)")
                key = store.put_bytes(data)
            except (ValueError, MediaError) as e:
                raise HTTPException(status_code=422, detail={"error": "BAD_IMAGE", "detail": str(e)[:120]})
            if key not in keys:
                keys.append(key)
    with pooled(dsn(), autocommit=True) as conn:
        bid = conn.execute("INSERT INTO briefs (brand_id, goal, image_keys, read_images, source, created_by, media_kind) "
                           "VALUES (%s, %s, %s, %s, 'telegram', %s, %s) RETURNING id",
                           (brand[0], body.text.strip(), keys, bool(body.read_images and keys), user["id"],
                            body.media_kind)).fetchone()[0]
    return {"brief_id": bid, "images": len(keys), "read_images": bool(body.read_images and keys),
            "media_kind": body.media_kind}


@app.get("/internal/telegram/approval/{approval_id}/images", dependencies=[Depends(require_service_token)])
def telegram_approval_images(approval_id: int, telegram_user_id: int = Query(...)) -> dict[str, Any]:
    """Pratinjau foto untuk approver (maks 10): isi diambil dari asset_keys di payload yang di-hash."""
    with pooled(dsn(), autocommit=True) as conn:
        _approver(conn, telegram_user_id, "approval_images")
        row = conn.execute("SELECT payload_json FROM approvals WHERE id = %s", (approval_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
    keys = list(row[0].get("asset_keys") or [])[:10]
    store = media_store_from_env() if keys else None
    out, videos = [], []
    for k in keys:
        try:
            data = base64.b64encode(store.get_bytes(k)).decode()
        except Exception:  # noqa: BLE001 — satu file hilang tidak menggagalkan pratinjau
            continue
        (videos if k.endswith(".mp4") else out).append(data)
    return {"images_b64": out, "videos_b64": videos, "missing": len(keys) - len(out) - len(videos)}


def _approval_view(row) -> dict[str, Any]:
    aid, subject_type, subject_id, payload, h, status, expires_at, decided_by_name, decided_at, flags = row
    return {"id": aid, "subject_type": subject_type, "subject_id": subject_id, "payload": payload,
            "hash_prefix": h[:16], "status": status, "expires_at": expires_at.isoformat(),
            "decided_by": decided_by_name, "decided_at": decided_at.isoformat() if decided_at else None,
            "risk_flags": list(flags or [])}


_APPROVAL_SQL = ("SELECT a.id, a.subject_type, a.subject_id, a.payload_json, a.payload_hash, a.status, a.expires_at, "
                 "u.name, a.decided_at, a.risk_flags FROM approvals a LEFT JOIN users u ON u.id = a.decided_by WHERE a.id = %s")


def _lead_summary(conn, lead_id: int, n: int = 5) -> dict[str, Any] | None:
    row = conn.execute("SELECT username, intent, score, stage FROM leads WHERE id = %s", (lead_id,)).fetchone()
    if row is None:
        return None
    msgs = conn.execute("SELECT direction, thread, coalesce(text, '[dihapus]') FROM messages WHERE lead_id = %s "
                        "ORDER BY id DESC LIMIT %s", (lead_id, n)).fetchall()
    return {"lead_id": lead_id, "username": row[0], "intent": row[1], "score": row[2], "stage": row[3],
            "messages": [{"direction": d, "thread": t, "text": x[:500]} for d, t, x in reversed(msgs)]}


@app.get("/internal/telegram/approval/{approval_id}", dependencies=[Depends(require_service_token)])
def telegram_approval(approval_id: int, telegram_user_id: int = Query(...)) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        _approver(conn, telegram_user_id, "approval_view")
        row = conn.execute(_APPROVAL_SQL, (approval_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
        view = _approval_view(row)
        attach_reply_context(conn, view)
    return view


def attach_script_estimate(conn, view: dict[str, Any]) -> None:
    """Naskah video: estimasi biaya video (detik × 21.600 token × tarif Seedance termahal × kurs × 1,03)."""
    if view["subject_type"] != "script":
        return
    seconds = int(view["payload"].get("seconds") or 0)
    rate = conn.execute("SELECT max(price_usd) FROM price_rates WHERE service = 'seedance' AND unit = 'video_token' "
                        "AND effective_from <= now() AND (effective_to IS NULL OR effective_to > now())").fetchone()[0]
    fx = conn.execute("SELECT usd_idr FROM fx_rates ORDER BY date DESC LIMIT 1").fetchone()
    if rate is None or fx is None or seconds <= 0:
        view["video_estimate"] = None
        return
    usd = Decimal(seconds * 21_600) * Decimal(rate) / Decimal(1_000_000)
    view["video_estimate"] = {"seconds": seconds, "est_cost_idr": int((usd * Decimal(fx[0]) * Decimal("1.03")).to_integral_value(rounding="ROUND_CEILING"))}


def attach_reply_context(conn, view: dict[str, Any]) -> None:
    """Balasan lead: konteks percakapan untuk approver + status autopilot. Naskah video: estimasi biaya."""
    attach_script_estimate(conn, view)
    if view["subject_type"] != "reply":
        return
    lead = conn.execute("SELECT lead_id FROM pipeline_runs WHERE id = %s", (view["subject_id"],)).fetchone()
    view["context"] = _lead_summary(conn, lead[0]) if lead else None
    from .autopilot import attach
    attach(conn, view)


@app.get("/internal/telegram/lead/{lead_id}", dependencies=[Depends(require_service_token)])
def telegram_lead(lead_id: int, telegram_user_id: int = Query(...)) -> dict[str, Any]:
    """Ringkasan lead untuk notifikasi (stream notifications tidak memuat data pribadi; diambil di sini per user)."""
    with pooled(dsn(), autocommit=True) as conn:
        _approver(conn, telegram_user_id, "lead_view")
        out = _lead_summary(conn, lead_id, n=3)
    if out is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
    return out


class DecideBody(BaseModel):
    telegram_user_id: int
    approval_id: int
    decision: str = Field(pattern="^(approve|reject|revise)$")
    hash_prefix: str = Field(min_length=16, max_length=16)
    note: str | None = Field(default=None, max_length=2000)


def decide_core(conn: psycopg.Connection, user: dict[str, Any], *, approval_id: int, decision: str,
                hash_prefix: str, note: str | None, via: str, telegram_user_id: int | None) -> dict[str, Any]:
    """Keputusan manusia (§5), dipakai Telegram DAN dashboard: approval PENDING + belum kedaluwarsa +
    payload_hash cocok + HMAC isi valid. Hanya api_role yang bisa menulis APPROVED/REJECTED (trigger DB).
    `conn` non-autocommit (satu transaksi, baris dikunci FOR UPDATE)."""
    if decision == "revise" and not (note or "").strip():
        raise HTTPException(status_code=422, detail={"error": "NOTE_REQUIRED"})
    status = {"approve": "APPROVED", "reject": "REJECTED", "revise": "REVISION"}[decision]
    key = get_secret("payload_hmac_key").encode()
    row = conn.execute("SELECT payload_json, payload_hash, status, expires_at < now(), anonymized_at "
                       "FROM approvals WHERE id = %s FOR UPDATE", (approval_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
    payload, h, current, expired, anonymized = row
    if current != "PENDING":
        raise HTTPException(status_code=409, detail={"error": "ALREADY_DECIDED", "status": current})
    if expired or anonymized:
        raise HTTPException(status_code=409, detail={"error": "EXPIRED"})
    if not hmac.compare_digest(h[:16], hash_prefix):
        raise HTTPException(status_code=409, detail={"error": "HASH_MISMATCH"})  # tombol/halaman lama atau palsu
    if not verify_payload_hash(payload, h, key):
        raise HTTPException(status_code=409, detail={"error": "PAYLOAD_TAMPERED"})  # isi DB berubah
    conn.execute("UPDATE approvals SET status = %s, decided_by = %s, decided_via = %s, "
                 "telegram_user_id = %s, note = %s, decided_at = now() WHERE id = %s",
                 (status, user["id"], via, telegram_user_id, (note or "").strip() or None, approval_id))
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                 "VALUES (%s, %s, 'approval', %s, %s)",
                 (f"user:{user['id']}", f"approval_{decision}", approval_id,
                  json.dumps({"payload_hash": h, "via": via})))
    return _approval_view(conn.execute(_APPROVAL_SQL, (approval_id,)).fetchone())


@app.post("/internal/telegram/approval/decide", dependencies=[Depends(require_service_token)])
def telegram_decide(body: DecideBody) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        user = _approver(conn, body.telegram_user_id, "approval_decide")
        return decide_core(conn, user, approval_id=body.approval_id, decision=body.decision,
                           hash_prefix=body.hash_prefix, note=body.note, via="telegram",
                           telegram_user_id=body.telegram_user_id)


class EditApproveBody(BaseModel):
    telegram_user_id: int
    approval_id: int
    hash_prefix: str = Field(min_length=16, max_length=16)
    text: str = Field(min_length=1, max_length=2200)


def edit_approve_core(conn: psycopg.Connection, user: dict[str, Any], *, approval_id: int, hash_prefix: str,
                      text: str, via: str, telegram_user_id: int | None) -> dict[str, Any]:
    """Edit & Approve (§4.1, §5), dipakai Telegram DAN dashboard: teks diedit manusia → approval BARU APPROVED
    (edited_by_human, supersedes_approval_id) dengan hash baru; approval lama → SUPERSEDED. Satu transaksi."""
    key = get_secret("payload_hmac_key").encode()
    text = text.strip()
    if not text:
        raise HTTPException(status_code=422, detail={"error": "EMPTY_TEXT"})
    row = conn.execute("SELECT subject_type, subject_id, payload_json, payload_hash, knowledge_version, risk_flags, "
                       "status, expires_at, expires_at < now(), anonymized_at FROM approvals "
                       "WHERE id = %s FOR UPDATE", (approval_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND"})
    stype, sid, payload, h, kv, flags, current, expires_at, expired, anonymized = row
    if current != "PENDING":
        raise HTTPException(status_code=409, detail={"error": "ALREADY_DECIDED", "status": current})
    if expired or anonymized:
        raise HTTPException(status_code=409, detail={"error": "EXPIRED"})
    if not hmac.compare_digest(h[:16], hash_prefix):
        raise HTTPException(status_code=409, detail={"error": "HASH_MISMATCH"})
    if not verify_payload_hash(payload, h, key):
        raise HTTPException(status_code=409, detail={"error": "PAYLOAD_TAMPERED"})
    if stype == "reply" and len(text) > 1000:  # batas DM Instagram
        raise HTTPException(status_code=422, detail={"error": "TOO_LONG", "detail": "maks 1000 karakter"})
    banned = [b for (arr,) in conn.execute("SELECT banned_claims FROM brands") for b in arr]
    hits = [b for b in banned if b and b.lower() in text.lower()]
    if hits:
        raise HTTPException(status_code=422, detail={"error": "BANNED_CLAIM", "detail": hits})
    new_payload = dict(payload, text=text)
    new_hash = payload_hash(new_payload, key)
    conn.execute("UPDATE approvals SET status = 'SUPERSEDED' WHERE id = %s", (approval_id,))
    new_id = conn.execute(
        "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, knowledge_version, risk_flags, "
        "status, edited_by_human, supersedes_approval_id, decided_by, decided_via, telegram_user_id, decided_at, "
        "expires_at) VALUES (%s,%s,%s,%s,%s,%s,'APPROVED',true,%s,%s,%s,%s,now(),%s) RETURNING id",
        (stype, sid, json.dumps(new_payload, ensure_ascii=False), new_hash, kv, flags, approval_id,
         user["id"], via, telegram_user_id, expires_at)).fetchone()[0]
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                 "VALUES (%s, 'approval_edit_approve', 'approval', %s, %s)",
                 (f"user:{user['id']}", new_id, json.dumps({"old_hash": h, "new_hash": new_hash,
                                                             "supersedes": approval_id, "via": via})))
    return _approval_view(conn.execute(_APPROVAL_SQL, (new_id,)).fetchone())


@app.post("/internal/telegram/approval/edit-approve", dependencies=[Depends(require_service_token)])
def telegram_edit_approve(body: EditApproveBody) -> dict[str, Any]:
    with pooled(dsn()) as conn:
        user = _approver(conn, body.telegram_user_id, "approval_edit")
        return edit_approve_core(conn, user, approval_id=body.approval_id, hash_prefix=body.hash_prefix,
                                 text=body.text, via="telegram", telegram_user_id=body.telegram_user_id)


AUDIENCE_ROLES = {"admin": ("admin",), "approver": ("admin", "approver")}


@app.get("/internal/telegram/recipients", dependencies=[Depends(require_service_token)])
def telegram_recipients(audience: str = Query(...)) -> dict[str, Any]:
    """Penerima notifikasi diambil dari data user (§12 no. 5), bukan satu ADMIN_CHAT_ID di env."""
    roles = AUDIENCE_ROLES.get(audience)
    if roles is None:
        raise HTTPException(status_code=422, detail={"error": "UNKNOWN_AUDIENCE"})
    with pooled(dsn(), autocommit=True) as conn:
        rows = conn.execute("SELECT telegram_chat_id FROM users WHERE active AND role = ANY(%s) "
                            "AND telegram_chat_id IS NOT NULL ORDER BY id", (list(roles),)).fetchall()
    return {"chat_ids": [r[0] for r in rows]}


@app.get("/status")
def status() -> JSONResponse:
    """Untuk monitor eksternal: DB, cost-gateway, heartbeat worker & bot. 503 bila ada yang gagal."""
    from .status import collect
    body = collect(dsn(), os.environ.get("COSTGW_URL"), os.environ.get("API_REDIS_URL"))
    return JSONResponse(body, status_code=200 if body["status"] == "ok" else 503,
                        headers={"Cache-Control": "no-store"})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/internal/telegram/me", dependencies=[Depends(require_service_token)])
def telegram_me(telegram_user_id: int = Query(...)) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        return _telegram_user(conn, telegram_user_id, "me")


@app.get("/internal/telegram/cost", dependencies=[Depends(require_service_token)])
def telegram_cost(telegram_user_id: int = Query(...)) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        user = _telegram_user(conn, telegram_user_id, "cost")
        if user["role"] not in COST_ROLES:
            raise HTTPException(status_code=403, detail={"error": "FORBIDDEN_ROLE"})
        return cost_summary(conn)


from .auth import router as _auth_router  # noqa: E402
from .autopilot import router as _autopilot_router  # noqa: E402 — setelah semua helper di atas terdefinisi
from .dashboard import router as _dashboard_router  # noqa: E402
from .takedown import router as _takedown_router  # noqa: E402
from .admin_users import router as _admin_users_router  # noqa: E402

app.include_router(_autopilot_router)
app.include_router(_auth_router)
app.include_router(_dashboard_router)
app.include_router(_takedown_router)
app.include_router(_admin_users_router)
