"""Compose video Reels (MEDIA_ARCHITECTURE §6, ARCHITECTURE §4.3 langkah 4–5) dengan FFmpeg.

Normalisasi ke 1080×1920 (9:16, `fit: cover`), 30 fps, H.264 (yuv420p) + AAC 128k, `+faststart`, lalu divalidasi
`ffprobe` (codec, ukuran, durasi ≤ 90 dtk). File yang tidak lolos TIDAK boleh lanjut (container IG akan ERROR).

Dilewati (video mentah dipakai apa adanya) bila: video dari provider palsu (`ara-fake-media`, tes tanpa token)
atau FFmpeg tidak tersedia (tes lokal Windows). Di image Docker FFmpeg terpasang.
[M5] subtitle dari transkrip Whisper + logo ARA + end-card CTA.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

FAKE_MARK = b"ara-fake-media"
REELS_W, REELS_H, FPS, MAX_SECONDS = 1080, 1920, 30, 90


class ComposeError(RuntimeError):
    pass


def available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         capture_output=True, timeout=60, check=False)
    if out.returncode != 0:
        raise ComposeError(f"ffprobe gagal: {out.stderr.decode(errors='ignore')[:200]}")
    return json.loads(out.stdout)


def validate_reels(info: dict) -> list[str]:
    """Daftar masalah (kosong = lolos spesifikasi Reels)."""
    issues = []
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if v is None:
        return ["tidak ada stream video"]
    if v.get("codec_name") != "h264":
        issues.append(f"codec video {v.get('codec_name')} (harus h264)")
    if (int(v.get("width", 0)), int(v.get("height", 0))) != (REELS_W, REELS_H):
        issues.append(f"ukuran {v.get('width')}x{v.get('height')} (harus {REELS_W}x{REELS_H})")
    if a is not None and a.get("codec_name") != "aac":
        issues.append(f"codec audio {a.get('codec_name')} (harus aac)")
    dur = float(info.get("format", {}).get("duration") or 0)
    if not 3 <= dur <= MAX_SECONDS:
        issues.append(f"durasi {dur:.1f} dtk (3–{MAX_SECONDS})")
    return issues


def compose(raw: bytes) -> tuple[bytes, str]:
    """→ (video final, keterangan). Gagal validasi → ComposeError."""
    if FAKE_MARK in raw[:200]:
        return raw, "dilewati: video uji (provider palsu)"
    if not available():
        return raw, "dilewati: FFmpeg tidak tersedia"
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in.mp4", Path(d) / "out.mp4"
        src.write_bytes(raw)
        vf = (f"scale={REELS_W}:{REELS_H}:force_original_aspect_ratio=increase,"
              f"crop={REELS_W}:{REELS_H},fps={FPS},format=yuv420p")
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "21", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart",
               "-t", str(MAX_SECONDS), str(dst)]
        run = subprocess.run(cmd, capture_output=True, timeout=600, check=False)
        if run.returncode != 0 or not dst.exists():
            raise ComposeError(f"ffmpeg gagal: {run.stderr.decode(errors='ignore')[:300]}")
        issues = validate_reels(probe(dst))
        if issues:
            raise ComposeError("hasil tidak sesuai spesifikasi Reels: " + "; ".join(issues))
        return dst.read_bytes(), "1080x1920 h264/aac 30fps"
