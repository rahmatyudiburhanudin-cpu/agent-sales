"""Ukur performa query utama dengan data dummy besar (EXPLAIN ANALYZE). Tanpa Docker.

    .venv/Scripts/python ops/perf/explain_queries.py              # cluster PostgreSQL sementara (initdb di PATH)
    .venv/Scripts/python ops/perf/explain_queries.py --out docs/perf.md
    python /srv/ops/perf/explain_queries.py --server-dsn "$DATABASE_URL"   # Railway: DB terpisah sementara

Langkah: initdb sementara → migrasi → seed volume besar → ANALYZE → EXPLAIN (ANALYZE, BUFFERS) untuk query
yang dipakai aplikasi (/cost, worker, approval, retensi, notifikasi) → tabel waktu + jenis scan.
"""
from __future__ import annotations

import argparse
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.db.migrate import migrate  # noqa: E402

N_LEADS, N_MSG_PER_LEAD, N_USAGE, N_CONTENT = 10_000, 10, 30_000, 20_000

SEED = f"""
INSERT INTO users (name, email, password_hash, role, telegram_user_id, telegram_chat_id)
  SELECT 'u'||g, 'u'||g||'@x.id', 'x', (ARRAY['admin','approver','viewer'])[1 + g % 3], 1000 + g, 1000 + g
  FROM generate_series(1, 50) g;
INSERT INTO brands (name) VALUES ('ARA');
INSERT INTO ig_accounts (brand_id, ig_user_id, username) VALUES (1, '1784', 'ara');
INSERT INTO knowledge_versions (version, change_class) VALUES (1, 'material');
INSERT INTO leads (ig_account_id, username, stage, created_at)
  SELECT 1, 'lead'||g, (ARRAY['NEW','ENGAGED','QUALIFIED','NURTURING','WON','LOST'])[1 + g % 6],
         now() - (g % 500) * interval '1 day'
  FROM generate_series(1, {N_LEADS}) g;
INSERT INTO messages (lead_id, thread, direction, text, ig_message_id, created_at)
  SELECT 1 + (g % {N_LEADS}), 'dm', CASE WHEN g % 2 = 0 THEN 'in' ELSE 'out' END, 'pesan '||g, 'm'||g,
         now() - (g % 500) * interval '1 day'
  FROM generate_series(1, {N_LEADS * N_MSG_PER_LEAD}) g;
INSERT INTO briefs (brand_id, goal, source, created_at)
  SELECT 1, 'brief '||g, 'telegram', now() - (g % 300) * interval '1 day' FROM generate_series(1, {N_CONTENT}) g;
INSERT INTO content_items (brief_id, format, knowledge_version, status, created_at)
  SELECT g, 'feed', 1, (ARRAY['SCHEDULED','REJECTED','PUBLISHED','AWAITING_APPROVAL','FAILED'])[1 + g % 5],
         now() - (g % 300) * interval '1 day'
  FROM generate_series(1, {N_CONTENT}) g;
INSERT INTO pipeline_runs (kind, ref_id, status, knowledge_version, started_at)
  SELECT 'content', g, (SELECT status FROM content_items WHERE id = g), 1, now() - (g % 300) * interval '1 day'
  FROM generate_series(1, {N_CONTENT}) g;
INSERT INTO run_steps (run_id, agent_role, status, input_json, output_json, started_at)
  SELECT 1 + (g % {N_CONTENT}), (ARRAY['analis','penulis','qa'])[1 + g % 3], 'done', '{{}}', '{{}}',
         now() - (g % 300) * interval '1 day'
  FROM generate_series(1, {N_CONTENT * 3}) g;
INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, status, expires_at, created_at)
  SELECT 'content', g, '{{"action":"publish_post","text":"x"}}', repeat('a', 64),
         CASE WHEN g % 5 = 3 THEN 'PENDING' ELSE 'EXPIRED' END, now() + interval '7 days',
         now() - (g % 300) * interval '1 day'
  FROM generate_series(1, {N_CONTENT}) g;
INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr, agent, created_at)
  SELECT (ARRAY['deepseek','claude'])[1 + g % 2], 'm', 0.001, 18000, 0.03, 20,
         (ARRAY['analis','penulis','qa','lead_classifier'])[1 + g % 4], now() - (g % 400) * interval '1 hour' * 6
  FROM generate_series(1, {N_USAGE}) g;
INSERT INTO budgets (scope, lock_rank, period, limit_idr)
  SELECT s, r, to_char(now() AT TIME ZONE 'Asia/Jakarta', 'YYYY-MM'), 500000
  FROM (VALUES ('total',1),('claude',2),('deepseek',2),('lead_cap',3)) v(s, r);
"""

