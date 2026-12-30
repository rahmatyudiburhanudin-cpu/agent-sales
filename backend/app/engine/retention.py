"""Retensi & hak hapus (ARCHITECTURE.md §5.2). Selalu dijalankan sebagai retention_role.

    python -m app.engine.retention forget <lead_id>    # permintaan hapus (DM/email/callback Meta), semua lead termasuk WON
    python -m app.engine.retention run                  # retensi terjadwal (cron harian di worker)

DSN: env RETENTION_DATABASE_URL (user app_retention). Trigger DB menjamin role ini HANYA bisa mengosongkan
kolom teks/identitas + mengisi anonymized_at. Isi tidak pernah masuk log/audit (hanya jumlah baris).

Keterkaitan approval ↔ lead: subject_type='reply' → subject_id = pipeline_runs.id (run lead);
subject_type='template' → subject_id = lead_id.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

import psycopg

LEAD_RETENTION = "12 months"   # usulan §5.2 — final = keputusan manajemen
RUN_STEP_RETENTION = "90 days"


def _anonymize_leads(conn: psycopg.Connection, lead_ids: list[int]) -> dict[str, int]:
    if not lead_ids:
        return {}
    runs = "SELECT id FROM pipeline_runs WHERE lead_id = ANY(%(ids)s)"
    p = {"ids": lead_ids}
    counts = {
        "messages": conn.execute(
            "UPDATE messages SET text = NULL, anonymized_at = now() "
            "WHERE lead_id = ANY(%(ids)s) AND anonymized_at IS NULL", p).rowcount,
        "run_steps": conn.execute(
            f"UPDATE run_steps SET input_json = NULL, output_json = NULL, anonymized_at = now() "
            f"WHERE run_id IN ({runs}) AND anonymized_at IS NULL", p).rowcount,
        "approvals": conn.execute(
            "UPDATE approvals SET payload_json = payload_json || '{\"text\":null,\"target\":null}'::jsonb, "
            "note = NULL, anonymized_at = now() WHERE anonymized_at IS NULL AND ("
            f"(subject_type = 'reply' AND subject_id IN ({runs})) OR "
            "(subject_type = 'template' AND subject_id = ANY(%(ids)s)))", p).rowcount,
        "lead_identities": conn.execute(
            "UPDATE lead_identities SET external_id = NULL, anonymized_at = now() "
            "WHERE lead_id = ANY(%(ids)s) AND anonymized_at IS NULL", p).rowcount,
        "leads": conn.execute(
            "UPDATE leads SET username = NULL, anonymized_at = now() "
            "WHERE id = ANY(%(ids)s) AND anonymized_at IS NULL", p).rowcount,
    }
    return counts


def forget_lead(conn: psycopg.Connection, lead_id: int, *, actor: str = "cli") -> dict[str, int]:
    """Anonimkan SEMUA data pribadi satu lead dalam satu transaksi (berlaku juga untuk WON)."""
    with conn.transaction():
        if conn.execute("SELECT 1 FROM leads WHERE id = %s", (lead_id,)).fetchone() is None:
            raise LookupError(f"lead {lead_id} tidak ada")
        counts = _anonymize_leads(conn, [lead_id])
        conn.execute("INSERT INTO retention_runs (kind, lead_id, rows_anonymized_json, finished_at) "
                     "VALUES ('deletion_request', %s, %s, now())", (lead_id, json.dumps(counts)))
        conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                     "VALUES (%s, 'lead_forget', 'lead', %s, %s)", (actor, lead_id, json.dumps(counts)))
    return counts


def process_meta_deletions(conn: psycopg.Connection, *, limit: int = 20) -> list[dict[str, Any]]:
    """Permintaan hapus dari callback Meta (tabel data_deletion_requests, status RECEIVED) → anonimkan semua lead
    yang identitas Instagram-nya cocok (dibandingkan lewat sha256; ID mentah tidak disimpan) → COMPLETED.
    Tidak ada lead yang cocok (mis. akun ARA sendiri yang mencabut akses app) tetap COMPLETED dengan 0 lead."""
    done = []
    reqs = conn.execute("SELECT id, user_id_sha256 FROM data_deletion_requests WHERE status = 'RECEIVED' "
                        "ORDER BY id LIMIT %s", (limit,)).fetchall()
    for rid, uid_hash in reqs:
        with conn.transaction():
            if conn.execute("SELECT 1 FROM data_deletion_requests WHERE id = %s AND status = 'RECEIVED' FOR UPDATE",
                            (rid,)).fetchone() is None:
                continue  # diproses proses lain
            lead_ids = [r[0] for r in conn.execute(
                "SELECT DISTINCT lead_id FROM lead_identities WHERE external_id IS NOT NULL "
                "AND encode(sha256(convert_to(external_id, 'UTF8')), 'hex') = %s ORDER BY 1", (uid_hash,)).fetchall()]
            for lid in lead_ids:
                counts = _anonymize_leads(conn, [lid])
                conn.execute("INSERT INTO retention_runs (kind, lead_id, rows_anonymized_json, finished_at) "
                             "VALUES ('deletion_request', %s, %s, now())", (lid, json.dumps(counts)))
                conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                             "VALUES ('meta:data_deletion', 'lead_forget', 'lead', %s, %s)", (lid, json.dumps(counts)))
            conn.execute("UPDATE data_deletion_requests SET status = 'COMPLETED', leads_anonymized = %s, "
                         "completed_at = now() WHERE id = %s", (len(lead_ids), rid))
        done.append({"request_id": rid, "leads": len(lead_ids)})
    return done


def run_scheduled(conn: psycopg.Connection) -> dict[str, Any]:
    """Retensi harian:
    - run_steps (konteks agent) > 90 hari → dikosongkan
    - lead yang BUKAN WON dan sepi > 12 bulan (pesan terakhir / dibuat) → dianonimkan penuh
    Lead WON tidak disentuh otomatis (selama hubungan berjalan + 12 bulan; diputuskan manual/CRM).
    """
    with conn.transaction():
        steps = conn.execute(
            "UPDATE run_steps SET input_json = NULL, output_json = NULL, anonymized_at = now() "
            f"WHERE anonymized_at IS NULL AND started_at < now() - interval '{RUN_STEP_RETENTION}' "
            "AND (input_json IS NOT NULL OR output_json IS NOT NULL)").rowcount
        stale = [r[0] for r in conn.execute(
            "SELECT l.id FROM leads l WHERE l.anonymized_at IS NULL AND l.stage <> 'WON' "
            "AND coalesce((SELECT max(m.created_at) FROM messages m WHERE m.lead_id = l.id), l.created_at) "
            f"< now() - interval '{LEAD_RETENTION}'").fetchall()]
        counts = _anonymize_leads(conn, stale)
        counts["run_steps"] = counts.get("run_steps", 0) + steps
        summary = {"leads_expired": len(stale), **counts}
        conn.execute("INSERT INTO retention_runs (kind, rows_anonymized_json, finished_at) "
                     "VALUES ('scheduled', %s, now())", (json.dumps(summary),))
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.engine.retention")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("forget")
    f.add_argument("lead_id", type=int)
    sub.add_parser("run")
    args = ap.parse_args(argv)
    with psycopg.connect(os.environ["RETENTION_DATABASE_URL"], autocommit=True) as conn:
        if args.cmd == "forget":
            try:
                print("dianonimkan:", forget_lead(conn, args.lead_id))
            except LookupError as e:
                print(e)
                return 1
        else:
            print("retensi:", run_scheduled(conn))
    return 0


if __name__ == "__main__":
    sys.exit(main())
