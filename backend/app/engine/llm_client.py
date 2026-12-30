"""Klien cost-gateway untuk worker (§6.2). Semua panggilan LLM lewat sini → reserve → panggil → settle."""
from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.secrets import get_secret


class LLMError(RuntimeError):
    """Gagal permanen untuk langkah ini (output terpotong, ditolak model, konfigurasi)."""


class BudgetBlocked(LLMError):
    """409 BUDGET_EXCEEDED → run BLOCKED_BUDGET, dilanjutkan dari langkah yang sama."""


class LLMUnavailable(LLMError):
    """Gateway/provider sementara tidak tersedia (boleh dicoba ulang nanti)."""


@dataclass
class LLMReply:
    text: str
    usage_event_id: int | None
    cost_usd: str
    cost_idr: int | None = None


class CostGatewayClient:
    def __init__(self, base_url: str | None = None, token: str | None = None, *, transport=None):
        self._c = httpx.Client(base_url=base_url or os.environ.get("COSTGW_URL", "http://localhost:8100"),
                               headers={"Authorization": f"Bearer {token or get_secret('costgw_service_token')}"},
                               timeout=200, transport=transport)

    def complete(self, agent_role: str, system: str, user: str, *, images: list[bytes] | None = None,
                 **ids: Any) -> LLMReply:
        content: Any = user
        if images:  # format OpenAI-compatible: teks + gambar (data URL base64)
            from app.core.media import sniff_type
            content = [{"type": "text", "text": user}] + [
                {"type": "image_url", "image_url": {
                    "url": f"data:{sniff_type(b) or 'image/jpeg'};base64,{base64.b64encode(b).decode()}"}}
                for b in images]
        try:
            r = self._c.post("/v1/llm/complete", json={"agent_role": agent_role, "system": system,
                                                        "messages": [{"role": "user", "content": content}], **ids})
        except httpx.HTTPError as e:
            raise LLMUnavailable(f"cost-gateway tidak bisa dihubungi: {type(e).__name__}") from e
        if r.status_code == 200:
            d = r.json()
            return LLMReply(d["text"], d.get("usage_event_id"), d.get("cost_usd", "0"), d.get("cost_idr"))
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = None
        err = detail.get("error") if isinstance(detail, dict) else None
        extra = detail.get("detail") if isinstance(detail, dict) else None
        msg = f"{r.status_code} {err or detail}" + (f": {str(extra)[:150]}" if extra else "")
        if r.status_code == 409 and err == "BUDGET_EXCEEDED":
            raise BudgetBlocked(msg)
        if r.status_code in (502, 503, 504) and err != "COST_CONFIG":
            raise LLMUnavailable(msg)
        raise LLMError(msg)

    # ------------------------------------------------------------ media (docs/MEDIA_ARCHITECTURE.md)
    def _media(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            r = self._c.post(path, json=body)
        except httpx.HTTPError as e:
            raise LLMUnavailable(f"cost-gateway tidak bisa dihubungi: {type(e).__name__}") from e
        if r.status_code == 200:
            return r.json()
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = None
        err = detail.get("error") if isinstance(detail, dict) else None
        extra = detail.get("detail") if isinstance(detail, dict) else None
        msg = f"{r.status_code} {err or detail}" + (f": {str(extra)[:150]}" if extra else "")
        if r.status_code == 409 and err == "BUDGET_EXCEEDED":
            raise BudgetBlocked(msg)
        if err == "MEDIA_UNKNOWN":
            raise MediaUnknown(msg)
        if r.status_code in (503, 504) and err not in ("COST_CONFIG", "MEDIA_NOT_CONFIGURED"):
            raise LLMUnavailable(msg)
        raise LLMError(msg)

    def image(self, prompt: str, *, size: str = "1080x1350", content_id: int | None = None,
              run_id: int | None = None) -> dict[str, Any]:
        """→ {"job_id", "images_b64": [...], "cost_idr", "provider"}. Disimpan ke storage oleh pemanggil."""
        return self._media("/v1/media/image", {"prompt": prompt, "size": size, "content_id": content_id,
                                               "run_id": run_id})

    def video_submit(self, prompt: str, *, seconds: int, content_id: int | None = None, run_id: int | None = None,
                     reference_images: list[str] | None = None) -> dict[str, Any]:
        return self._media("/v1/media/video/submit", {
            "prompt": prompt, "seconds": seconds, "content_id": content_id, "run_id": run_id,
            "reference_images": reference_images or []})

    def video_poll(self, job_id: int) -> dict[str, Any]:
        return self._media("/v1/media/video/poll", {"job_id": job_id})


class MediaUnknown(LLMError):
    """Submit video tidak pasti (timeout). Jangan diulang otomatis — cek manual."""


def parse_json(text: str) -> dict[str, Any]:
    """Model kadang membungkus JSON dengan ``` atau kalimat; ambil objek {...} pertama yang valid."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        v = json.loads(t)
        if isinstance(v, dict):
            return v
    except ValueError:
        pass
    start = t.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(t)):
            depth += {"{": 1, "}": -1}.get(t[i], 0)
            if depth == 0:
                try:
                    v = json.loads(t[start:i + 1])
                    if isinstance(v, dict):
                        return v
                except ValueError:
                    break
                break
        start = t.find("{", start + 1)
    raise LLMError("output bukan JSON valid")
