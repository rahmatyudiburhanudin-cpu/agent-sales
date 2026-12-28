"""Pipeline lead (ARCHITECTURE.md §4.2, §6.5) — dijalankan worker (worker_role). Per PERCAKAPAN, bukan per pesan.

debounce jatuh tempo → run: CLASSIFYING ─spam→ IGNORED
                                         └→ DRAFTING ─pesan lebih baru dari snapshot→ SUPERSEDED (run baru)
                                                     └→ AWAITING_APPROVAL (approval PENDING, subject_type='reply')
approval:  APPROVED → SENDING → (ig-gateway) SENT / SEND_UNKNOWN / FAILED
           REVISION → DRAFTING ulang dengan catatan · REJECTED → REJECTED · lewat expires_at → EXPIRED (+notif)
           pesan baru saat AWAITING_APPROVAL → draf lama SUPERSEDED, run baru (approver tidak pernah melihat draf basi)

Pengaman biaya (§6.5): rate limit pesan per pengirim (meta_events), maks DRAFTS_PER_HOUR run per lead per jam,
budget lead_cap (cost-gateway, P0) → BLOCKED_BUDGET + notifikasi "perlu dibalas manual". Model selalu Claude (P0).
Teks yang dikirim = approvals.payload_json (target disusun di server dari data webhook, bukan dari LLM).
"""
from __future__ import annotations

import json
import time
from datetime import timedelta
from typing import Any, Callable

import psycopg
from ara_common import payload_hash

from app.core import reply_policy

from . import debounce, lead_prompts as lp
from .content_pipeline import Ctx, _notify
from .knowledge import current_version
from .llm_client import BudgetBlocked, LLMError, LLMUnavailable, parse_json

ACTIVE = ("CLASSIFYING", "DRAFTING", "AWAITING_APPROVAL", "SENDING", "BLOCKED_BUDGET")
DRAFTS_PER_HOUR = 5
HISTORY = 12
DM_WINDOW = timedelta(hours=24)            # jendela balasan DM Instagram sejak pesan terakhir customer
COMMENT_TTL = timedelta(days=7)            # balasan komentar publik: tanpa batas Meta; draf dianggap basi setelah 7 hari
MAX_LEN = {"dm": 1000, "comment": 300}     # batas aman (DM Instagram maks 1000; balasan komentar publik singkat)
QUALIFIED_SCORE = 70
TEST_MAX_DAYS = 31


def test_mode_until(today=None):
    """Mode TES (staging): agent lead *_test (koma/deepseek) dipakai sampai tanggal env LEAD_TEST_AGENTS_UNTIL
    (YYYY-MM-DD, WIB, maks 31 hari ke depan). Lewat tanggal / format salah / terlalu jauh → mati otomatis (Claude).
    Hanya untuk app Meta mode Development (pesan dari akun tim, bukan data customer). Wajib mati sebelum App Review."""
    import os
    from datetime import date, datetime as dt
    from zoneinfo import ZoneInfo
    raw = os.environ.get("LEAD_TEST_AGENTS_UNTIL", "").strip()
    if not raw:
        return None
    try:
        until = date.fromisoformat(raw)
    except ValueError:
        return None
    today = today or dt.now(ZoneInfo("Asia/Jakarta")).date()
    return until if today <= until <= today + timedelta(days=TEST_MAX_DAYS) else None


def _role(role: str) -> str:
    return f"{role}_test" if test_mode_until() else role


def _step(ctx: Ctx, run_id: int, lead_id: int, role: str, system: str, user: str) -> dict[str, Any]:
    sid = ctx.conn.execute(
        "INSERT INTO run_steps (run_id, agent_role, status, input_json) VALUES (%s, %s, 'running', %s) RETURNING id",
        (run_id, role, json.dumps({"user": user, "prompt_version": lp.LEAD_PROMPT_VERSION}, ensure_ascii=False))
    ).fetchone()[0]
    try:
        try:
            reply = ctx.llm.complete(role, system, user, run_id=run_id, step_id=sid, lead_id=lead_id)
        except LLMUnavailable:
            time.sleep(3)
            reply = ctx.llm.complete(role, system, user, run_id=run_id, step_id=sid, lead_id=lead_id)
        except LLMError as e:
            if "OUTPUT_TRUNCATED" not in str(e) or isinstance(e, BudgetBlocked):
                raise
            # §6.3: thinking + jawaban melewati max_tokens → ulangi SEKALI dengan max_tokens ×2
            reply = ctx.llm.complete(role, system, user, run_id=run_id, step_id=sid, lead_id=lead_id,
                                     max_tokens_multiplier=2)
        out = parse_json(reply.text)
    except LLMError as e:
        ctx.conn.execute("UPDATE run_steps SET status = %s, error = %s, finished_at = now() WHERE id = %s",
                         ("blocked" if isinstance(e, BudgetBlocked) else "failed", str(e)[:500], sid))
        raise
    ctx.conn.execute("UPDATE run_steps SET status = 'done', output_json = %s, finished_at = now() WHERE id = %s",
                     (json.dumps(out, ensure_ascii=False), sid))
    return out


