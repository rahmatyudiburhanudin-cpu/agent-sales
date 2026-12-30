"""Worker konten (worker_role). Satu putaran (`tick`) tiap 5 detik:

1. brief baru tanpa content_item (≤ 2 hari)      → start_run + resume_run
2. approval konten yang sudah diputuskan manusia → APPROVED: content SCHEDULED · REJECTED: REJECTED
                                                    REVISION: tulis ulang dengan catatan approver
3. run BLOCKED_BUDGET                             → dicoba lagi tiap 10 menit (budget mungkin sudah dinaikkan)

Antrean = tabel itu sendiri (polling) dengan pg_try_advisory_xact_lock per objek, sehingga dua worker tidak
memproses hal yang sama. (§8.3 menyebut arq; untuk volume MVP polling DB cukup dan tanpa infrastruktur antrean.)

    python -m app.engine.worker        # env WORKER_DATABASE_URL, COSTGW_URL, COSTGW_SERVICE_TOKEN,
                                       #     PAYLOAD_HMAC_KEY, WORKER_REDIS_URL (notifikasi, opsional)
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

import psycopg
import redis

from app.core.schedule import DailySchedule

from app.core.notify import Publisher, RedisPublisher

from .content_pipeline import Ctx, make_ctx, resume_run, start_revision, start_run
from .knowledge import current_version, sync as kb_sync
from .llm_client import CostGatewayClient

log = logging.getLogger("worker")
LOCK_BRIEF, LOCK_RUN = 720_000_000, 730_000_000
BLOCKED_RETRY = "10 minutes"
HEARTBEAT_KEY = "heartbeat:worker"
WIB = ZoneInfo("Asia/Jakarta")


def _lock(conn: psycopg.Connection, base: int, obj_id: int) -> bool:
    return conn.execute("SELECT pg_try_advisory_lock(%s)", (base + obj_id,)).fetchone()[0]


def _unlock(conn: psycopg.Connection, base: int, obj_id: int) -> None:
    conn.execute("SELECT pg_advisory_unlock(%s)", (base + obj_id,))


def new_briefs(ctx: Ctx) -> list[str]:
    out = []
    ids = [r[0] for r in ctx.conn.execute(
        "SELECT b.id FROM briefs b WHERE b.created_at > now() - interval '2 days' AND NOT EXISTS "
        "(SELECT 1 FROM content_items c WHERE c.brief_id = b.id) ORDER BY b.id LIMIT 5").fetchall()]
    for bid in ids:
        if not _lock(ctx.conn, LOCK_BRIEF, bid):
            continue
        try:
            if ctx.conn.execute("SELECT 1 FROM content_items WHERE brief_id = %s", (bid,)).fetchone():
                continue  # diproses worker lain di antara SELECT dan lock
            rid, _cid = start_run(ctx.conn, bid)
        finally:
            _unlock(ctx.conn, LOCK_BRIEF, bid)
        out.append(_with_run_lock(ctx, rid, lambda: resume_run(ctx, rid)))
    return out


def _with_run_lock(ctx: Ctx, rid: int, fn) -> Any:
    if not _lock(ctx.conn, LOCK_RUN, rid):
        return None
    try:
        return fn()
    finally:
        _unlock(ctx.conn, LOCK_RUN, rid)


def decided_approvals(ctx: Ctx) -> list[tuple[int, str]]:
    """Content AWAITING_APPROVAL yang approval terbarunya sudah diputuskan."""
    rows = ctx.conn.execute(
        "SELECT p.id, c.id, a.id, a.status, a.note FROM content_items c "
        "JOIN pipeline_runs p ON p.kind = 'content' AND p.ref_id = c.id "
        "JOIN LATERAL (SELECT id, status, note FROM approvals WHERE subject_type = 'content' AND subject_id = c.id "
        "              ORDER BY id DESC LIMIT 1) a ON true "
        "WHERE c.status = 'AWAITING_APPROVAL' AND a.status IN ('APPROVED', 'REJECTED', 'REVISION')").fetchall()
    out = []
    for rid, cid, aid, status, note in rows:
        def handle(rid=rid, cid=cid, status=status, note=note, aid_=aid) -> str:
            if status == "REVISION":
                return start_revision(ctx, rid, note or "perbaiki sesuai catatan approver")
            new = "SCHEDULED" if status == "APPROVED" else "REJECTED"
            with ctx.conn.transaction():
                ctx.conn.execute("UPDATE content_items SET status = %s WHERE id = %s", (new, cid))
                # Edit & Approve: caption mengikuti teks yang disetujui manusia (hashtag sudah di dalam teks)
                ctx.conn.execute("UPDATE content_items c SET caption = a.payload_json->>'text', hashtags = '{}' "
                                 "FROM approvals a WHERE a.id = %s AND a.edited_by_human AND c.id = %s", (aid_, cid))
                ctx.conn.execute("UPDATE pipeline_runs SET status = %s, finished_at = CASE WHEN %s = 'REJECTED' "
                                 "THEN now() END WHERE id = %s", (new, new, rid))
            return new
        out.append((aid, _with_run_lock(ctx, rid, handle)))
    return out


def script_decisions(ctx: Ctx) -> list[tuple[int, str]]:
    """Naskah video (SCRIPT_APPROVAL) yang sudah diputuskan: APPROVED → buat video; REVISION → tulis ulang;
    REJECTED → selesai."""
    rows = ctx.conn.execute(
        "SELECT p.id, c.id, a.id, a.status, a.note FROM content_items c "
        "JOIN pipeline_runs p ON p.kind = 'content' AND p.ref_id = c.id "
        "JOIN LATERAL (SELECT id, status, note FROM approvals WHERE subject_type = 'script' AND subject_id = c.id "
        "              ORDER BY id DESC LIMIT 1) a ON true "
        "WHERE c.status = 'SCRIPT_APPROVAL' AND a.status IN ('APPROVED', 'REJECTED', 'REVISION')").fetchall()
    out = []
    for rid, cid, aid, status, note in rows:
        def handle(rid=rid, cid=cid, status=status, note=note) -> str:
            if status == "REVISION":
                return start_revision(ctx, rid, note or "perbaiki naskah sesuai catatan approver")
            if status == "REJECTED":
                with ctx.conn.transaction():
                    ctx.conn.execute("UPDATE content_items SET status = 'REJECTED' WHERE id = %s", (cid,))
                    ctx.conn.execute("UPDATE pipeline_runs SET status = 'REJECTED', finished_at = now() WHERE id = %s",
                                     (rid,))
                return "REJECTED"
            ctx.conn.execute("UPDATE pipeline_runs SET status = 'VIDEO_GENERATING' WHERE id = %s", (rid,))
            ctx.conn.execute("UPDATE content_items SET status = 'VIDEO_GENERATING' WHERE id = %s", (cid,))
            return resume_run(ctx, rid)   # → submit_video (BudgetBlocked ditangani resume_run)
        out.append((aid, _with_run_lock(ctx, rid, handle)))
    return out


VIDEO_POLL_S = 20
_video_last_poll: dict[int, float] = {}


def video_runs(ctx: Ctx, now: float | None = None) -> list[tuple[int, str]]:
    """Run VIDEO_GENERATING: poll status video (maks tiap 20 dtk per run) → simpan → compose → approval akhir."""
    from .content_pipeline import advance_video
    now = now or time.time()
    out = []
    for (rid,) in ctx.conn.execute("SELECT id FROM pipeline_runs WHERE kind = 'content' AND status = 'VIDEO_GENERATING' "
                                   "ORDER BY id LIMIT 5").fetchall():
        if now - _video_last_poll.get(rid, 0) < VIDEO_POLL_S:
            continue
        _video_last_poll[rid] = now
        out.append((rid, _with_run_lock(ctx, rid, lambda rid=rid: advance_video(ctx, rid))))
    return out


def blocked_runs(ctx: Ctx) -> list[str]:
    ids = [r[0] for r in ctx.conn.execute(
        "SELECT id FROM pipeline_runs WHERE kind = 'content' AND status = 'BLOCKED_BUDGET' "
        f"AND blocked_at < now() - interval '{BLOCKED_RETRY}' ORDER BY id LIMIT 5").fetchall()]
    return [_with_run_lock(ctx, rid, lambda rid=rid: resume_run(ctx, rid)) for rid in ids]


def iggw_caller():
    """Pemanggil ig-gateway (POST /internal/publish) atau None bila IG_GATEWAY_URL belum diset."""
    url = os.environ.get("IG_GATEWAY_URL")
    if not url:
        return None

    def call(approval_id: int) -> dict:
        import httpx
        from app.core.secrets import get_secret
        r = httpx.post(url.rstrip("/") + "/internal/publish", json={"approval_id": approval_id}, timeout=120,
                       headers={"Authorization": f"Bearer {get_secret('iggw_service_token')}"})
        r.raise_for_status()
        return r.json()
    return call


# ---------------------------------------------------------------- lead (§4.2, §4.5)
LOCK_LEAD = 740_000_000


def lead_events(ctx: Ctx) -> dict[str, int]:
    """Stream meta_events → messages + debounce. Nonaktif bila worker tanpa Redis."""
    if ctx.redis is None:
        return {}
    from .meta_events import consume, ensure_group
    ensure_group(ctx.redis)
    return consume(ctx.conn, ctx.redis, consumer_name(), notify=lambda ev: _notify_safe(ctx, ev))


def lead_due(ctx: Ctx, now: float | None = None) -> list[tuple[int, str]]:
    """Percakapan yang sudah sepi ±75 dtk → run balasan (klasifikasi + draf)."""
    if ctx.redis is None:
        return []
    from . import debounce
    from .lead_pipeline import run_lead
    out = []
    for lead_id in debounce.pop_due(ctx.redis, now=now, limit=5):
        if not _lock(ctx.conn, LOCK_LEAD, lead_id):
            debounce.touch(ctx.redis, lead_id, window_s=10)
            continue
        try:
            out.append((lead_id, run_lead(ctx, lead_id, r=ctx.redis)))
        finally:
            _unlock(ctx.conn, LOCK_LEAD, lead_id)
    return out


def api_autopilot_caller():
    """POST api /internal/autopilot/approve (token autopilot_token) atau None bila API_URL/token belum diset."""
    url = os.environ.get("API_URL")
    from app.core.secrets import get_secret
    token = get_secret("autopilot_token", required=False)
    if not url or not token:
        return None

    def call(approval_id: int) -> int:
        import httpx
        r = httpx.post(url.rstrip("/") + "/internal/autopilot/approve", json={"approval_id": approval_id},
                       headers={"Authorization": f"Bearer {token}"}, timeout=30)
        return r.status_code
    return call


def autopilot_due(ctx: Ctx, call_api=None) -> list[tuple[int, int]]:
    """Kandidat autopilot yang jedanya lewat & tidak diambil alih → diajukan ke api (yang memeriksa ulang)."""
    from .lead_pipeline import autopilot_settings, comments_auto
    enabled, delay_s, _cap = autopilot_settings(ctx.conn)
    comments = comments_auto(ctx.conn)   # komentar → DM otomatis: sakelar terpisah dari autopilot DM
    if not enabled and not comments:
        return []
    call_api = call_api or api_autopilot_caller()
    if call_api is None:
        return []
    rows = ctx.conn.execute(
        "SELECT a.id FROM approvals a JOIN pipeline_runs p ON p.id = a.subject_id AND p.status = 'AWAITING_APPROVAL' "
        "WHERE a.subject_type = 'reply' AND a.status = 'PENDING' AND 'autopilot' = ANY(a.risk_flags) "
        "AND a.created_at <= now() - make_interval(secs => %s) AND a.expires_at > now() "
        "AND ((a.payload_json->>'action' = 'reply_comment' AND %s) OR "
        "     (coalesce(a.payload_json->>'action', '') <> 'reply_comment' AND %s)) "
        "AND NOT EXISTS (SELECT 1 FROM autopilot_holds h WHERE h.approval_id = a.id) ORDER BY a.id LIMIT 10",
        (delay_s, comments, enabled)).fetchall()
    out = []
    for (aid,) in rows:
        try:
            out.append((aid, call_api(aid)))
        except Exception as e:  # noqa: BLE001 — api tidak terjangkau: dicoba lagi tick berikutnya
            log.warning("autopilot %s: api error %s", aid, type(e).__name__)
    return out


def lead_decisions(ctx: Ctx, call_iggw=None) -> list[tuple[int, str]]:
    from .lead_pipeline import reply_decisions
    return reply_decisions(ctx, call_iggw or iggw_caller(), r=ctx.redis)


def lead_blocked(ctx: Ctx) -> int:
    """Run lead BLOCKED_BUDGET > 10 menit: dibuat ulang lewat debounce (budget mungkin sudah dinaikkan)."""
    if ctx.redis is None:
        return 0
    from . import debounce
    rows = ctx.conn.execute("UPDATE pipeline_runs SET status = 'SUPERSEDED', finished_at = now() "
                            "WHERE kind = 'lead' AND status = 'BLOCKED_BUDGET' "
                            f"AND blocked_at < now() - interval '{BLOCKED_RETRY}' RETURNING lead_id").fetchall()
    for (lead_id,) in rows:
        debounce.touch(ctx.redis, lead_id, window_s=0)
    return len(rows)


def consumer_name() -> str:
    import socket
    return f"worker-{socket.gethostname()}"


PUBLISH_RETRY_S = 60
_publish_last_try: dict[int, float] = {}


def scheduled_publish(ctx: Ctx, call_iggw=None, now: float | None = None) -> list[tuple[int, str]]:
    """Konten SCHEDULED yang jadwalnya tiba → ig-gateway publish (§4.4); hasil dibaca dari publish_jobs.
    Aktif hanya bila IG_GATEWAY_URL diset (setelah Meta App + token IG siap)."""
    call_iggw = call_iggw or iggw_caller()
    if call_iggw is None:
        return []
    now = now or time.time()
    rows = ctx.conn.execute(
        "SELECT c.id, a.id FROM content_items c JOIN LATERAL (SELECT id, status FROM approvals "
        "WHERE subject_type = 'content' AND subject_id = c.id ORDER BY id DESC LIMIT 1) a ON a.status = 'APPROVED' "
        "WHERE c.status IN ('SCHEDULED', 'PUBLISHING') AND (c.scheduled_at IS NULL OR c.scheduled_at <= now()) "
        "ORDER BY c.id LIMIT 5").fetchall()
    out = []
    for cid, aid in rows:
        if now - _publish_last_try.get(cid, 0) < PUBLISH_RETRY_S:
            continue
        _publish_last_try[cid] = now
        # atomik: kalau konten baru saja DIBATALKAN (api: SCHEDULED → CANCELLED), baris ini tidak cocok → lewati
        took = ctx.conn.execute("UPDATE content_items SET status = 'PUBLISHING' WHERE id = %s "
                                "AND status IN ('SCHEDULED', 'PUBLISHING') RETURNING id", (cid,)).fetchone()
        if took is None:
            continue
        try:
            call_iggw(aid)
        except Exception as e:  # noqa: BLE001 — ig-gateway down: dicoba lagi tick berikutnya
            log.warning("publish konten %s: ig-gateway error %s", cid, type(e).__name__)
            continue
        job = ctx.conn.execute("SELECT send_state, ig_object_id, last_error FROM publish_jobs WHERE approval_id = %s",
                               (aid,)).fetchone()
        if job is None:
            continue
        state, media_id, err = job
        if state == "PUBLISHED":
            ctx.conn.execute("UPDATE content_items SET status = 'PUBLISHED', ig_media_id = %s WHERE id = %s",
                             (media_id, cid))
            ctx.conn.execute("UPDATE pipeline_runs SET status = 'PUBLISHED', finished_at = now() "
                             "WHERE kind = 'content' AND ref_id = %s", (cid,))
            _notify_safe(ctx, {"kind": "content_published", "audience": "approver", "content_id": cid,
                               "ig_media_id": media_id})
        elif state == "FAILED":
            ctx.conn.execute("UPDATE content_items SET status = 'PUBLISH_FAILED' WHERE id = %s", (cid,))
            _notify_safe(ctx, {"kind": "publish_failed", "audience": "admin", "content_id": cid,
                               "reason": (err or "")[:200]})
        out.append((cid, state))
    return out


_delete_last_try: dict[int, float] = {}


def delete_requests(ctx: Ctx, call_iggw=None, now: float | None = None) -> list[tuple[int, str]]:
    """Permintaan hapus postingan (approval delete_media APPROVED, dibuat api atas nama user) → ig-gateway.
    Konten: DELETING selama berjalan → DELETED, atau kembali PUBLISHED bila gagal (postingan masih ada)."""
    call_iggw = call_iggw or iggw_caller()
    if call_iggw is None:
        return []
    now = now or time.time()
    # konten tertahan DELETING padahal tidak ada lagi permintaan aktif (kedaluwarsa) → kembali PUBLISHED
    ctx.conn.execute(
        "UPDATE content_items c SET status = 'PUBLISHED' WHERE c.status = 'DELETING' AND NOT EXISTS ("
        " SELECT 1 FROM approvals a LEFT JOIN publish_jobs j ON j.approval_id = a.id"
        " WHERE a.subject_type = 'content' AND a.subject_id = c.id AND a.status = 'APPROVED'"
        " AND a.payload_json->>'action' = 'delete_media' AND a.expires_at > now()"
        " AND (j.id IS NULL OR j.send_state IN ('PENDING_SEND', 'DELETED')))")
    rows = ctx.conn.execute(
        "SELECT a.id, (a.payload_json->>'content_id')::bigint FROM approvals a "
        "LEFT JOIN publish_jobs j ON j.approval_id = a.id "
        "WHERE a.subject_type = 'content' AND a.status = 'APPROVED' AND a.payload_json->>'action' = 'delete_media' "
        "AND a.expires_at > now() AND (j.id IS NULL OR j.send_state = 'PENDING_SEND') ORDER BY a.id LIMIT 5"
    ).fetchall()
    out = []
    for aid, cid in rows:
        if now - _delete_last_try.get(aid, 0) < PUBLISH_RETRY_S:
            continue
        _delete_last_try[aid] = now
        ctx.conn.execute("UPDATE content_items SET status = 'DELETING' WHERE id = %s AND status = 'PUBLISHED'", (cid,))
        try:
            call_iggw(aid)
        except Exception as e:  # noqa: BLE001 — ig-gateway down: dicoba lagi tick berikutnya
            log.warning("hapus konten %s: ig-gateway error %s", cid, type(e).__name__)
            continue
        job = ctx.conn.execute("SELECT send_state, last_error FROM publish_jobs WHERE approval_id = %s",
                               (aid,)).fetchone()
        if job is None:
            continue
        state, err = job
        if state == "DELETED":
            ctx.conn.execute("UPDATE content_items SET status = 'DELETED' WHERE id = %s", (cid,))
            _notify_safe(ctx, {"kind": "content_deleted", "audience": "approver", "content_id": cid})
        elif state == "FAILED":
            ctx.conn.execute("UPDATE content_items SET status = 'PUBLISHED' WHERE id = %s AND status = 'DELETING'",
                             (cid,))
            _notify_safe(ctx, {"kind": "delete_failed", "audience": "approver", "content_id": cid,
                               "reason": (err or "")[:200]})
        out.append((cid, state))
    return out


def _notify_safe(ctx: Ctx, event: dict) -> None:
    if ctx.publisher is not None:
        try:
            ctx.publisher.publish(event)
        except Exception:  # noqa: BLE001
            pass


def stale_content(ctx: Ctx) -> list[str]:
    """Knowledge berubah material (§6.6): konten STALE → QA ulang dengan knowledge baru → approval baru.
    Caption terakhir (termasuk hasil Edit & Approve manusia) dipakai sebagai draf, bukan ditulis dari nol."""
    out = []
    rows = ctx.conn.execute(
        "SELECT p.id, c.id, c.caption, c.hashtags FROM content_items c JOIN pipeline_runs p "
        "ON p.kind = 'content' AND p.ref_id = c.id WHERE c.status = 'STALE' ORDER BY c.id LIMIT 5").fetchall()
    for rid, cid, caption, hashtags in rows:
        def handle(rid=rid, cid=cid, caption=caption, hashtags=hashtags) -> str:
            kv = current_version(ctx.conn)
            with ctx.conn.transaction():
                ctx.conn.execute("UPDATE content_items SET knowledge_version = %s WHERE id = %s", (kv, cid))
                ctx.conn.execute("UPDATE pipeline_runs SET knowledge_version = %s, status = 'TEXT_QA', "
                                 "blocked_step = NULL WHERE id = %s", (kv, rid))
                ctx.conn.execute("INSERT INTO run_steps (run_id, agent_role, status, input_json, output_json, "
                                 "finished_at) VALUES (%s, 'penulis', 'done', %s, %s, now())",
                                 (rid, json.dumps({"source": "stale_requeue"}),
                                  json.dumps({"caption": caption or "", "hashtags": list(hashtags or [])},
                                             ensure_ascii=False)))
            return resume_run(ctx, rid)
        out.append(_with_run_lock(ctx, rid, handle))
    return out


REMIND_BEFORE = "2 hours"   # ARCHITECTURE §7: pengingat bila sisa jendela approval < 2 jam


def approval_reminders(ctx: Ctx) -> list[int]:
    """Approval PENDING yang berakhir < 2 jam lagi → satu kali pengingat ke approver (bot mengirim ulang dengan tombol).
    Dicatat dulu (INSERT … ON CONFLICT DO NOTHING) supaya tidak dobel walau worker restart / dua worker hidup."""
    sent = []
    rows = ctx.conn.execute(
        "SELECT a.id, a.subject_type, a.expires_at FROM approvals a WHERE a.status = 'PENDING' "
        f"AND a.expires_at > now() AND a.expires_at <= now() + interval '{REMIND_BEFORE}' "
        "AND a.subject_type IN ('content', 'script', 'reply') "
        "AND NOT EXISTS (SELECT 1 FROM approval_reminders r WHERE r.approval_id = a.id) ORDER BY a.expires_at LIMIT 20"
    ).fetchall()
    for aid, subject, expires_at in rows:
        if ctx.conn.execute("INSERT INTO approval_reminders (approval_id) VALUES (%s) ON CONFLICT DO NOTHING "
                            "RETURNING 1", (aid,)).fetchone() is None:
            continue
        _notify_safe(ctx, {"kind": "approval_reminder", "audience": "approver", "approval_id": aid,
                           "subject_type": subject, "expires_at": expires_at.isoformat()})
        sent.append(aid)
    return sent


def knowledge_sync_job(dsn: str, publisher: Publisher | None) -> bool:
    """Knowledge ikut ter-deploy di image → catat versi (default material, §6.6). True bila sukses."""
    try:
        with psycopg.connect(dsn, autocommit=True) as c0:
            r = kb_sync(c0)
        log.info("kb sync: %s", r)
        if r.get("changed") and r.get("stale", {}).get("content") and publisher is not None:
            publisher.publish({"kind": "knowledge_updated", "audience": "admin", "version": r["version"],
                               "stale_content": r["stale"]["content"]})
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("kb sync gagal (dicoba lagi 5 menit): %s", type(e).__name__)
        return False


def retention_job(dsn: str, publisher: Publisher | None) -> bool:
    """Retensi harian (§5.2) sebagai app_retention. Gagal → notifikasi admin; dicoba ulang oleh DailySchedule."""
    from .retention import run_scheduled
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            summary = run_scheduled(conn)
        log.info("retensi harian: %s", summary)
        return True
    except Exception as e:  # noqa: BLE001
        reason = f"{type(e).__name__}: {str(e)[:150]}"
        log.error("retensi GAGAL: %s", reason)
        if publisher is not None:
            try:
                publisher.publish({"kind": "retention_failed", "audience": "admin", "reason": reason})
            except Exception:  # noqa: BLE001
                pass
        return False


def meta_deletion_job(dsn: str, publisher: Publisher | None) -> list:
    """Permintaan hapus dari callback Meta → anonimkan (app_retention). Dijalankan tiap ~1 menit; gagal → dicoba lagi."""
    from .retention import process_meta_deletions
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            done = process_meta_deletions(conn)
    except Exception as e:  # noqa: BLE001
        log.warning("proses data deletion Meta gagal (dicoba lagi): %s", type(e).__name__)
        return []
    for d in done:
        log.info("data deletion Meta #%s selesai: %s lead dianonimkan", d["request_id"], d["leads"])
        if publisher is not None:
            try:
                publisher.publish({"kind": "meta_data_deletion", "audience": "admin", **d})
            except Exception:  # noqa: BLE001
                pass
    return done


def tick(ctx: Ctx) -> dict[str, Any]:
    return {"briefs": new_briefs(ctx), "decisions": decided_approvals(ctx), "scripts": script_decisions(ctx),
            "videos": video_runs(ctx), "blocked": blocked_runs(ctx),
            "stale": stale_content(ctx), "published": scheduled_publish(ctx), "deleted": delete_requests(ctx),
            "lead_events": lead_events(ctx), "lead_runs": lead_due(ctx), "autopilot": autopilot_due(ctx),
            "lead_replies": lead_decisions(ctx),
            "lead_blocked": lead_blocked(ctx), "reminders": approval_reminders(ctx)}


def main() -> None:  # pragma: no cover - loop proses
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    redis_url = os.environ.get("WORKER_REDIS_URL")
    publisher: Publisher | None = RedisPublisher(redis_url) if redis_url else None
    llm = CostGatewayClient()
    hb = redis.Redis.from_url(redis_url, socket_timeout=5) if redis_url else None
    retention_dsn = os.environ.get("RETENTION_DATABASE_URL")
    retention = DailySchedule(int(os.environ.get("RETENTION_HOUR", "3"))) if retention_dsn else None
    if retention is None:
        log.warning("RETENTION_DATABASE_URL tidak diset: retensi harian NONAKTIF")
    deletion_next = 0.0
    kb_next = 0.0  # kb sync: saat start, lalu dicoba ulang tiap 5 menit sampai berhasil (migrasi bisa belum jalan)
    log.info("worker konten aktif")
    while True:
        try:
            with psycopg.connect(os.environ["WORKER_DATABASE_URL"], autocommit=True) as conn:
                ctx = make_ctx(conn, llm, publisher)
                ctx.redis = redis.Redis.from_url(redis_url, socket_timeout=30) if redis_url else None
                while True:
                    done = tick(ctx)
                    if kb_next is not None and time.time() >= kb_next:
                        ok = knowledge_sync_job(os.environ["WORKER_DATABASE_URL"], publisher)
                        kb_next = None if ok else time.time() + 300
                    now = datetime.now(WIB)
                    if retention_dsn and time.time() >= deletion_next:
                        meta_deletion_job(retention_dsn, publisher)
                        deletion_next = time.time() + 60
                    if retention is not None and retention.due(now):
                        retention.record(now, retention_job(retention_dsn, publisher))
                    if hb is not None:
                        try:
                            hb.set(HEARTBEAT_KEY, str(int(time.time())), ex=300)  # dibaca /status (monitor)
                        except Exception:  # noqa: BLE001 — heartbeat tidak boleh menghentikan worker
                            pass
                    if any(done.values()):
                        log.info("tick: %s", done)
                    time.sleep(5)
        except Exception as e:
            log.warning("worker error: %s: %s", type(e).__name__, str(e)[:200])
            time.sleep(10)


if __name__ == "__main__":
    main()