TODAY = "date_trunc('day', now() AT TIME ZONE 'Asia/Jakarta') AT TIME ZONE 'Asia/Jakarta'"
MONTH = "date_trunc('month', now() AT TIME ZONE 'Asia/Jakarta') AT TIME ZONE 'Asia/Jakarta'"
QUERIES = {
    "/cost: biaya bulan ini per layanan (GROUP BY)":
        f"SELECT service, count(*), sum(cost_idr) FROM usage_events WHERE created_at >= {MONTH} GROUP BY 1",
    "/cost: biaya hari ini per layanan":
        f"SELECT service, count(*), sum(cost_idr) FROM usage_events WHERE created_at >= {TODAY} GROUP BY 1",
    "/cost: budget periode berjalan":
        "SELECT scope, limit_idr, spent_idr FROM budgets WHERE period = to_char(now() AT TIME ZONE 'Asia/Jakarta','YYYY-MM') "
        "ORDER BY lock_rank",
    "worker: approval konten yang sudah diputuskan (JOIN LATERAL)":
        "SELECT p.id, c.id, a.id, a.status FROM content_items c JOIN pipeline_runs p ON p.kind='content' AND p.ref_id=c.id "
        "JOIN LATERAL (SELECT id, status FROM approvals WHERE subject_type='content' AND subject_id=c.id "
        "ORDER BY id DESC LIMIT 1) a ON true WHERE c.status='AWAITING_APPROVAL' AND a.status IN ('APPROVED','REJECTED','REVISION')",
    "worker: brief baru tanpa konten":
        "SELECT b.id FROM briefs b WHERE b.created_at > now() - interval '2 days' AND NOT EXISTS "
        "(SELECT 1 FROM content_items c WHERE c.brief_id = b.id) ORDER BY b.id LIMIT 5",
    "worker: run BLOCKED_BUDGET":
        "SELECT id FROM pipeline_runs WHERE kind='content' AND status='BLOCKED_BUDGET' AND blocked_at < now() - interval '10 minutes' LIMIT 5",
    "pipeline: langkah terakhir per agent dalam run":
        "SELECT output_json FROM run_steps WHERE run_id = 777 AND agent_role='penulis' AND status='done' ORDER BY id DESC LIMIT 1",
    "bot: lihat approval by id": "SELECT a.*, u.name FROM approvals a LEFT JOIN users u ON u.id=a.decided_by WHERE a.id = 4321",
    "bot: user Telegram terdaftar": "SELECT id, name, role FROM users WHERE telegram_user_id = 1025 AND active",
    "notifikasi: penerima admin":
        "SELECT telegram_chat_id FROM users WHERE active AND role = ANY('{admin}') AND telegram_chat_id IS NOT NULL",
    "retensi: lead non-WON sepi > 12 bulan":
        "SELECT l.id FROM leads l WHERE l.anonymized_at IS NULL AND l.stage <> 'WON' AND coalesce((SELECT max(m.created_at) "
        "FROM messages m WHERE m.lead_id = l.id), l.created_at) < now() - interval '12 months'",
    "lead forget: pesan satu lead": "SELECT id FROM messages WHERE lead_id = 4242 AND anonymized_at IS NULL",
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def explain(conn: psycopg.Connection) -> list[tuple[str, float, str]]:
    out = []
    for name, sql in QUERIES.items():
        conn.execute(sql).fetchall()  # pemanasan cache
        plan = conn.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}").fetchone()[0][0]
        nodes, stack = [], [plan["Plan"]]
        while stack:
            n = stack.pop()
            nodes.append(n["Node Type"] + (f" {n['Relation Name']}" if "Relation Name" in n else ""))
            stack.extend(n.get("Plans", []))
        seq = [x for x in nodes if x.startswith("Seq Scan")]
        out.append((name, plan["Execution Time"], ", ".join(seq) if seq else "index / tanpa seq scan besar"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--server-dsn", help="DSN admin server yang sudah ada; diukur di database terpisah sementara")
    ap.add_argument("--extra-sql", help="file SQL (mis. indeks baru) yang diterapkan lalu diukur ulang")
    args = ap.parse_args()
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    root, server_admin, temp_db = None, None, f"perf_test_{int(time.time())}"
    if args.server_dsn:  # server yang sudah ada (mis. Railway): database TERPISAH sementara, lalu dihapus
        server_admin = args.server_dsn
        with psycopg.connect(server_admin, autocommit=True) as c:
            c.execute(f"CREATE DATABASE {temp_db}")
        dsn = make_conninfo(**{**conninfo_to_dict(server_admin), "dbname": temp_db})
    else:
        if not shutil.which("initdb"):
            sys.exit("initdb tidak ada di PATH")
        root = Path(tempfile.mkdtemp(prefix="ara_perf_"))
        port = _free_port()
        subprocess.run(["initdb", "-D", str(root / "d"), "-U", "postgres", "--auth=trust", "-E", "UTF8", "--locale=C"],
                       check=True, capture_output=True)
        subprocess.run(["pg_ctl", "-D", str(root / "d"), "-l", str(root / "log"), "-w", "-o", f"-p {port}", "start"],
                       check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = f"host=127.0.0.1 port={port} user=postgres"
        with psycopg.connect(base + " dbname=postgres", autocommit=True) as c:
            c.execute("CREATE DATABASE perf")
        dsn = base + " dbname=perf"
    try:
        migrate(dsn)
        if args.extra_sql:  # ukur "sebelum": buang dulu indeks yang dibuat file SQL tambahan
            import re
            names = re.findall(r"CREATE INDEX IF NOT EXISTS (\w+)", Path(args.extra_sql).read_text(encoding="utf-8"))
            with psycopg.connect(dsn, autocommit=True) as c:
                for n in names:
                    c.execute(f"DROP INDEX IF EXISTS {n}")
        t0 = time.monotonic()
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute("SET session_replication_role = replica")  # seed cepat: lewati trigger penjaga
            c.execute(SEED)
            c.execute("SET session_replication_role = origin")
            c.execute("ANALYZE")
            counts = {t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                      for t in ("leads", "messages", "usage_events", "content_items", "approvals", "run_steps")}
            seed_s = time.monotonic() - t0
            before = explain(c)
            after = None
            if args.extra_sql:
                c.execute(Path(args.extra_sql).read_text(encoding="utf-8"))
                c.execute("ANALYZE")
                after = explain(c)
        lines = ["# Pengukuran query (EXPLAIN ANALYZE, data dummy)", "",
                 "Data: " + ", ".join(f"{k} {v:,}".replace(",", ".") for k, v in counts.items()) + f" (seed {seed_s:.0f} dtk)",
                 ""]
        if after is None:
            lines += ["| Query | Waktu | Seq scan |", "|---|---|---|"]
            lines += [f"| {n} | {t:.2f} ms | {s} |" for n, t, s in before]
        else:
            lines += ["| Query | Sebelum | Sesudah | Seq scan (sesudah) |", "|---|---|---|---|"]
            lines += [f"| {b[0]} | {b[1]:.2f} ms | {a[1]:.2f} ms | {a[2]} |" for b, a in zip(before, after)]
        md = "\n".join(lines) + "\n"
        if args.out:
            Path(args.out).write_text(md, encoding="utf-8")
        sys.stdout.buffer.write(md.encode("utf-8"))
    finally:
        if server_admin:
            with psycopg.connect(server_admin, autocommit=True) as c:
                c.execute(f"DROP DATABASE IF EXISTS {temp_db} WITH (FORCE)")
            print(f"database sementara {temp_db} dihapus", file=sys.stderr)
        else:
            subprocess.run(["pg_ctl", "-D", str(root / "d"), "-m", "fast", "-w", "stop"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