def _set(conn: psycopg.Connection, run_id: int, status: str, *, finished: bool = False, **extra: Any) -> None:
    sets = "".join(f", {k} = %({k})s" for k in extra)
    conn.execute(f"UPDATE pipeline_runs SET status = %(s)s{sets}"
                 f"{', finished_at = now()' if finished else ''} WHERE id = %(r)s", {"s": status, "r": run_id, **extra})


def _lead(conn: psycopg.Connection, lead_id: int) -> tuple:
    return conn.execute(
        "SELECT l.username, l.stage, a.ig_user_id, b.name, b.voice_profile, b.banned_claims FROM leads l "
        "JOIN ig_accounts a ON a.id = l.ig_account_id JOIN brands b ON b.id = a.brand_id WHERE l.id = %s",
        (lead_id,)).fetchone()


def _history(conn: psycopg.Connection, lead_id: int) -> list[tuple[str, str, str]]:
    rows = conn.execute("SELECT direction, thread, coalesce(text, '') FROM messages WHERE lead_id = %s "
                        "ORDER BY id DESC LIMIT %s", (lead_id, HISTORY)).fetchall()
    return [tuple(r) for r in reversed(rows)]


def _supersede_active(ctx: Ctx, lead_id: int) -> str | None:
    """Run aktif lama: AWAITING_APPROVAL/BLOCKED_BUDGET → SUPERSEDED. Sedang diproses/dikirim → 'busy'."""
    row = ctx.conn.execute("SELECT id, status FROM pipeline_runs WHERE kind = 'lead' AND lead_id = %s "
                           "AND status = ANY(%s)", (lead_id, list(ACTIVE))).fetchone()
    if row is None:
        return None
    rid, status = row
    if status in ("CLASSIFYING", "DRAFTING", "SENDING"):
        return "busy"
    with ctx.conn.transaction():
        ctx.conn.execute("UPDATE approvals SET status = 'SUPERSEDED' WHERE subject_type = 'reply' "
                         "AND subject_id = %s AND status = 'PENDING'", (rid,))
        _set(ctx.conn, rid, "SUPERSEDED", finished=True)
    return None


def run_lead(ctx: Ctx, lead_id: int, r=None) -> str:
    """Debounce jatuh tempo: klasifikasi + draf balasan untuk percakapan lead ini."""
    conn = ctx.conn
    if _supersede_active(ctx, lead_id) == "busy":
        if r is not None:
            debounce.touch(r, lead_id, window_s=30)  # dicoba lagi setelah run yang sedang jalan selesai
        return "BUSY"
    recent_runs = conn.execute("SELECT count(*) FROM pipeline_runs WHERE kind = 'lead' AND lead_id = %s "
                               "AND started_at > now() - interval '1 hour' AND status <> 'SUPERSEDED'",
                               (lead_id,)).fetchone()[0]
    if recent_runs >= DRAFTS_PER_HOUR:
        _notify(ctx, {"kind": "lead_needs_human", "audience": "approver", "lead_id": lead_id,
                      "reason": f"lebih dari {DRAFTS_PER_HOUR} draf balasan dalam 1 jam (batas otomatis)"})
        return "LIMITED"
    snap = conn.execute("SELECT id FROM messages WHERE lead_id = %s AND direction = 'in' ORDER BY id DESC LIMIT 1",
                        (lead_id,)).fetchone()
    if snap is None:
        return "NO_MESSAGE"
    rid = conn.execute("INSERT INTO pipeline_runs (kind, ref_id, lead_id, status, knowledge_version, snapshot_message_id) "
                       "VALUES ('lead', %s, %s, 'CLASSIFYING', %s, %s) RETURNING id",
                       (lead_id, lead_id, current_version(conn), snap[0])).fetchone()[0]
    return _draft(ctx, rid, lead_id, r=r)


