"""Pipeline konten feed/carousel (ARCHITECTURE.md §4.1) — dijalankan worker sebagai worker_role.

BRIEF → ANALYZING → WRITING → TEXT_QA ─(gagal, maks 2x tulis ulang)→ WRITING … → FAILED
                                      └─ lolos → AWAITING_APPROVAL (approval PENDING + payload_hash HMAC)
Setiap langkah berbayar bisa berhenti di BLOCKED_BUDGET (budget habis) dan dilanjutkan dari langkah yang sama
dengan resume_run(). Approval & aksi keluar tetap wajib manusia (api_role).
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol

import psycopg
from ara_common import payload_hash

from app.core.notify import Publisher
from app.core.secrets import get_secret

from . import prompts
from .knowledge import build_pack, current_version
from .llm_client import BudgetBlocked, LLMError, LLMReply, LLMUnavailable, parse_json

MAX_REWRITES = 2
MAX_VISION_IMAGES = 5  # foto yang dibaca AI per brief (biaya)
RETRY_UNAVAILABLE_S = 3
CAPTION_MAX = 2200            # batas Instagram (caption + hashtag)
CAPTION_SOFT_MAX = 1200       # target caption tanpa hashtag; AI tidak bisa menghitung → dicek di kode
APPROVAL_TTL = timedelta(days=7)  # belum dijadwalkan; konten terjadwal: scheduled_at + 24 jam (§5)


class LLM(Protocol):
    def complete(self, agent_role: str, system: str, user: str, **ids: Any) -> LLMReply: ...


@dataclass
class Ctx:
    conn: psycopg.Connection
    llm: LLM
    publisher: Publisher | None
    knowledge: str
    hmac_key: bytes
    media: Any = None  # MediaStore; dibuat dari env saat pertama dibutuhkan (mode /briefbaca)
    redis: Any = None  # Redis worker: stream meta_events + debounce lead (None → pipeline lead nonaktif)


def _brand(conn: psycopg.Connection, brand_id: int) -> tuple[str, str, list[str]]:
    return conn.execute("SELECT name, voice_profile, banned_claims FROM brands WHERE id = %s", (brand_id,)).fetchone()


def _set_status(conn: psycopg.Connection, run_id: int, content_id: int, status: str, **extra: Any) -> None:
    sets = ", ".join(f"{k} = %({k})s" for k in extra)
    conn.execute(f"UPDATE pipeline_runs SET status = %(s)s{', ' + sets if sets else ''} WHERE id = %(r)s",
                 {"s": status, "r": run_id, **extra})
    conn.execute("UPDATE content_items SET status = %s WHERE id = %s", (status, content_id))


def _step(ctx: Ctx, run_id: int, content_id: int, role: str, system: str, user: str,
          images: list[bytes] | None = None) -> dict[str, Any]:
    extra = {"images": images} if images else {}
    sid = ctx.conn.execute(
        "INSERT INTO run_steps (run_id, agent_role, status, input_json) VALUES (%s, %s, 'running', %s) RETURNING id",
        (run_id, role, json.dumps({"user": user, "prompt_version": prompts.PROMPT_VERSION}))).fetchone()[0]
    try:
        try:
            reply = ctx.llm.complete(role, system, user, run_id=run_id, step_id=sid, content_id=content_id, **extra)
        except LLMUnavailable:
            # provider/gateway sibuk sesaat (503): coba sekali lagi setelah jeda singkat
            time.sleep(RETRY_UNAVAILABLE_S)
            reply = ctx.llm.complete(role, system, user, run_id=run_id, step_id=sid, content_id=content_id, **extra)
        except LLMError as e:
            if "OUTPUT_TRUNCATED" not in str(e) or isinstance(e, BudgetBlocked):
                raise
            # §6.3: output terpotong → ulangi SEKALI dengan max_tokens ×2; masih terpotong → gagal
            reply = ctx.llm.complete(role, system, user, run_id=run_id, step_id=sid, content_id=content_id,
                                     max_tokens_multiplier=2, **extra)
        out = parse_json(reply.text)
    except LLMError as e:
        ctx.conn.execute("UPDATE run_steps SET status = %s, error = %s, finished_at = now() WHERE id = %s",
                         ("blocked" if isinstance(e, BudgetBlocked) else "failed", str(e)[:500], sid))
        raise
    ctx.conn.execute("UPDATE run_steps SET status = 'done', output_json = %s, finished_at = now() WHERE id = %s",
                     (json.dumps(out, ensure_ascii=False), sid))
    return out


def _notify(ctx: Ctx, event: dict[str, Any]) -> None:
    if ctx.publisher is not None:
        try:
            ctx.publisher.publish(event)
        except Exception:  # notifikasi gagal tidak membatalkan run; status tetap tersimpan di DB
            pass


def start_run(conn: psycopg.Connection, brief_id: int, *, fmt: str = "feed") -> tuple[int, int]:
    """Buat run + content_item untuk brief (status BRIEF)."""
    with conn.transaction():
        kv = current_version(conn)
        cid = conn.execute("INSERT INTO content_items (brief_id, format, knowledge_version, status) "
                           "VALUES (%s, %s, %s, 'BRIEF') RETURNING id", (brief_id, fmt, kv)).fetchone()[0]
        rid = conn.execute("INSERT INTO pipeline_runs (kind, ref_id, status, knowledge_version) "
                           "VALUES ('content', %s, 'BRIEF', %s) RETURNING id", (cid, kv)).fetchone()[0]
    return rid, cid


def _brief_text(conn: psycopg.Connection, brief_id: int) -> tuple[int, str, list[str], bool]:
    brand_id, goal, audience, notes, images, read_images = conn.execute(
        "SELECT brand_id, goal, audience, notes, image_keys, read_images FROM briefs WHERE id = %s",
        (brief_id,)).fetchone()
    text = f"Tujuan: {goal}\nAudiens: {audience or '-'}\nCatatan: {notes or '-'}\nJumlah foto lampiran: {len(images)}"
    return brand_id, text, list(images), bool(read_images)


def resume_run(ctx: Ctx, run_id: int) -> str:
    """Jalankan/lanjutkan run sampai AWAITING_APPROVAL, FAILED, atau BLOCKED_BUDGET. Kembalikan status akhir."""
    conn = ctx.conn
    status, cid, blocked_step = conn.execute(
        "SELECT status, ref_id, blocked_step FROM pipeline_runs WHERE id = %s AND kind = 'content'",
        (run_id,)).fetchone()
    brief_id, fmt = conn.execute("SELECT brief_id, format FROM content_items WHERE id = %s", (cid,)).fetchone()
    brand_id, brief, images, read_images = _brief_text(conn, brief_id)
    name, voice, banned = _brand(conn, brand_id)
    sys_ = {k: prompts.system(t, brand=name, voice=voice, banned=banned, knowledge=ctx.knowledge)
            for k, t in (("analis", prompts.ANALIS), ("penulis", prompts.PENULIS), ("qa", prompts.QA))}
    step = blocked_step if status == "BLOCKED_BUDGET" else status
    if step in ("AWAITING_APPROVAL", "FAILED", "PUBLISHED", "REJECTED"):
        return step

    def prev(role: str) -> dict | None:
        row = conn.execute("SELECT output_json FROM run_steps WHERE run_id = %s AND agent_role = %s AND "
                           "status = 'done' ORDER BY id DESC LIMIT 1", (run_id, role)).fetchone()
        return row[0] if row else None

    try:
        # mode /briefbaca: AI membaca isi foto dulu → deskripsi masuk brief untuk Analis, Penulis, dan QA
        photos = prev("pembaca_foto") if (read_images and images) else None
        if read_images and images and photos is None:
            _set_status(conn, run_id, cid, "READING_IMAGES", blocked_step=None)
            if ctx.media is None:
                from app.core.media import media_store_from_env
                ctx.media = media_store_from_env()
            imgs = [ctx.media.get_bytes(k) for k in images[:MAX_VISION_IMAGES]]
            photos = _step(ctx, run_id, cid, "pembaca_foto", prompts.PEMBACA_FOTO.format(brand=name),
                           f"Deskripsikan {len(imgs)} foto berikut sesuai urutan.", images=imgs)
        if photos:
            if photos.get("sensitif"):
                _set_status(conn, run_id, cid, "FAILED", finished_at=_now(conn))
                _notify(ctx, {"kind": "content_failed", "audience": "admin", "run_id": run_id, "content_id": cid,
                              "reason": "foto memuat data pribadi/sensitif — jangan dipakai untuk konten",
                              "issues": [str(photos.get("alasan_sensitif", ""))[:200]]})
                return "FAILED"
            desc = []
            for i, f in enumerate(photos.get("foto", []), 1):
                line = f"- Foto {i}: {f.get('isi', '')}"
                if f.get("fitur_terlihat"):
                    line += f" (fitur: {f['fitur_terlihat']})"
                desc.append(line)
            # nama orang yang terbaca di foto TIDAK diteruskan ke penulis; dipakai cek privasi deterministik
            names_seen = [str(n).strip() for n in photos.get("nama_terlihat", []) if len(str(n).strip()) >= 3]
            photo_flags = (["foto_nama_terlihat"] if names_seen else []) +                 (["foto_data_internal"] if photos.get("data_internal_terlihat") else [])
            brief += ("\n\nDESKRIPSI FOTO (dibaca AI; caption WAJIB sesuai isi foto, jangan menyebut hal yang tidak ada "
                      "di foto/knowledge):\n" + "\n".join(desc) + f"\nRingkasan: {photos.get('ringkasan', '')}")

        else:
            names_seen, photo_flags = [], []

        analysis = prev("analis")
        if analysis is None or step in ("BRIEF", "ANALYZING", "READING_IMAGES"):
            _set_status(conn, run_id, cid, "ANALYZING", blocked_step=None)
            analysis = _step(ctx, run_id, cid, "analis", sys_["analis"], f"BRIEF:\n{brief}")

        # revisi dari approver memulai siklus tulis ulang baru (jatah 2x perbaikan dihitung sejak revisi terakhir)
        rev = conn.execute("SELECT id, input_json FROM run_steps WHERE run_id = %s AND agent_role = 'revisi' "
                           "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
        since = rev[0] if rev else 0
        rewrites = conn.execute("SELECT count(*) FROM run_steps WHERE run_id = %s AND agent_role = 'penulis' "
                                "AND status = 'done' AND id > %s", (run_id, since)).fetchone()[0]
        draft = prev("penulis") if step == "TEXT_QA" else None
        if rewrites:
            issues: list[str] = (prev("qa") or {}).get("issues", [])
        else:
            issues = [rev[1]["note"]] if rev else []
        approver_note = rev[1]["note"] if rev else None
        while True:
            if draft is None:
                if rewrites > MAX_REWRITES:
                    break
                _set_status(conn, run_id, cid, "WRITING", blocked_step=None)
                user = f"BRIEF:\n{brief}\n\nHASIL ANALIS:\n{json.dumps(analysis, ensure_ascii=False)}"
                if approver_note:
                    user += f"\n\nREVISI WAJIB DARI APPROVER (manusia):\n{approver_note}"
                qa_issues = [i for i in issues if i != approver_note]
                if qa_issues:
                    user += "\n\nPERBAIKI MASALAH QA BERIKUT:\n- " + "\n- ".join(qa_issues)
                draft = _step(ctx, run_id, cid, "penulis", sys_["penulis"], user)
                rewrites += 1
            caption = str(draft.get("caption", "")).strip()
            tags = [str(h).strip() for h in draft.get("hashtags", []) if str(h).strip().startswith("#")][:30]
            local = _local_checks(caption, tags, banned) + _privacy_checks(caption, names_seen)
            _set_status(conn, run_id, cid, "TEXT_QA", blocked_step=None)
            verdict = _step(ctx, run_id, cid, "qa", sys_["qa"],
                            f"BRIEF:\n{brief}\n\nCAPTION:\n{caption}\n\nHASHTAG: {' '.join(tags)}")
            issues = [str(i) for i in verdict.get("issues", [])] + local
            if verdict.get("pass") is True and not local:
                return _await_approval(ctx, run_id, cid, fmt, caption, tags, images, photo_flags)
            draft = None
            if rewrites > MAX_REWRITES:
                break
        _set_status(conn, run_id, cid, "FAILED", finished_at=_now(conn))
        _notify(ctx, {"kind": "content_failed", "audience": "admin", "run_id": run_id, "content_id": cid,
                      "reason": "QA gagal setelah 2x tulis ulang", "issues": issues[:5]})
        return "FAILED"
    except BudgetBlocked:
        current = conn.execute("SELECT status FROM pipeline_runs WHERE id = %s", (run_id,)).fetchone()[0]
        _set_status(conn, run_id, cid, "BLOCKED_BUDGET", blocked_step=current, blocked_at=_now(conn))
        _notify(ctx, {"kind": "content_blocked", "audience": "admin", "run_id": run_id, "content_id": cid,
                      "step": current})
        return "BLOCKED_BUDGET"
    except LLMError as e:
        _set_status(conn, run_id, cid, "FAILED", finished_at=_now(conn))
        _notify(ctx, {"kind": "content_failed", "audience": "admin", "run_id": run_id, "content_id": cid,
                      "reason": str(e)[:200], "issues": []})
        return "FAILED"


def start_revision(ctx: Ctx, run_id: int, note: str) -> str:
    """Approver minta revisi (approval REVISION): tulis ulang dengan catatan, QA, lalu approval baru."""
    cid = ctx.conn.execute("SELECT ref_id FROM pipeline_runs WHERE id = %s", (run_id,)).fetchone()[0]
    with ctx.conn.transaction():
        ctx.conn.execute("INSERT INTO run_steps (run_id, agent_role, status, input_json, finished_at) "
                         "VALUES (%s, 'revisi', 'done', %s, now())", (run_id, json.dumps({"note": note[:2000]})))
        _set_status(ctx.conn, run_id, cid, "WRITING", blocked_step=None)
    return resume_run(ctx, run_id)


def _now(conn: psycopg.Connection):
    return conn.execute("SELECT now()").fetchone()[0]


def _privacy_checks(caption: str, names_seen: list[str]) -> list[str]:
    """Nama orang yang terbaca di foto tidak boleh muncul di caption (nama lengkap maupun kata pertamanya)."""
    low = caption.lower()
    issues = []
    for n in names_seen:
        parts = [n] + [w for w in n.split() if len(w) >= 4][:1]
        if any(p.lower() in low for p in parts):
            issues.append("caption menyebut nama orang dari foto (privasi): hapus nama, pakai istilah umum")
            break
    return issues


def _local_checks(caption: str, tags: list[str], banned: list[str]) -> list[str]:
    """Pengaman deterministik di samping QA LLM."""
    issues = []
    if not caption:
        issues.append("caption kosong")
    if len(caption) > CAPTION_SOFT_MAX:
        issues.append(f"caption {len(caption)} karakter, maksimal {CAPTION_SOFT_MAX}: padatkan, buang kalimat yang "
                      "mengulang, pertahankan hook, fakta utama, dan CTA")
    if len(caption) + sum(len(t) + 1 for t in tags) > CAPTION_MAX:
        issues.append(f"caption + hashtag melebihi {CAPTION_MAX} karakter")
    low = caption.lower()
    issues += [f"mengandung klaim terlarang: {b}" for b in banned if b and b.lower() in low]
    return issues


def _await_approval(ctx: Ctx, run_id: int, cid: int, fmt: str, caption: str, tags: list[str],
                    images: list[str], risk_flags: list[str] | None = None) -> str:
    conn = ctx.conn
    ig = conn.execute("SELECT a.ig_user_id FROM ig_accounts a JOIN briefs b ON b.brand_id = a.brand_id "
                      "JOIN content_items c ON c.brief_id = b.id WHERE c.id = %s AND a.active ORDER BY a.id LIMIT 1",
                      (cid,)).fetchone()
    payload = {"action": "publish_post", "ig_account_id": ig[0] if ig else None, "format": fmt,
               "text": caption + ("\n\n" + " ".join(tags) if tags else ""), "asset_keys": images, "target": None}
    with conn.transaction():
        conn.execute("UPDATE content_items SET caption = %s, hashtags = %s, asset_keys = %s WHERE id = %s",
                     (caption, tags, images, cid))
        kv = conn.execute("SELECT knowledge_version FROM content_items WHERE id = %s", (cid,)).fetchone()[0]
        aid = conn.execute(
            "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, knowledge_version, risk_flags, "
            "status, expires_at) VALUES ('content', %s, %s, %s, %s, %s, 'PENDING', now() + %s) RETURNING id",
            (cid, json.dumps(payload, ensure_ascii=False), payload_hash(payload, ctx.hmac_key), kv,
             list(risk_flags or []), APPROVAL_TTL)).fetchone()[0]
        _set_status(conn, run_id, cid, "AWAITING_APPROVAL")
    _notify(ctx, {"kind": "approval_request", "audience": "approver", "approval_id": aid, "subject_type": "content",
                  "content_id": cid})
    return "AWAITING_APPROVAL"


def make_ctx(conn: psycopg.Connection, llm: LLM, publisher: Publisher | None, *,
             knowledge: str | None = None, hmac_key: bytes | None = None, media: Any = None) -> Ctx:
    key = hmac_key or get_secret("payload_hmac_key").encode()
    return Ctx(conn, llm, publisher, knowledge if knowledge is not None else build_pack(), key, media)


