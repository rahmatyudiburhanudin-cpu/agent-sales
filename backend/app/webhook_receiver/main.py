"""webhook-receiver (publik, hanya /webhooks/meta) — ARCHITECTURE.md 4.5.

Hanya tiga hal: jawab challenge verifikasi, verifikasi X-Hub-Signature-256, XADD payload mentah (JSON)
ke stream Redis `meta_events`. Tidak membuat job arq, tidak menyentuh database.
Plus callback penghapusan data Meta (`POST /webhooks/meta/data-deletion`, butuh app secret → ada di sini).
Secret: meta_app_secret, meta_verify_token, dan kredensial Redis user yang hanya boleh XADD.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import parse_qs

import redis
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.core.secrets import get_secret

STREAM = "meta_events"
STREAM_MAXLEN = 50_000          # ± beberapa hari volume; dipangkas otomatis (retensi 5.2)
MAX_BODY = 1_000_000

app = FastAPI(title="ara webhook-receiver", docs_url=None, redoc_url=None, openapi_url=None)
_redis: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _redis
    if _redis is None:
        _redis = redis.Redis.from_url(os.environ["WEBHOOK_REDIS_URL"])
    return _redis


def valid_signature(body: bytes, header: str | None, secret: str) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.removeprefix("sha256="), expected)


@app.get("/webhooks/meta", response_class=PlainTextResponse)
def verify(mode: str = Query(alias="hub.mode", default=""), token: str = Query(alias="hub.verify_token", default=""),
           challenge: str = Query(alias="hub.challenge", default="")) -> str:
    if mode == "subscribe" and hmac.compare_digest(token, get_secret("meta_verify_token")):
        return challenge
    raise HTTPException(status_code=403)


@app.post("/webhooks/meta")
async def receive(request: Request) -> dict[str, str]:
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(status_code=413)
    if not valid_signature(body, request.headers.get("x-hub-signature-256"), get_secret("meta_app_secret")):
        raise HTTPException(status_code=401)
    get_redis().xadd(STREAM, {"body": body, "received_at": str(time.time())}, maxlen=STREAM_MAXLEN, approximate=True)
    return {"status": "ok"}


def parse_signed_request(signed_request: str, secret: str) -> dict | None:
    """Format Meta: base64url(sig).base64url(payload JSON), sig = HMAC-SHA256(payload_b64, app_secret)."""
    try:
        sig_b64, payload_b64 = signed_request.split(".", 1)
        pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
        sig = base64.urlsafe_b64decode(pad(sig_b64))
        payload = json.loads(base64.urlsafe_b64decode(pad(payload_b64)))
    except (ValueError, TypeError):
        return None
    expected = hmac.new(secret.encode(), payload_b64.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected) or str(payload.get("algorithm", "")).upper() != "HMAC-SHA256":
        return None
    return payload


@app.post("/webhooks/meta/data-deletion")
async def data_deletion(request: Request) -> dict[str, str]:
    """Callback penghapusan data Meta (§5.2). Hanya untuk pengguna yang login ke app (akun ARA sendiri);
    permintaan customer lewat DM/email. Event masuk `meta_events` (kind=data_deletion) untuk diproses worker
    + dicatat; balasan sesuai format Meta: URL status + kode konfirmasi."""
    body = await request.body()
    if len(body) > 10_000:
        raise HTTPException(status_code=413)
    signed = (parse_qs(body.decode("utf-8", "replace")).get("signed_request") or [""])[0]
    payload = parse_signed_request(signed, get_secret("meta_app_secret"))
    if payload is None or not payload.get("user_id"):
        raise HTTPException(status_code=400, detail="signed_request tidak valid")
    code = secrets.token_hex(8)
    event = {"kind": "data_deletion", "user_id": str(payload["user_id"]), "code": code}
    get_redis().xadd(STREAM, {"body": json.dumps(event), "received_at": str(time.time()), "kind": "data_deletion"},
                     maxlen=STREAM_MAXLEN, approximate=True)
    base = os.environ.get("PUBLIC_BASE_URL", "https://agentsales.aratechnology.id").rstrip("/")
    return {"url": f"{base}/data-deletion?code={code}", "confirmation_code": code}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
