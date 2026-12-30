"""cost-gateway HTTP (internal saja, tanpa route publik).

    uvicorn app.cost_gateway.main:app --port 8100

Endpoint:
    GET  /health
    POST /v1/llm/complete   (Authorization: Bearer <costgw_service_token>)
    POST /v1/admin/budget-limit (Authorization: Bearer <costgw_admin_token>, hanya api)
"""
from __future__ import annotations

import dataclasses
import hmac
from decimal import Decimal
from contextlib import asynccontextmanager
import logging
import os
from typing import Any

import anthropic
import httpx
import openai
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.notify import Publisher, RedisPublisher
from app.core.db import pooled
from app.core.secrets import get_secret

from . import budget
from .admin import InvalidBudget, record_adjustment, record_topup, set_budget_limit, set_fx_markup, set_price
from .alerts import check_budget_alerts, check_estimate
from .llm import AgentConfig, ModelRefused, OutputTruncated, ProviderBalanceExhausted, call_claude
from .llm_openai import call_openai_compatible
from .money import StaleFxError, current_fx_markup
from .pricing import PriceNotConfigured

@asynccontextmanager
async def lifespan(_app: FastAPI):
    from .cron import start_background
    if os.environ.get("COSTGW_DATABASE_URL"):
        start_background(dsn(), get_publisher())  # aktif hanya bila COSTGW_CRON=1
    yield


app = FastAPI(title="ara cost-gateway", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan,
              max_body_size=40 * 1024 * 1024)  # pesan bergambar (vision)
log = logging.getLogger("cost_gateway")
_publisher: Publisher | None = None


def get_publisher() -> Publisher | None:
    """Stream notifications (COSTGW_REDIS_URL). Tanpa Redis: alert dilewati, penanda tidak diset."""
    global _publisher
    if _publisher is None and os.environ.get("COSTGW_REDIS_URL"):
        _publisher = RedisPublisher(os.environ["COSTGW_REDIS_URL"])
    return _publisher


def _alerts(conn: psycopg.Connection, blocked_scope: str | None = None, usage_event_id: int | None = None) -> None:
    pub = get_publisher()
    if pub is None:
        return
    try:
        check_budget_alerts(conn, pub, blocked_scope=blocked_scope)
        if usage_event_id is not None:
            check_estimate(conn, pub, usage_event_id)
    except Exception as e:  # alert tidak boleh menggagalkan jawaban LLM; dicoba lagi di panggilan berikutnya
        log.warning("alert budget gagal: %s", type(e).__name__)


def dsn() -> str:
    return os.environ["COSTGW_DATABASE_URL"]


