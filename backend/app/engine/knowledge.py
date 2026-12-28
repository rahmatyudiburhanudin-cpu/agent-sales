"""Knowledge pack (ARCHITECTURE.md §3): semua knowledge/*.md digabung urut nama → masuk system prompt.

Versi aktif = MAX(knowledge_versions.version); last_material_version dipakai aturan STALE (§6.6).
`kb sync` (catat versi baru + label minor/material) menyusul bersama pricing.yaml.
"""
from __future__ import annotations

import os
from pathlib import Path

import psycopg

DEFAULT_DIR = Path(os.environ.get("KNOWLEDGE_DIR", Path(__file__).resolve().parents[3] / "knowledge"))


def build_pack(directory: Path | str | None = None) -> str:
    d = Path(directory or DEFAULT_DIR)
    parts = [p.read_text(encoding="utf-8").strip() for p in sorted(d.glob("*.md")) if p.name.lower() != "readme.md"]
    return "\n\n".join(x for x in parts if x)


def current_version(conn: psycopg.Connection) -> int | None:
    row = conn.execute("SELECT max(version) FROM knowledge_versions").fetchone()
    return row[0] if row else None


# ------------------------------------------------------------------ kb sync (§6.6)
PRICING_FILE = "05-harga-promo.md"   # setara pricing.yaml di arsitektur: perubahan selalu material


class KnowledgeError(ValueError):
    pass


def _sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sync(conn: psycopg.Connection, *, minor: bool = False, directory: Path | str | None = None,
         git_commit: str | None = None) -> dict:
    """Catat versi knowledge baru bila isi berubah. Material → approval PENDING konten & konten SCHEDULED /
    AWAITING_APPROVAL dengan knowledge_version lama ditandai STALE (worker menjalankan ulang QA → approval baru).
    Dijalankan sebagai worker_role. Versi pertama tidak men-STALE apa pun."""
    d = Path(directory or DEFAULT_DIR)
    pack = build_pack(d)
    pricing_path = d / PRICING_FILE
    pack_sha, pricing_sha = _sha(pack), _sha(pricing_path.read_text(encoding="utf-8") if pricing_path.exists() else "")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(740000001)")  # satu sync pada satu waktu
        last = conn.execute("SELECT version, pack_sha256, pricing_sha256 FROM knowledge_versions "
                            "ORDER BY version DESC LIMIT 1").fetchone()
        if last is not None and last[1] == pack_sha:
            return {"changed": False, "version": last[0]}
        if minor and last is not None and last[2] is not None and last[2] != pricing_sha:
            raise KnowledgeError(f"{PRICING_FILE} berubah: perubahan harga selalu material (hapus --minor)")
        cls = "minor" if (minor and last is not None) else "material"
        version = (last[0] if last else 0) + 1
        conn.execute("INSERT INTO knowledge_versions (version, git_commit, change_class, tokens, pack_sha256, "
                     "pricing_sha256) VALUES (%s, %s, %s, %s, %s, %s)",
                     (version, git_commit, cls, len(pack) // 3, pack_sha, pricing_sha))
        stale = {"approvals": 0, "content": 0}
        if cls == "material" and last is not None:
            stale["approvals"] = conn.execute(
                "UPDATE approvals SET status = 'STALE' WHERE subject_type = 'content' AND status IN ('PENDING', 'APPROVED') "
                "AND coalesce(knowledge_version, 0) < %s AND NOT EXISTS (SELECT 1 FROM publish_jobs j "
                "WHERE j.approval_id = approvals.id) "
                "AND coalesce(payload_json->>'action', '') <> 'delete_media'",  # hapus postingan tak bergantung knowledge
                (version,)).rowcount
            stale["content"] = conn.execute(
                "UPDATE content_items SET status = 'STALE' WHERE status IN ('AWAITING_APPROVAL', 'SCHEDULED') "
                "AND coalesce(knowledge_version, 0) < %s", (version,)).rowcount
    return {"changed": True, "version": version, "change_class": cls, "stale": stale}


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="python -m app.engine.knowledge")
    ap.add_argument("cmd", choices=["sync", "status"])
    ap.add_argument("--minor", action="store_true", help="hanya typo/format (tidak memicu STALE)")
    args = ap.parse_args(argv)
    with psycopg.connect(os.environ["WORKER_DATABASE_URL"], autocommit=True) as conn:
        if args.cmd == "status":
            for row in conn.execute("SELECT version, change_class, tokens, created_at::date FROM knowledge_versions "
                                    "ORDER BY version DESC LIMIT 10"):
                print(*row, sep=" | ")
            return 0
        try:
            print(sync(conn, minor=args.minor))
        except KnowledgeError as e:
            print(f"ditolak: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
