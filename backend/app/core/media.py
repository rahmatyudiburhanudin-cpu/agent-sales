"""Penyimpanan aset media (§4.1, §4.4): object key = hash isi (immutable), S3-compatible atau folder lokal.

    store = media_store_from_env()
    key = store.put_bytes(data, "image/jpeg")      # "media/<sha256>.jpg" — idempoten
    store.get_bytes(key) / store.presign_get(key, 3600)

Env: MEDIA_S3_ENDPOINT, MEDIA_S3_BUCKET, MEDIA_S3_ACCESS_KEY, MEDIA_S3_SECRET_KEY, MEDIA_S3_REGION (auto)
     atau MEDIA_DIR (default /media) untuk server tanpa S3 / tes.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Protocol

EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "video/mp4": "mp4"}
KEY_RE = re.compile(r"^media/[0-9a-f]{64}\.(jpg|png|webp|mp4)$")
MAX_BYTES = 10 * 1024 * 1024  # 10 MB per gambar (feed IG)
MAX_VIDEO_BYTES = 200 * 1024 * 1024  # video Reels hasil generate (30 dtk 1080p ≈ 10–40 MB)


class MediaError(ValueError):
    pass


def sniff_type(data: bytes) -> str | None:
    """Tipe dari magic bytes (bukan dari klaim pengirim)."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp":
        return "video/mp4"
    return None


def key_for(data: bytes) -> str:
    ctype = sniff_type(data)
    if ctype is None:
        raise MediaError("format tidak didukung (JPEG/PNG/WebP, atau MP4 untuk video)")
    if len(data) > (MAX_VIDEO_BYTES if ctype == "video/mp4" else MAX_BYTES):
        raise MediaError("file terlalu besar (gambar maks 10 MB, video maks 200 MB)")
    return f"media/{hashlib.sha256(data).hexdigest()}.{EXT[ctype]}"


class MediaStore(Protocol):
    def put_bytes(self, data: bytes) -> str: ...
    def get_bytes(self, key: str) -> bytes: ...


class DirMediaStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def put_bytes(self, data: bytes) -> str:
        key = key_for(data)
        dst = self.root / key
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
        return key

    def get_bytes(self, key: str) -> bytes:
        if not KEY_RE.match(key):
            raise MediaError("key tidak valid")
        return (self.root / key).read_bytes()


class S3MediaStore:
    def __init__(self, endpoint: str, bucket: str, access_key: str, secret_key: str, region: str = "auto"):
        import boto3
        from botocore.config import Config
        self.bucket = bucket
        self.s3 = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=access_key,
                               aws_secret_access_key=secret_key, region_name=region,
                               config=Config(s3={"addressing_style": "virtual"}, retries={"max_attempts": 3}))

    def put_bytes(self, data: bytes) -> str:
        key = key_for(data)
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=sniff_type(data))
        return key

    def get_bytes(self, key: str) -> bytes:
        if not KEY_RE.match(key):
            raise MediaError("key tidak valid")
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def presign_get(self, key: str, expires_s: int = 3600) -> str:
        return self.s3.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key},
                                              ExpiresIn=expires_s)


def media_store_from_env() -> MediaStore:
    if os.environ.get("MEDIA_S3_BUCKET"):
        return S3MediaStore(os.environ["MEDIA_S3_ENDPOINT"], os.environ["MEDIA_S3_BUCKET"],
                            os.environ["MEDIA_S3_ACCESS_KEY"], os.environ["MEDIA_S3_SECRET_KEY"],
                            os.environ.get("MEDIA_S3_REGION", "auto"))
    return DirMediaStore(os.environ.get("MEDIA_DIR", "/media"))