def _draft(ctx: Ctx, rid: int, lead_id: int, *, note: str | None = None, r=None) -> str:
    conn = ctx.conn
    username, stage, ig_user_id, brand, voice, banned = _lead(conn, lead_id)
    snap_id = conn.execute("SELECT snapshot_message_id FROM pipeline_runs WHERE id = %s", (rid,)).fetchone()[0]
    thread, last_ig_id, last_at = conn.execute(
        "SELECT thread, ig_message_id, created_at FROM messages WHERE id = %s", (snap_id,)).fetchone()
    history = _history(conn, lead_id)
    # komentar (otomatis): HANYA klasifikasi AI, balasan = template tetap → hemat token (keputusan user 2026-12-28)
    comment_auto = thread == "comment" and note is None and comments_auto(conn)
    try:
        cls = None
        if note is None:
            cls = _step(ctx, rid, lead_id, _role("lead_classifier"), lp.system(lp.CLASSIFIER, brand=brand),
                        lp.conversation(history, thread=thread, username=username))
            intent = str(cls.get("intent") or "lainnya")
            score = max(0, min(100, int(cls.get("score") or 0)))
            conn.execute("UPDATE leads SET intent = %s, score = %s WHERE id = %s", (intent, score, lead_id))
            if intent == "spam":
                _set(conn, rid, "IGNORED", finished=True)
                return "IGNORED"
        else:
            row = conn.execute("SELECT intent, score FROM leads WHERE id = %s", (lead_id,)).fetchone()
            cls = {"intent": row[0], "score": row[1]}
        _set(conn, rid, "DRAFTING")
        if comment_auto:
            out = {"info_untuk_sales": str(cls.get("alasan") or "")}
        else:
            out = _step(ctx, rid, lead_id, _role("lead_responder"),
                        lp.system(lp.RESPONDER, brand=brand, voice=voice, banned=banned, knowledge=ctx.knowledge),
                        lp.conversation(history, thread=thread, username=username, classification=cls, note=note))
    except BudgetBlocked as e:
        _set(conn, rid, "BLOCKED_BUDGET", blocked_at=_now(conn), blocked_step="lead")
        _notify(ctx, {"kind": "lead_needs_human", "audience": "approver", "lead_id": lead_id,
                      "reason": f"budget AI balasan lead habis ({str(e)[:80]})"})
        return "BLOCKED_BUDGET"
    except LLMError as e:
        _set(conn, rid, "FAILED", finished=True)
        _notify(ctx, {"kind": "lead_needs_human", "audience": "approver", "lead_id": lead_id,
                      "reason": f"AI gagal membuat draf ({str(e)[:80]})"})
        return "FAILED"

    newer = conn.execute("SELECT 1 FROM messages WHERE lead_id = %s AND direction = 'in' AND id > %s LIMIT 1",
                         (lead_id, snap_id)).fetchone()
    if newer:  # §4.2 snapshot: draf tidak memperhitungkan pesan terbaru → buang, buat run baru
        _set(conn, rid, "SUPERSEDED", finished=True)
        if r is not None:
            debounce.touch(r, lead_id, window_s=0)
        return "SUPERSEDED"

    if comment_auto:
        return _comment_template(ctx, rid, lead_id, stage, ig_user_id, last_ig_id, cls, out)
    text = str(out.get("balasan") or "").strip()
    if not text:
        _set(conn, rid, "FAILED", finished=True)
        _notify(ctx, {"kind": "lead_needs_human", "audience": "approver", "lead_id": lead_id,
                      "reason": "AI tidak menghasilkan balasan"})
        return "FAILED"
    # komentar dibalas DI KOLOM KOMENTAR (balasan publik), DM dibalas di DM (keputusan user 2026-12-28)
    action = "send_dm" if thread == "dm" else "reply_comment"
    flags = reply_policy.code_flags(text, ctx.knowledge, banned, action=action)
    if len(text) > MAX_LEN[thread]:
        text = text[:MAX_LEN[thread]]
    escalate = bool(out.get("eskalasi")) or (cls.get("intent") in ("minta_demo", "keluhan")) or \
        int(cls.get("score") or 0) >= QUALIFIED_SCORE
    if escalate:
        flags.append("eskalasi_sales")
    if out.get("di_luar_knowledge"):
        flags.append("di_luar_knowledge")
    if str(cls.get("risiko") or "rendah") != "rendah":
        flags.append("risiko_tinggi")
    if test_mode_until():
        flags.append("mode_tes")
    if note is None and _autopilot_candidate(conn, lead_id, cls, flags):
        flags += _verify(ctx, rid, lead_id, brand, history, text)

    if thread == "dm":
        recipient = conn.execute("SELECT external_id FROM lead_identities WHERE lead_id = %s AND kind = 'dm_sender' "
                                 "ORDER BY id LIMIT 1", (lead_id,)).fetchone()
        payload = {"action": "send_dm", "ig_account_id": ig_user_id, "target": {"recipient_id": recipient[0]},
                   "text": text, "asset_keys": []}
        expires_sql, expires_arg = "%s::timestamptz + %s", (last_at, DM_WINDOW)
    else:
        payload = {"action": "reply_comment", "ig_account_id": ig_user_id, "target": {"comment_id": last_ig_id},
                   "text": text, "asset_keys": []}
        expires_sql, expires_arg = "now() + %s", (COMMENT_TTL,)
    with conn.transaction():
        expired = conn.execute(f"SELECT {expires_sql} <= now()", expires_arg).fetchone()[0]
        if expired:
            _set(conn, rid, "EXPIRED", finished=True)
        else:
            kv = conn.execute("SELECT knowledge_version FROM pipeline_runs WHERE id = %s", (rid,)).fetchone()[0]
            aid = conn.execute(
                f"INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, knowledge_version, "
                f"risk_flags, status, expires_at) VALUES ('reply', %s, %s, %s, %s, %s, 'PENDING', {expires_sql}) "
                f"RETURNING id", (rid, json.dumps(payload, ensure_ascii=False), payload_hash(payload, ctx.hmac_key),
                                  kv, flags, *expires_arg)).fetchone()[0]
            _set(conn, rid, "AWAITING_APPROVAL")
            if escalate and stage in ("NEW", "ENGAGED", "NURTURING"):
                conn.execute("UPDATE leads SET stage = 'QUALIFIED' WHERE id = %s", (lead_id,))
    if expired:
        window = "24 jam DM" if thread == "dm" else "7 hari balasan komentar"
        _notify(ctx, {"kind": "lead_needs_human", "audience": "approver", "lead_id": lead_id,
                      "reason": f"jendela {window} sudah lewat; balas manual lewat aplikasi Instagram"})
        return "EXPIRED"
    _notify(ctx, {"kind": "approval_request", "audience": "approver", "approval_id": aid, "lead_id": lead_id})
    if escalate and stage in ("NEW", "ENGAGED", "NURTURING"):
        _notify(ctx, {"kind": "lead_qualified", "audience": "approver", "lead_id": lead_id,
                      "intent": cls.get("intent"), "score": cls.get("score"),
                      "info": str(out.get("info_untuk_sales") or "")[:300]})
    return "AWAITING_APPROVAL"