def require_token(authorization: str = Header(default="")) -> None:
    expected = get_secret("costgw_service_token")
    given = authorization.removeprefix("Bearer ").strip()
    if not given or not hmac.compare_digest(given, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


class CompleteRequest(BaseModel):
    agent_role: str
    system: str
    messages: list[dict[str, Any]] = Field(min_length=1)
    run_id: int | None = None
    step_id: int | None = None
    lead_id: int | None = None
    content_id: int | None = None
    # retry setelah OUTPUT_TRUNCATED (§6.3): max_tokens ×2, sekali (dibatasi 1–2)
    max_tokens_multiplier: int = Field(default=1, ge=1, le=2)


def load_agent(conn: psycopg.Connection, role: str) -> AgentConfig:
    row = conn.execute(
        "SELECT role, model, max_tokens, priority, effort, timeout_s, chars_per_token, provider "
        "FROM agents WHERE role = %s AND enabled", (role,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"agent {role} tidak ada / nonaktif")
    return AgentConfig(*row)


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness: proses hidup. Dipakai healthcheck platform; sengaja TIDAK menyentuh DB."""
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    """Readiness: koneksi DB sebagai app_costgw berhasil (untuk diagnosis & monitor)."""
    try:
        with psycopg.connect(dsn(), connect_timeout=5) as c:
            c.execute("SELECT 1")
    except Exception as e:  # pesan ringkas, tanpa membocorkan DSN
        raise HTTPException(status_code=503, detail={"error": "DB_UNAVAILABLE", "detail": type(e).__name__})
    return {"status": "ready"}


def require_admin_token(authorization: str = Header(default="")) -> None:
    """Token terpisah dari token LLM: hanya api yang memegangnya (worker tidak bisa mengubah budget)."""
    expected = get_secret("costgw_admin_token")
    given = authorization.removeprefix("Bearer ").strip()
    if not given or not hmac.compare_digest(given, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


class BudgetLimitRequest(BaseModel):
    scope: str
    limit_idr: int
    admin_user_id: int


@app.post("/v1/admin/budget-limit", dependencies=[Depends(require_admin_token)])
def admin_budget_limit(req: BudgetLimitRequest) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        try:
            result = set_budget_limit(conn, scope=req.scope, limit_idr=req.limit_idr,
                                      admin_user_id=req.admin_user_id)
        except InvalidBudget as e:
            raise HTTPException(422, {"error": "INVALID_BUDGET", "detail": str(e)})
        _alerts(conn)  # limit diturunkan di bawah pemakaian → alert langsung
        return result


class MarkupRequest(BaseModel):
    value: Decimal
    admin_user_id: int


class PriceRequest(BaseModel):
    service: str
    model: str
    unit: str
    unit_basis: str
    price_usd: Decimal
    admin_user_id: int


class AdjustmentRequest(BaseModel):
    service: str
    amount_usd: Decimal
    note: str = Field(min_length=1, max_length=500)
    admin_user_id: int


def _admin_call(fn, **kw) -> dict[str, Any]:
    with pooled(dsn(), autocommit=True) as conn:
        try:
            return fn(conn, **kw)
        except (InvalidBudget, StaleFxError) as e:
            raise HTTPException(422, {"error": "INVALID", "detail": str(e)})


@app.post("/v1/admin/fx-markup", dependencies=[Depends(require_admin_token)])
def admin_fx_markup(req: MarkupRequest) -> dict[str, Any]:
    return _admin_call(set_fx_markup, value=req.value, admin_user_id=req.admin_user_id)


@app.post("/v1/admin/price", dependencies=[Depends(require_admin_token)])
def admin_price(req: PriceRequest) -> dict[str, Any]:
    return _admin_call(set_price, **req.model_dump())


class TopupRequest(BaseModel):
    service: str
    amount_usd: Decimal
    amount_idr: int
    reference: str = Field(default="", max_length=100)
    admin_user_id: int


@app.post("/v1/admin/topup", dependencies=[Depends(require_admin_token)])
def admin_topup(req: TopupRequest) -> dict[str, Any]:
    return _admin_call(record_topup, **req.model_dump())


@app.post("/v1/admin/adjustment", dependencies=[Depends(require_admin_token)])
def admin_adjustment(req: AdjustmentRequest) -> dict[str, Any]:
    out = _admin_call(record_adjustment, **req.model_dump())
    with pooled(dsn(), autocommit=True) as conn:
        _alerts(conn)  # adjustment bisa melewati ambang 80%/100%
    return out


@app.post("/v1/llm/complete", dependencies=[Depends(require_token)])
def complete(req: CompleteRequest) -> dict[str, Any]:
    ids = dict(run_id=req.run_id, step_id=req.step_id, lead_id=req.lead_id, content_id=req.content_id)
    with pooled(dsn(), autocommit=True) as conn:
        agent = load_agent(conn, req.agent_role)
        if req.max_tokens_multiplier > 1:
            agent = dataclasses.replace(agent, max_tokens=agent.max_tokens * req.max_tokens_multiplier)
        try:
            if agent.provider == "claude":
                client = anthropic.Anthropic(api_key=get_secret("anthropic_api_key"))
                out = call_claude(conn, client, agent, system=req.system, messages=req.messages,
                                  fx_markup=current_fx_markup(conn), **ids)
            else:
                client = openai.OpenAI(api_key=get_secret("deepseek_api_key"),
                                       base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"))
                out = call_openai_compatible(conn, client, agent, system=req.system, messages=req.messages,
                                             fx_markup=current_fx_markup(conn), **ids)
        except budget.ProviderNotAllowed as e:
            raise HTTPException(403, {"error": "PROVIDER_NOT_ALLOWED", "detail": str(e)})
        except budget.BudgetExceeded as e:
            _alerts(conn, blocked_scope=e.scope)
            raise HTTPException(409, {"error": "BUDGET_EXCEEDED", "detail": str(e)})
        except (budget.BudgetNotConfigured, PriceNotConfigured, StaleFxError) as e:
            raise HTTPException(503, {"error": "COST_CONFIG", "detail": str(e)})
        except ProviderBalanceExhausted as e:
            raise HTTPException(503, {"error": "PROVIDER_BALANCE", "detail": str(e)})
        except OutputTruncated as e:
            raise HTTPException(422, {"error": "OUTPUT_TRUNCATED", "detail": str(e)})
        except ModelRefused as e:
            raise HTTPException(422, {"error": "MODEL_REFUSED", "detail": str(e)})
        except (openai.APIStatusError, anthropic.APIStatusError) as e:
            # provider error (mis. 503 sibuk): reservasi sudah dibatalkan adapter; boleh dicoba ulang pemanggil
            code = getattr(e, "status_code", 0) or 0
            raise HTTPException(503 if code >= 500 or code == 429 else 502,
                                {"error": "PROVIDER_UNAVAILABLE", "detail": f"provider HTTP {code}"})
        except (openai.APIConnectionError, anthropic.APIConnectionError) as e:
            raise HTTPException(503, {"error": "PROVIDER_UNAVAILABLE", "detail": type(e).__name__})
        _alerts(conn, usage_event_id=out.usage_event_id)
        row = conn.execute("SELECT cost_idr FROM usage_events WHERE id = %s", (out.usage_event_id,)).fetchone()
    return {"text": out.text, "stop_reason": out.stop_reason, "usage": out.usage,
            "cost_usd": str(out.cost_usd), "cost_idr": row[0] if row else None,
            "usage_event_id": out.usage_event_id}


# ------------------------------------------------------------------ Media: gambar & video (docs/MEDIA_ARCHITECTURE.md)
class ImageRequest(BaseModel):
    prompt: str = Field(min_length=3, max_length=4000)
    size: str = "1024x1024"
    content_id: int | None = None
    run_id: int | None = None


class VideoSubmitRequest(BaseModel):
    prompt: str = Field(min_length=3, max_length=4000)
    seconds: int = Field(ge=4, le=30)
    ratio: str = "9:16"
    resolution: str = "720p"
    reference_images: list[str] = Field(default_factory=list, max_length=30)
    content_id: int | None = None
    run_id: int | None = None


class VideoPollRequest(BaseModel):
    job_id: int


def _media_call(fn) -> dict[str, Any]:
    """fn(conn) → hasil. Memetakan error Media adapter ke HTTP (pola sama dengan /v1/llm/complete)."""
    from . import media
    with pooled(dsn(), autocommit=True) as conn:
        try:
            out = fn(conn)
        except media.MediaNotConfigured as e:
            raise HTTPException(503, {"error": "MEDIA_NOT_CONFIGURED", "detail": str(e)})
        except budget.BudgetExceeded as e:
            _alerts(conn, blocked_scope=e.scope)
            raise HTTPException(409, {"error": "BUDGET_EXCEEDED", "detail": str(e)})
        except (budget.BudgetNotConfigured, PriceNotConfigured, StaleFxError) as e:
            raise HTTPException(503, {"error": "COST_CONFIG", "detail": str(e)})
        except media.MediaUnknown as e:   # JANGAN diulang otomatis (Seedance tanpa idempotency)
            raise HTTPException(504, {"error": "MEDIA_UNKNOWN", "detail": str(e)})
        except media.MediaError as e:
            raise HTTPException(502, {"error": "PROVIDER_REJECTED", "detail": str(e)})
        except ValueError as e:
            raise HTTPException(422, {"error": "BAD_MEDIA_PARAMS", "detail": str(e)})
        except LookupError as e:
            raise HTTPException(404, {"error": "NOT_FOUND", "detail": str(e)})
        except httpx.HTTPError as e:
            raise HTTPException(503, {"error": "PROVIDER_UNAVAILABLE", "detail": type(e).__name__})
        _alerts(conn, usage_event_id=out.get("usage_event_id"))
    return out


@app.post("/v1/media/image", dependencies=[Depends(require_token)])
def media_image(req: ImageRequest) -> dict[str, Any]:
    from . import media
    try:
        image_p, _video_p = media.providers_from_env()
    except media.MediaNotConfigured as e:
        raise HTTPException(503, {"error": "MEDIA_NOT_CONFIGURED", "detail": str(e)})
    return _media_call(lambda conn: media.generate_image(
        conn, image_p, prompt=req.prompt, size=req.size, content_id=req.content_id, run_id=req.run_id,
        fx_markup=current_fx_markup(conn)))


@app.post("/v1/media/video/submit", dependencies=[Depends(require_token)])
def media_video_submit(req: VideoSubmitRequest) -> dict[str, Any]:
    from . import media
    try:
        _image_p, video_p = media.providers_from_env()
    except media.MediaNotConfigured as e:
        raise HTTPException(503, {"error": "MEDIA_NOT_CONFIGURED", "detail": str(e)})
    return _media_call(lambda conn: media.submit_video(
        conn, video_p, prompt=req.prompt, seconds=req.seconds, ratio=req.ratio, resolution=req.resolution,
        reference_images=req.reference_images, content_id=req.content_id, run_id=req.run_id,
        fx_markup=current_fx_markup(conn)))


@app.post("/v1/media/video/poll", dependencies=[Depends(require_token)])
def media_video_poll(req: VideoPollRequest) -> dict[str, Any]:
    from . import media
    try:
        _image_p, video_p = media.providers_from_env()
    except media.MediaNotConfigured as e:
        raise HTTPException(503, {"error": "MEDIA_NOT_CONFIGURED", "detail": str(e)})
    return _media_call(lambda conn: media.poll_video(conn, video_p, req.job_id))
