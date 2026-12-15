"""Backup otomatis PostgreSQL (ARCHITECTURE.md §5.2: rotasi 30 hari).

    python -m app.ops.backup once        # satu backup sekarang
    python -m app.ops.backup loop        # tiap hari jam BACKUP_HOUR WIB (default 02:00)
    python -m app.ops.backup list        # daftar backup di storage
    python -m app.ops.backup download <key> <file>

Alur: pg_dump -Fc (role app_backup = pg_read_all_data, tidak bisa menulis apa pun) → verifikasi pg_restore --list
→ unggah ke storage S3-compatible (bucket Railway / MinIO / S3) → hapus yang lebih tua dari BACKUP_RETENTION_DAYS.
Gagal → notifikasi "backup_failed" ke admin lewat stream notifications. Tanpa S3: disimpan di BACKUP_DIR (lokal).

Env: BACKUP_DATABASE_URL, BACKUP_S3_ENDPOINT, BACKUP_S3_BUCKET, BACKUP_S3_ACCESS_KEY, BACKUP_S3_SECRET_KEY,
     BACKUP_S3_REGION (default auto), BACKUP_DIR (default /backups), BACKUP_RETENTION_DAYS (30), BACKUP_HOUR (2),
     BACKUP_REDIS_URL (notifikasi, opsional).
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

log = logging.getLogger("backup")
PREFIX = "postgres/"
WIB = ZoneInfo("Asia/Jakarta")


class Store(Protocol):
    def put(self, key: str, path: Path) -> None: ...
    def list(self) -> list[tuple[str, datetime, int]]: ...
    def delete(self, key: str) -> None: ...
    def get(self, key: str, path: Path) -> None: ...


class S3Store:
    def __init__(self, endpoint: str, bucket: str, access_key: str, secret_key: str, region: str = "auto"):
        import boto3
        from botocore.config import Config
        self.bucket = bucket
        self.s3 = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=access_key,
                               aws_secret_access_key=secret_key, region_name=region,
                               config=Config(s3={"addressing_style": "virtual"}, retries={"max_attempts": 3}))

    def put(self, key: str, path: Path) -> None:
        self.s3.upload_file(str(path), self.bucket, key)

    def list(self) -> list[tuple[str, datetime, int]]:
        out, token = [], None
        while True:
            kw = {"Bucket": self.bucket, "Prefix": PREFIX, **({"ContinuationToken": token} if token else {})}
            r = self.s3.list_objects_v2(**kw)
            out += [(o["Key"], o["LastModified"], o["Size"]) for o in r.get("Contents", [])]
            if not r.get("IsTruncated"):
                return sorted(out, key=lambda x: x[0])
            token = r["NextContinuationToken"]

    def delete(self, key: str) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=key)

    def get(self, key: str, path: Path) -> None:
        self.s3.download_file(self.bucket, key, str(path))


class DirStore:
    """Untuk server sendiri tanpa S3 (salin folder ini ke lokasi lain!) dan untuk tes."""

    def __init__(self, root: Path | str):
        self.root = Path(root)

    def put(self, key: str, path: Path) -> None:
        dst = self.root / key
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(path.read_bytes())

    def list(self) -> list[tuple[str, datetime, int]]:
        base = self.root / PREFIX
        if not base.exists():
            return []
        return sorted((PREFIX + p.name, datetime.fromtimestamp(p.stat().st_mtime, timezone.utc), p.stat().st_size)
                      for p in base.iterdir() if p.is_file())

    def delete(self, key: str) -> None:
        (self.root / key).unlink(missing_ok=True)

    def get(self, key: str, path: Path) -> None:
        path.write_bytes((self.root / key).read_bytes())


def store_from_env() -> Store:
    if os.environ.get("BACKUP_S3_BUCKET"):
        return S3Store(os.environ["BACKUP_S3_ENDPOINT"], os.environ["BACKUP_S3_BUCKET"],
                       os.environ["BACKUP_S3_ACCESS_KEY"], os.environ["BACKUP_S3_SECRET_KEY"],
                       os.environ.get("BACKUP_S3_REGION", "auto"))
    return DirStore(os.environ.get("BACKUP_DIR", "/backups"))


def _pg_env(dsn: str) -> dict[str, str]:
    """DSN → env PG* supaya password tidak muncul di argumen proses (terlihat di `ps`)."""
    from psycopg.conninfo import conninfo_to_dict
    d = conninfo_to_dict(dsn)
    names = {"host": "PGHOST", "port": "PGPORT", "user": "PGUSER", "password": "PGPASSWORD", "dbname": "PGDATABASE",
             "sslmode": "PGSSLMODE"}
    return {**os.environ, **{env: str(d[k]) for k, env in names.items() if d.get(k) is not None}}


def dump(dsn: str, out: Path) -> None:
    """pg_dump format custom (terkompresi). Error → CalledProcessError (stderr tanpa password)."""
    subprocess.run(["pg_dump", "--format=custom", "--compress=6", "--no-password", f"--file={out}"],
                   check=True, capture_output=True, timeout=1800, env=_pg_env(dsn))
    listing = subprocess.run(["pg_restore", "--list", str(out)], check=True, capture_output=True, timeout=300)
    if b"TABLE DATA" not in listing.stdout:
        raise RuntimeError("backup tidak berisi data tabel")


def backup_once(dsn: str, store: Store, *, retention_days: int = 30, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    key = f"{PREFIX}ara-{now.astimezone(WIB):%Y%m%d-%H%M%S}.dump"
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "db.dump"
        dump(dsn, path)
        size = path.stat().st_size
        store.put(key, path)
    cutoff = now - timedelta(days=retention_days)
    removed = [k for k, ts, _ in store.list() if ts < cutoff and k != key]
    for k in removed:
        store.delete(k)
    return {"key": key, "size": size, "removed": removed}


def _notify(event: dict) -> None:
    url = os.environ.get("BACKUP_REDIS_URL")
    if not url:
        return
    try:
        from app.core.notify import RedisPublisher
        RedisPublisher(url).publish(event)
    except Exception as e:  # noqa: BLE001
        log.warning("notifikasi backup gagal: %s", type(e).__name__)


def run_and_report(dsn: str, store: Store, retention_days: int) -> bool:
    try:
        r = backup_once(dsn, store, retention_days=retention_days)
        log.info("backup ok: %s (%d byte), dihapus %d lama", r["key"], r["size"], len(r["removed"]))
        return True
    except subprocess.CalledProcessError as e:
        reason = (e.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or ["pg_dump gagal"]
        msg = reason[0][:200]
    except Exception as e:  # noqa: BLE001
        msg = f"{type(e).__name__}: {str(e)[:150]}"
    log.error("backup GAGAL: %s", msg)
    _notify({"kind": "backup_failed", "audience": "admin", "reason": msg})
    return False


STARTUP_DELAY_S = 300
RETRY_AFTER = timedelta(minutes=30)
MAX_ATTEMPTS_PER_DAY = 3


class DailySchedule:
    """Sekali sehari setelah jam `hour` WIB. Gagal → dicoba lagi tiap 30 menit, maks. 3 percobaan per hari."""

    def __init__(self, hour: int):
        self.hour = hour
        self.day = None
        self.attempts = 0
        self.done = False
        self.last_try: datetime | None = None

    def due(self, now: datetime) -> bool:
        if now.date() != self.day:
            self.day, self.attempts, self.done, self.last_try = now.date(), 0, False, None
        if self.done or now.hour < self.hour or self.attempts >= MAX_ATTEMPTS_PER_DAY:
            return False
        return self.last_try is None or now - self.last_try >= RETRY_AFTER

    def record(self, now: datetime, ok: bool) -> None:
        self.attempts += 1
        self.last_try = now
        self.done = ok


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    args = argv if argv is not None else sys.argv[1:]
    cmd = args[0] if args else "once"
    store = store_from_env()
    if cmd == "list":
        for k, ts, size in store.list():
            print(f"{k}  {ts:%Y-%m-%d %H:%M} UTC  {size / 1e6:.2f} MB")
        return 0
    if cmd == "download":
        store.get(args[1], Path(args[2]))
        print(f"tersimpan di {args[2]} — restore: pg_restore --clean --if-exists --no-owner -d <DSN> {args[2]}")
        return 0
    dsn = os.environ["BACKUP_DATABASE_URL"]
    days = int(os.environ.get("BACKUP_RETENTION_DAYS", "30"))
    if cmd == "once":
        return 0 if run_and_report(dsn, store, days) else 1
    hour = int(os.environ.get("BACKUP_HOUR", "2"))
    sched = DailySchedule(hour)
    log.info("backup harian aktif (jam %02d:00 WIB, retensi %d hari)", hour, days)
    time.sleep(STARTUP_DELAY_S)  # beri waktu deploy lain (mis. bootstrap user DB) selesai dulu
    while True:
        now = datetime.now(WIB)
        if sched.due(now):
            sched.record(now, run_and_report(dsn, store, days))
        time.sleep(60)


if __name__ == "__main__":
    sys.exit(main())