def _comment_template(ctx: Ctx, rid: int, lead_id: int, stage: str, ig_user_id: str, comment_id: str,
                      cls: dict, out: dict) -> str:
    """Komentar otomatis: balasan publik = TEMPLATE TETAP (tanpa AI penulis/verifier → hemat token).
    Penting (minta demo/penawaran, keluhan, skor tinggi, berisiko) → template ajakan DM + notifikasi sales;
    selain itu → template terima kasih. api memeriksa teksnya persis sama dengan konstanta. Batas harian per lead
    tercapai → approval manual."""
    conn = ctx.conn
    intent, score = str(cls.get("intent") or "lainnya"), int(cls.get("score") or 0)
    escalate = intent in ("minta_demo", "keluhan") or score >= QUALIFIED_SCORE
    important = escalate or str(cls.get("risiko") or "rendah") != "rendah"
    text, flag = ((reply_policy.HANDOFF_TEXT, reply_policy.HANDOFF_FLAG) if important
                  else (reply_policy.COMMENT_TEMPLATE_TEXT, reply_policy.TEMPLATE_FLAG))
    _enabled, _delay, cap = autopilot_settings(conn)
    flags = [flag] + (["mode_tes"] if test_mode_until() else [])
    auto = _auto_sent_today(conn, lead_id) < cap
    flags = (["autopilot"] if auto else ["batas_autopilot"]) + flags
    payload = {"action": "reply_comment", "ig_account_id": ig_user_id, "target": {"comment_id": comment_id},
               "text": text, "asset_keys": []}
    with conn.transaction():
        kv = conn.execute("SELECT knowledge_version FROM pipeline_runs WHERE id = %s", (rid,)).fetchone()[0]
        aid = conn.execute(
            "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, knowledge_version, "
            "risk_flags, status, expires_at) VALUES ('reply', %s, %s, %s, %s, %s, 'PENDING', now() + %s) RETURNING id",
            (rid, json.dumps(payload, ensure_ascii=False), payload_hash(payload, ctx.hmac_key), kv, flags,
             COMMENT_TTL)).fetchone()[0]
        _set(conn, rid, "AWAITING_APPROVAL")
        if escalate and stage in ("NEW", "ENGAGED", "NURTURING"):
            conn.execute("UPDATE leads SET stage = 'QUALIFIED' WHERE id = %s", (lead_id,))
    if not auto:
        _notify(ctx, {"kind": "approval_request", "audience": "approver", "approval_id": aid, "lead_id": lead_id})
    elif important:
        reasons = (["eskalasi_sales"] if escalate else []) + (["risiko_tinggi"] if not escalate else [])
        _notify(ctx, {"kind": "comment_handoff", "audience": "approver", "lead_id": lead_id, "intent": intent,
                      "reasons": reasons, "info": str(out.get("info_untuk_sales") or "")[:300]})
    return "AWAITING_APPROVAL"


