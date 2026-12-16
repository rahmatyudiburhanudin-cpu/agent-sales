"""ig-gateway HTTP internal (§4.4). TANPA route publik — hanya worker yang memanggil, dengan token service.

    uvicorn app.ig_gateway.main:app --host 0.0.0.0 --port 8200

    POST /internal/publish {"approval_id": 123}   (Authorization: Bearer <iggw_service_token>)
    GET  /health
Secret: ig_fernet_keys (dekripsi token IG), payload_hmac_key (verifikasi hash), iggw_service_token.
Env: IGGW_DATABASE_URL (app_iggw), MEDIA_S3_* (baca foto + presigned URL untuk Instagram).
"""
from __future__ import annotations

import hmac
import os
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from app.core.db import pooled
from app.core.media import media_store_from_env
from app.core.secrets import get_secret

from .publish import publish_approval

app = FastAPI(title="ara ig-gateway", docs_url=None, redoc_url=None, openapi_url=None)


def require_token(authorization: str = Header(default="")) -> None:
    expected = get_secret("iggw_service_token")
    given = authorization.removeprefix("Bearer ").strip()
    if not given or not hmac.compare_digest(given, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


class PublishBody(BaseModel):
    approval_id: int


@app.post("/internal/publish", dependencies=[Depends(require_token)])
def publish(body: PublishBody) -> dict[str, Any]:
    with pooled(os.environ["IGGW_DATABASE_URL"], autocommit=True) as conn:
        return publish_approval(conn, body.approval_id, media=media_store_from_env(),
                                hmac_key=get_secret("payload_hmac_key").encode())


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
