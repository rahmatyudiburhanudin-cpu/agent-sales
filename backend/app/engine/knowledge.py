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
