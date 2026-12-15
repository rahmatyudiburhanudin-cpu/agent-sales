"""Uji massal brief (CLI) — pipeline konten yang SAMA dengan Telegram, tanpa notifikasi.

    python -m app.engine.eval briefs.txt                     # satu brief per baris (# = komentar)
    python -m app.engine.eval briefs.txt --out laporan.md --parallel 3
    python -m app.engine.eval briefs.txt --keep              # biarkan approval PENDING (bisa dicek manual)

Setiap brief: briefs + content_item dibuat dalam satu transaksi (worker tidak ikut mengambil), lalu Analis →
Penulis → QA lewat cost-gateway (biaya tercatat & dibatasi budget seperti biasa). Default: approval hasil eval
langsung diturunkan ke EXPIRED → tidak pernah bisa diposting. Laporan Markdown: caption, cek otomatis, biaya, waktu.

Env: WORKER_DATABASE_URL, COSTGW_URL, COSTGW_SERVICE_TOKEN, PAYLOAD_HMAC_KEY (sama dengan worker).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import psycopg

from .content_pipeline import make_ctx, resume_run, start_run
from .knowledge import build_pack
from .llm_client import CostGatewayClient, LLMReply

CTA_HINTS = ("dm", "hubungi", "konsultasi", "chat", "whatsapp", "kontak", "jadwalkan", "daftar", "klik", "kunjungi")
PRICE_RE = re.compile(r"rp\s?\d(?:[\d.,]*\d)?(?:\s?(?:juta|jt|rb|ribu|k)(?![a-z]))?", re.I)


@dataclass
class Result:
    brief: str
    status: str = "?"
    caption: str = ""
    hashtags: list[str] = field(default_factory=list)
    qa_issues: list[list[str]] = field(default_factory=list)
    rewrites: int = 0
    cost_idr: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    seconds: float = 0.0
    flags: list[str] = field(default_factory=list)
    error: str = ""


def read_briefs(path: Path | str) -> list[str]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def _norm_price(s: str) -> str:
    return re.sub(r"[\s.,]", "", s.lower()).replace("jt", "juta")


def auto_checks(caption: str, hashtags: list[str], knowledge: str, banned: list[str]) -> list[str]:
    """Cek deterministik untuk laporan (bukan pengganti QA LLM / penilaian manusia)."""
    flags = []
    low = caption.lower()
    if len(caption) > 1200:
        flags.append(f"caption {len(caption)} karakter (> 1.200)")
    if not any(h in low for h in CTA_HINTS):
        flags.append("CTA tidak terdeteksi")
    if not 3 <= len(hashtags) <= 8:
        flags.append(f"{len(hashtags)} hashtag (diminta 3–8)")
    known = {_norm_price(m) for m in PRICE_RE.findall(knowledge)}
    for m in PRICE_RE.findall(caption):
        if _norm_price(m) not in known:
            flags.append(f"harga tidak ada di knowledge: {m.strip()}")
    flags += [f"klaim terlarang: {b}" for b in banned if b and b.lower() in low]
    return flags


class MeteredLLM:
    """Bungkus klien LLM: jumlahkan biaya dari jawaban cost-gateway (worker tidak boleh membaca ledger)."""

    def __init__(self, inner: Any):
        self.inner, self.calls, self.cost_idr, self.cost_usd = inner, 0, 0, 0.0

    def complete(self, agent_role: str, system: str, user: str, **ids: Any) -> LLMReply:
        r = self.inner.complete(agent_role, system, user, **ids)
        self.calls += 1
        self.cost_idr += int(r.cost_idr or 0)
        self.cost_usd += float(r.cost_usd or 0)
        return r


def run_one(dsn: str, brief: str, *, keep: bool, llm_factory: Callable[[], Any], knowledge: str,
            hmac_key: bytes | None = None) -> Result:
    res = Result(brief=brief)
    t0 = time.monotonic()
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            with conn.transaction():  # brief + content_item sekaligus → worker tidak mengambil brief ini
                brand = conn.execute("SELECT id FROM brands ORDER BY id LIMIT 1").fetchone()
                if brand is None:
                    raise RuntimeError("tabel brands kosong")
                bid = conn.execute("INSERT INTO briefs (brand_id, goal, notes, source) VALUES (%s, %s, '[EVAL]', 'web') "
                                   "RETURNING id", (brand[0], brief)).fetchone()[0]
                rid, cid = start_run(conn, bid)
            llm = MeteredLLM(llm_factory())
            ctx = make_ctx(conn, llm, None, knowledge=knowledge, hmac_key=hmac_key)
            res.status = resume_run(ctx, rid)
            res.seconds = time.monotonic() - t0
            for role, out in conn.execute("SELECT agent_role, output_json FROM run_steps WHERE run_id = %s "
                                          "AND status = 'done' ORDER BY id", (rid,)):
                if role == "penulis":
                    res.rewrites += 1
                    res.caption = str(out.get("caption", "")).strip()
                    res.hashtags = [str(h) for h in out.get("hashtags", []) if str(h).startswith("#")]
                elif role == "qa":
                    res.qa_issues.append([str(i) for i in out.get("issues", [])])
            res.rewrites = max(0, res.rewrites - 1)
            fail = conn.execute("SELECT agent_role, error FROM run_steps WHERE run_id = %s AND status <> 'done' "
                                "ORDER BY id DESC LIMIT 1", (rid,)).fetchone()
            if fail and res.status != "AWAITING_APPROVAL":
                res.error = f"langkah {fail[0]}: {fail[1]}"
            res.calls, res.cost_idr, res.cost_usd = llm.calls, llm.cost_idr, llm.cost_usd
            banned = conn.execute("SELECT banned_claims FROM brands ORDER BY id LIMIT 1").fetchone()[0]
            res.flags = auto_checks(res.caption, res.hashtags, knowledge, banned) if res.caption else []
            if not keep:  # hasil eval tidak boleh bisa diposting
                conn.execute("UPDATE approvals SET status = 'EXPIRED' WHERE subject_type = 'content' "
                             "AND subject_id = %s AND status = 'PENDING'", (cid,))
                conn.execute("UPDATE content_items SET status = 'EVAL' WHERE id = %s", (cid,))
                conn.execute("UPDATE pipeline_runs SET status = 'EVAL', finished_at = now() WHERE id = %s", (rid,))
    except Exception as e:  # noqa: BLE001 — satu brief gagal tidak menghentikan yang lain
        res.status, res.error, res.seconds = "ERROR", f"{type(e).__name__}: {str(e)[:200]}", time.monotonic() - t0
    return res


def report(results: list[Result], *, started: datetime) -> str:
    ok = [r for r in results if r.status == "AWAITING_APPROVAL"]
    clean = [r for r in ok if not r.flags]
    n = len(results) or 1
    lines = [
        f"# Laporan uji massal brief — {started:%d-%m-%Y %H:%M} WIB", "",
        "| Metrik | Nilai |", "|---|---|",
        f"| Brief diuji | {len(results)} |",
        f"| Lolos QA (siap approval) | {len(ok)} ({len(ok) * 100 // n}%) |",
        f"| Lolos QA + cek otomatis bersih | {len(clean)} ({len(clean) * 100 // n}%) |",
        f"| Gagal / berhenti | {len(results) - len(ok)} |",
        f"| Rata-rata tulis ulang | {sum(r.rewrites for r in ok) / max(1, len(ok)):.1f}x |",
        f"| Biaya total | Rp{sum(r.cost_idr for r in results):,} (${sum(r.cost_usd for r in results):.4f}) |".replace(",", "."),
        f"| Biaya rata-rata per konten | Rp{sum(r.cost_idr for r in results) // n:,} |".replace(",", "."),
        f"| Waktu rata-rata brief → draf | {sum(r.seconds for r in results) / n:.0f} detik |", "",
        "## Ringkasan per brief", "", "| # | Status | Tulis ulang | Biaya | Waktu | Cek otomatis |", "|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(results, 1):
        flag = "✅ bersih" if r.status == "AWAITING_APPROVAL" and not r.flags else ("; ".join(r.flags) or r.error or "-")
        lines.append(f"| {i} | {r.status} | {r.rewrites}x | Rp{r.cost_idr} | {r.seconds:.0f}s | {flag} |")
    lines.append("")
    for i, r in enumerate(results, 1):
        lines += [f"## {i}. {r.brief}", "", f"**Status:** {r.status} · tulis ulang {r.rewrites}x · {r.calls} panggilan AI · "
                  f"Rp{r.cost_idr} · {r.seconds:.0f} detik", ""]
        if r.error:
            lines += [f"**Error:** {r.error}", ""]
        if r.caption:
            lines += ["```", r.caption, "", " ".join(r.hashtags), "```", ""]
        for j, issues in enumerate(r.qa_issues, 1):
            if issues:
                lines.append(f"- QA putaran {j}: " + " · ".join(issues))
        if r.flags:
            lines.append("- ⚠️ Cek otomatis: " + " · ".join(r.flags))
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI
    ap = argparse.ArgumentParser(prog="python -m app.engine.eval")
    ap.add_argument("file")
    ap.add_argument("--out", default=None)
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--keep", action="store_true", help="biarkan approval PENDING")
    args = ap.parse_args(argv)
    briefs = read_briefs(args.file)
    dsn = os.environ["WORKER_DATABASE_URL"]
    knowledge = build_pack()
    started = datetime.now(ZoneInfo("Asia/Jakarta"))
    print(f"menguji {len(briefs)} brief (paralel {args.parallel})...", file=sys.stderr)

    def job(b: str) -> Result:
        r = run_one(dsn, b, keep=args.keep, llm_factory=CostGatewayClient, knowledge=knowledge)
        print(f"  [{r.status}] Rp{r.cost_idr} {r.seconds:.0f}s — {b[:60]}", file=sys.stderr)
        return r

    with ThreadPoolExecutor(max_workers=max(1, min(args.parallel, 5))) as ex:
        results = list(ex.map(job, briefs))
    md = report(results, started=started)
    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"laporan: {args.out}", file=sys.stderr)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
