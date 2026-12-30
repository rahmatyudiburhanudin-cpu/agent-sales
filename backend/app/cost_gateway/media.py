"""Media adapter cost-gateway: generate GAMBAR (Seedream) & VIDEO (Seedance) — docs/MEDIA_ARCHITECTURE.md.

Pola sama dengan LLM: reserve → panggil provider → settle (ledger append-only). Satu baris `media_jobs` per panggilan.
- Gambar: sinkron. Gagal sebelum/ketika provider menolak → reservasi dibatalkan (tanpa biaya).
- Video: async. submit → `provider_job_id` disimpan SEGERA. Seedance TIDAK punya idempotency → POST tidak pernah
  diulang otomatis; timeout/putus saat submit → job UNKNOWN, reservasi dibiarkan (sweeper menutupnya dengan
  ESTIMASI — tidak pernah dianggap gratis) dan dicek manual. poll → `succeeded` → settle dari completion_tokens.
- cost-gateway TIDAK menyimpan ke storage: hasil dikembalikan (base64 / URL provider) ke worker yang menyalinnya.

Provider dipilih env `MEDIA_PROVIDER`: `fake` (tes tanpa token; PNG/MP4 deterministik, ditandai provider='fake'
sehingga ig-gateway menolak mempostingnya) atau `byteplus` (key `byteplus_api_key`, `BYTEPLUS_BASE_URL`).
Endpoint & bentuk respons BytePlus diverifikasi saat spike (M4); dites dengan httpx.MockTransport.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import zlib
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any, Protocol

import httpx
import psycopg

from . import budget
from .money import latest_fx
from .pricing import load_rates

IMAGE_TTL = timedelta(minutes=10)
VIDEO_TTL = timedelta(hours=3)
# Seedance: token = detik × W × H × 24 / 1024  (720p 9:16 = 720×1280 → 21.600 token/detik)
VIDEO_PX = {"480p": (480, 854), "720p": (720, 1280), "1080p": (1080, 1920)}
RATIOS = ("9:16", "16:9", "1:1")
IMAGE_SIZES = ("1024x1024", "1080x1350", "1080x1920")


class MediaError(RuntimeError):
    """Provider menolak / gagal pasti (bukan jaringan). Reservasi dibatalkan."""


class MediaUnknown(RuntimeError):
    """Hasil submit tidak diketahui (timeout/putus setelah request terkirim). JANGAN diulang otomatis."""


class MediaNotConfigured(RuntimeError):
    pass


def video_tokens(seconds: int, resolution: str = "720p", ratio: str = "9:16") -> int:
    w, h = VIDEO_PX[resolution]
    if ratio == "16:9":
        w, h = h, w
    elif ratio == "1:1":
        w = h = min(w, h)
    return seconds * w * h * 24 // 1024


# ------------------------------------------------------------------ provider
@dataclass
class ImageResult:
    images: list[bytes]
    provider_request_id: str | None = None


@dataclass
class VideoStatus:
    state: str                          # queued | running | succeeded | failed | expired | cancelled
    video_url: str | None = None
    video_bytes: bytes | None = None
    completion_tokens: int | None = None
    error: str | None = None
    raw: dict = field(default_factory=dict)


class ImageProvider(Protocol):
    name: str
    model: str

    def generate(self, prompt: str, size: str) -> ImageResult: ...


class VideoProvider(Protocol):
    name: str
    model: str

    def submit(self, prompt: str, *, seconds: int, ratio: str, resolution: str,
               reference_images: list[str]) -> str: ...

    def status(self, provider_job_id: str) -> VideoStatus: ...


def fake_png(seed: str, w: int = 96, h: int = 96) -> bytes:
    """PNG valid (Python murni) dengan warna dari hash prompt — pengganti gambar asli saat tes."""
    d = hashlib.sha256(seed.encode()).digest()
    rows = b"".join(b"\x00" + bytes([d[0], d[1] ^ (y * 2 % 256), d[2]]) * w for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"tEXt", b"Comment\x00ara-fake-media") + chunk(b"IDAT", zlib.compress(rows))
            + chunk(b"IEND", b""))


FAKE_MP4_MARK = b"ara-fake-media"


class FakeImageProvider:
    name, model = "fake", "fake-image"

    def generate(self, prompt: str, size: str) -> ImageResult:
        return ImageResult([fake_png(prompt + size)], provider_request_id="fake-img")


class FakeVideoProvider:
    """Async disimulasikan & stateless antar-request (parameter ada di id job palsu): poll ke-1..N-1 'running',
    berikutnya 'succeeded' (N = env FAKE_VIDEO_POLLS, default 1 = langsung jadi)."""
    name, model = "fake", "fake-video"
    _polls: dict[str, int] = {}   # per proses; cukup untuk simulasi

    def submit(self, prompt: str, *, seconds: int, ratio: str, resolution: str, reference_images: list[str]) -> str:
        return f"fake-{seconds}-{resolution}-{ratio.replace(':', 'x')}-{os.urandom(6).hex()}"

    def status(self, provider_job_id: str) -> VideoStatus:
        n = self._polls.get(provider_job_id, 0) + 1
        self._polls[provider_job_id] = n
        if n < int(os.environ.get("FAKE_VIDEO_POLLS", "1")):
            return VideoStatus("running")
        try:
            _, seconds, resolution, ratio, _r = provider_job_id.split("-")
            tokens = video_tokens(int(seconds), resolution, ratio.replace("x", ":"))
        except ValueError:
            return VideoStatus("failed", error="id job palsu tidak dikenal")
        body = b"\x00\x00\x00\x18ftypmp42" + FAKE_MP4_MARK + provider_job_id.encode()
        return VideoStatus("succeeded", video_bytes=body, completion_tokens=tokens)


class BytePlusError(MediaError):
    pass


class _BytePlus:
    def __init__(self, api_key: str, base_url: str | None = None, http: httpx.Client | None = None):
        self.base = (base_url or os.environ.get("BYTEPLUS_BASE_URL")
                     or "https://ark.ap-southeast.bytepluses.com/api/v3").rstrip("/")
        self.http = http or httpx.Client(timeout=120)
        self.headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def _json(self, r: httpx.Response) -> dict:
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or (isinstance(data, dict) and data.get("error")):
            err = data.get("error") if isinstance(data, dict) else None
            msg = (err.get("message") if isinstance(err, dict) else None) or r.text[:200]
            raise BytePlusError(f"HTTP {r.status_code}: {msg}"[:300])
        return data


class SeedreamProvider(_BytePlus):
    """Seedream (images/generations, sinkron). Verifikasi nama model & field saat spike."""
    name = "seedream"

    def __init__(self, api_key: str, **kw):
        super().__init__(api_key, **kw)
        self.model = os.environ.get("SEEDREAM_MODEL", "seedream-4-0-250828")

    def generate(self, prompt: str, size: str) -> ImageResult:
        r = self.http.post(f"{self.base}/images/generations", headers=self.headers, json={
            "model": self.model, "prompt": prompt, "size": size,
            "response_format": "b64_json", "watermark": False})
        data = self._json(r)
        imgs = [base64.b64decode(d["b64_json"]) for d in data.get("data") or [] if d.get("b64_json")]
        if not imgs:
            raise BytePlusError("respons tanpa gambar")
        return ImageResult(imgs, provider_request_id=r.headers.get("x-request-id"))


class SeedanceProvider(_BytePlus):
    """Seedance (contents/generations/tasks, async). Kontrak dari ARCHITECTURE.md §4.3."""
    name = "seedance"

    def __init__(self, api_key: str, **kw):
        super().__init__(api_key, **kw)
        self.model = os.environ.get("SEEDANCE_MODEL", "doubao-seedance-2-5-260628")

    def submit(self, prompt: str, *, seconds: int, ratio: str, resolution: str, reference_images: list[str]) -> str:
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        content += [{"type": "image_url", "image_url": {"url": u}, "role": "reference_image"} for u in reference_images]
        try:
            r = self.http.post(f"{self.base}/contents/generations/tasks", headers=self.headers, json={
                "model": self.model, "content": content, "ratio": ratio, "duration": seconds,
                "resolution": resolution, "generate_audio": True, "watermark": False})
        except httpx.TimeoutException as e:   # request mungkin sudah diterima → tidak boleh diulang
            raise MediaUnknown(f"timeout submit video ({type(e).__name__})") from e
        jid = self._json(r).get("id")
        if not jid:
            raise BytePlusError("respons submit tanpa id")
        return str(jid)

    def status(self, provider_job_id: str) -> VideoStatus:
        data = self._json(self.http.get(f"{self.base}/contents/generations/tasks/{provider_job_id}",
                                        headers=self.headers))
        err = data.get("error") or {}
        return VideoStatus(str(data.get("status") or ""), video_url=(data.get("content") or {}).get("video_url"),
                           completion_tokens=(data.get("usage") or {}).get("completion_tokens"),
                           error=err.get("message") if isinstance(err, dict) else None, raw=data)


def providers_from_env() -> tuple[ImageProvider, VideoProvider]:
    mode = os.environ.get("MEDIA_PROVIDER", "").strip().lower()
    if mode == "fake":
        return FakeImageProvider(), FakeVideoProvider()
    if mode == "byteplus":
        from app.core.secrets import get_secret
        key = get_secret("byteplus_api_key")
        return SeedreamProvider(key), SeedanceProvider(key)
    raise MediaNotConfigured("MEDIA_PROVIDER belum diset (fake | byteplus)")


# ------------------------------------------------------------------ ledger
SERVICE = {"image": "seedream", "video": "seedance"}


def _phash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode()).hexdigest()


def generate_image(conn: psycopg.Connection, provider: ImageProvider, *, prompt: str, size: str = "1024x1024",
                   fx_markup: Decimal, content_id: int | None = None, run_id: int | None = None,
                   priority: str = "P1") -> dict[str, Any]:
    if size not in IMAGE_SIZES:
        raise ValueError(f"ukuran gambar tidak didukung: {size}")
    rates = load_rates(conn, "seedream", provider.model)
    est = rates["image"].cost(1)
    res = budget.reserve(conn, service="seedream", model=provider.model, priority=priority, est_cost_usd=est,
                         fx_rate=latest_fx(conn), fx_markup=fx_markup, expires_in=IMAGE_TTL, agent="image",
                         run_id=run_id, content_id=content_id)
    jid = conn.execute(
        "INSERT INTO media_jobs (kind, provider, model, content_id, run_id, reservation_id, status, prompt_hash, "
        "params_json) VALUES ('image', %s, %s, %s, %s, %s, 'SUBMITTED', %s, %s) RETURNING id",
        (provider.name, provider.model, content_id, run_id, res.id, _phash(prompt),
         json.dumps({"size": size}))).fetchone()[0]
    try:
        out = provider.generate(prompt, size)
    except Exception as e:  # noqa: BLE001 — gagal sebelum ada hasil: tanpa biaya
        budget.cancel(conn, res.id)
        conn.execute("UPDATE media_jobs SET status = 'FAILED', error = %s, finished_at = now() WHERE id = %s",
                     (f"{type(e).__name__}: {e}"[:300], jid))
        raise MediaError(str(e)[:200]) from e
    actual = rates["image"].cost(len(out.images))
    ev = budget.settle(conn, res.id, actual_cost_usd=actual, usage={
        "unit": "image", "quantity": len(out.images), "provider_request_id": out.provider_request_id})
    cost_idr = conn.execute("SELECT cost_idr FROM usage_events WHERE id = %s", (ev,)).fetchone()[0]
    conn.execute("UPDATE media_jobs SET status = 'SUCCEEDED', cost_idr = %s, finished_at = now() WHERE id = %s",
                 (cost_idr, jid))
    return {"job_id": jid, "provider": provider.name, "model": provider.model, "cost_idr": cost_idr,
            "usage_event_id": ev, "images_b64": [base64.b64encode(b).decode() for b in out.images]}


def submit_video(conn: psycopg.Connection, provider: VideoProvider, *, prompt: str, seconds: int,
                 fx_markup: Decimal, ratio: str = "9:16", resolution: str = "720p",
                 reference_images: list[str] | None = None, content_id: int | None = None,
                 run_id: int | None = None, priority: str = "P1") -> dict[str, Any]:
    if not 4 <= seconds <= 30 or ratio not in RATIOS or resolution not in VIDEO_PX:
        raise ValueError("parameter video tidak valid (4–30 detik, rasio/resolusi didukung)")
    rates = load_rates(conn, "seedance", provider.model)
    est_tokens = video_tokens(seconds, resolution, ratio)
    est = rates["video_token"].cost(est_tokens)
    res = budget.reserve(conn, service="seedance", model=provider.model, priority=priority, est_cost_usd=est,
                         fx_rate=latest_fx(conn), fx_markup=fx_markup, expires_in=VIDEO_TTL, agent="video",
                         run_id=run_id, content_id=content_id)
    params = {"seconds": seconds, "ratio": ratio, "resolution": resolution, "est_tokens": est_tokens,
              "references": len(reference_images or [])}
    jid = conn.execute(
        "INSERT INTO media_jobs (kind, provider, model, content_id, run_id, reservation_id, status, prompt_hash, "
        "params_json) VALUES ('video', %s, %s, %s, %s, %s, 'SUBMITTED', %s, %s) RETURNING id",
        (provider.name, provider.model, content_id, run_id, res.id, _phash(prompt), json.dumps(params))).fetchone()[0]
    try:
        pjid = provider.submit(prompt, seconds=seconds, ratio=ratio, resolution=resolution,
                               reference_images=reference_images or [])
    except MediaUnknown as e:
        conn.execute("UPDATE budget_reservations SET submit_state = 'UNKNOWN' WHERE id = %s", (res.id,))
        conn.execute("UPDATE media_jobs SET status = 'UNKNOWN', error = %s WHERE id = %s", (str(e)[:300], jid))
        raise
    except Exception as e:  # noqa: BLE001 — provider menolak pasti → tanpa biaya
        budget.cancel(conn, res.id)
        conn.execute("UPDATE media_jobs SET status = 'FAILED', error = %s, finished_at = now() WHERE id = %s",
                     (f"{type(e).__name__}: {e}"[:300], jid))
        raise MediaError(str(e)[:200]) from e
    conn.execute("UPDATE budget_reservations SET provider_job_id = %s, submit_state = 'SUBMITTED' WHERE id = %s",
                 (pjid, res.id))
    conn.execute("UPDATE media_jobs SET provider_job_id = %s, status = 'RUNNING' WHERE id = %s", (pjid, jid))
    return {"job_id": jid, "provider_job_id": pjid, "status": "RUNNING", "est_tokens": est_tokens}


TERMINAL_FAIL = ("failed", "expired", "cancelled")


def poll_video(conn: psycopg.Connection, provider: VideoProvider, job_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT status, provider_job_id, reservation_id, model, cost_idr, error FROM media_jobs "
                       "WHERE id = %s AND kind = 'video'", (job_id,)).fetchone()
    if row is None:
        raise LookupError("media job tidak ada")
    status, pjid, rid, model, cost_idr, err = row
    if status in ("FAILED", "UNKNOWN") or not pjid:
        return {"job_id": job_id, "status": status, "error": err}
    st = provider.status(pjid)
    out: dict[str, Any] = {"job_id": job_id, "provider_job_id": pjid}
    if st.state == "succeeded":
        if status != "SUCCEEDED":   # settle SEKALI; poll berikutnya hanya mengambil ulang hasil
            rates = load_rates(conn, "seedance", model)
            tokens = st.completion_tokens
            if tokens is None:      # provider tidak melapor → pakai estimasi (konservatif)
                tokens = int((conn.execute("SELECT params_json->>'est_tokens' FROM media_jobs WHERE id = %s",
                                           (job_id,)).fetchone()[0]) or 0)
            ev = budget.settle(conn, rid, actual_cost_usd=rates["video_token"].cost(tokens), usage={
                "unit": "video_token", "quantity": tokens, "provider_request_id": pjid})
            cost_idr = conn.execute("SELECT cost_idr FROM usage_events WHERE id = %s", (ev,)).fetchone()[0]
            conn.execute("UPDATE media_jobs SET status = 'SUCCEEDED', cost_idr = %s, finished_at = now(), "
                         "params_json = params_json || %s WHERE id = %s",
                         (cost_idr, json.dumps({"completion_tokens": tokens}), job_id))
        out.update(status="SUCCEEDED", cost_idr=cost_idr, video_url=st.video_url,
                   video_b64=base64.b64encode(st.video_bytes).decode() if st.video_bytes else None)
    elif st.state in TERMINAL_FAIL:
        # billing untuk task gagal belum terdokumentasi (§4.3) → dibatalkan; rekonsiliasi menangkap selisih
        budget.cancel(conn, rid)
        conn.execute("UPDATE media_jobs SET status = 'FAILED', error = %s, finished_at = now() WHERE id = %s",
                     (f"{st.state}: {st.error or '-'}"[:300], job_id))
        out.update(status="FAILED", error=f"{st.state}: {st.error or '-'}")
    else:
        conn.execute("UPDATE media_jobs SET status = 'RUNNING' WHERE id = %s AND status = 'SUBMITTED'", (job_id,))
        out.update(status="RUNNING")
    return out