def autopilot_settings(conn: psycopg.Connection) -> tuple[bool, int, int]:
    """(enabled, delay_s, daily_cap_per_lead). Tabel belum ada / kosong → mati."""
    try:
        row = conn.execute("SELECT enabled, delay_s, daily_cap_per_lead FROM autopilot_settings WHERE id = 1").fetchone()
    except psycopg.Error:
        return False, 90, 3
    return (bool(row[0]), int(row[1]), int(row[2])) if row else (False, 90, 3)


def _auto_sent_today(conn: psycopg.Connection, lead_id: int) -> int:
    return conn.execute(
        "SELECT count(*) FROM approvals a JOIN pipeline_runs p ON p.id = a.subject_id WHERE a.subject_type = 'reply' "
        "AND p.lead_id = %s AND a.decided_via = 'auto_policy' AND a.decided_at > now() - interval '24 hours'",
        (lead_id,)).fetchone()[0]


def comments_auto(conn: psycopg.Connection) -> bool:
    """Sakelar darurat komentar → DM otomatis (default menyala). Kolom belum ada → mati (aman)."""
    try:
        row = conn.execute("SELECT comments_auto FROM autopilot_settings WHERE id = 1").fetchone()
    except psycopg.Error:
        return False
    return bool(row and row[0])


def _autopilot_candidate(conn: psycopg.Connection, lead_id: int, cls: dict, flags: list[str]) -> bool:
    enabled, _delay, _cap = autopilot_settings(conn)
    return enabled and _auto_eligible(conn, lead_id, cls, flags)


def _auto_eligible(conn: psycopg.Connection, lead_id: int, cls: dict, flags: list[str]) -> bool:
    _enabled, _delay, cap = autopilot_settings(conn)
    if str(cls.get("intent")) not in reply_policy.AUTO_INTENTS:
        return False
    if set(flags) & reply_policy.BLOCKING:
        return False
    if _auto_sent_today(conn, lead_id) >= cap:
        flags.append("batas_autopilot")
        return False
    return True


def _verify(ctx: Ctx, rid: int, lead_id: int, brand: str, history: list, text: str) -> list[str]:
    """Pemeriksa kedua (LLM): semua klaim draf harus didukung knowledge. Gagal / error → manusia."""
    try:
        v = _step(ctx, rid, lead_id, _role("lead_verifier"), lp.system(lp.VERIFIER, brand=brand, knowledge=ctx.knowledge),
                  lp.verify_input(history, text))
    except LLMError:
        return ["verifikasi_gagal"]
    if v.get("lolos") is True and not v.get("klaim_tidak_didukung"):
        return ["autopilot"]
    return ["verifikasi_gagal"]


def _now(conn: psycopg.Connection):
    return conn.execute("SELECT now()").fetchone()[0]


# ---------------------------------------------------------------- keputusan approver & pengiriman
def reply_decisions(ctx: Ctx, call_iggw: Callable[[int], dict] | None, r=None) -> list[tuple[int, str]]:
    """Run AWAITING_APPROVAL/SENDING yang approval terbarunya sudah diputuskan atau kedaluwarsa."""
    conn = ctx.conn
    rows = conn.execute(
        "SELECT p.id, p.lead_id, p.status, a.id, a.status, a.note, a.expires_at <= now() FROM pipeline_runs p "
        "JOIN LATERAL (SELECT id, status, note, expires_at FROM approvals WHERE subject_type = 'reply' "
        "              AND subject_id = p.id ORDER BY id DESC LIMIT 1) a ON true "
        "WHERE p.kind = 'lead' AND p.status IN ('AWAITING_APPROVAL', 'SENDING') ORDER BY p.id LIMIT 10").fetchall()
    out = []
    for rid, lead_id, run_status, aid, astatus, note, expired in rows:
        if astatus == "APPROVED":
            if call_iggw is None:
                continue  # ig-gateway belum dikonfigurasi (IG_GATEWAY_URL) — tetap menunggu
            out.append((rid, _send(ctx, rid, lead_id, aid, call_iggw)))
        elif astatus == "REJECTED":
            _set(conn, rid, "REJECTED", finished=True)
            out.append((rid, "REJECTED"))
        elif astatus == "REVISION":
            _set(conn, rid, "DRAFTING")
            out.append((rid, _draft(ctx, rid, lead_id, note=note or "perbaiki sesuai catatan approver", r=r)))
        elif astatus == "PENDING" and expired:
            with conn.transaction():
                conn.execute("UPDATE approvals SET status = 'EXPIRED' WHERE id = %s AND status = 'PENDING'", (aid,))
                _set(conn, rid, "EXPIRED", finished=True)
            _notify(ctx, {"kind": "lead_needs_human", "audience": "approver", "lead_id": lead_id,
                          "reason": "draf tidak disetujui sebelum jendela balasan habis; balas manual di Instagram"})
            out.append((rid, "EXPIRED"))
    return out


def _send(ctx: Ctx, rid: int, lead_id: int, aid: int, call_iggw: Callable[[int], dict]) -> str:
    conn = ctx.conn
    _set(conn, rid, "SENDING")
    try:
        call_iggw(aid)
    except Exception:  # noqa: BLE001 — ig-gateway tidak terjangkau: state job di DB yang menentukan
        pass
    job = conn.execute("SELECT send_state, ig_object_id, last_error FROM publish_jobs WHERE approval_id = %s",
                       (aid,)).fetchone()
    if job is None:
        return "SENDING"  # belum sampai ig-gateway; dicoba lagi tick berikutnya
    state, obj_id, err = job
    if state == "SENT":
        payload, via = conn.execute("SELECT payload_json, decided_via FROM approvals WHERE id = %s", (aid,)).fetchone()
        thread = "comment" if payload["action"] == "reply_comment" else "dm"
        with conn.transaction():
            conn.execute("INSERT INTO messages (lead_id, thread, direction, text, ig_message_id) "
                         "VALUES (%s, %s, 'out', %s, %s) ON CONFLICT (ig_message_id) DO NOTHING",
                         (lead_id, thread, payload["text"], obj_id or f"out:{aid}"))
            conn.execute("UPDATE leads SET stage = 'ENGAGED' WHERE id = %s AND stage = 'NEW'", (lead_id,))
            _set(conn, rid, "SENT", finished=True)
        _notify(ctx, {"kind": "reply_sent", "audience": "approver", "lead_id": lead_id, "thread": thread,
                      "auto": via == "auto_policy"})
        return "SENT"
    if state in ("FAILED", "SEND_UNKNOWN"):
        _set(conn, rid, state, finished=True)
        _notify(ctx, {"kind": "reply_failed", "audience": "approver", "lead_id": lead_id, "state": state,
                      "reason": (err or "")[:200]})
        return state
    return "SENDING"
