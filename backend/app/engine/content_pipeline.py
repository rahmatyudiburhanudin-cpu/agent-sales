"""Pipeline konten feed/carousel (ARCHITECTURE.md §4.1) — dijalankan worker sebagai worker_role.

BRIEF → ANALYZING → WRITING → TEXT_QA ─(gagal, maks 2x tulis ulang)→ WRITING … → FAILED
                                      └─ lolos → AWAITING_APPROVAL (approval PENDING + payload_hash HMAC)
Setiap langkah berbayar bisa berhenti di BLOCKED_BUDGET (budget habis) dan dilanjutkan dari langkah yang sama
dengan resume_run(). Approval & aksi keluar tetap wajib manusia (api_role).
"""
from __future__ import annotations

import base64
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
from .llm_client import BudgetBlocked, LLMError, LLMReply, LLMUnavailable, MediaUnknown, parse_json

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


def start_run(conn: psycopg.Connection, brief_id: int, *, fmt: str | None = None) -> tuple[int, int]:
    """Buat run + content_item untuk brief (status BRIEF). Brief /video → format reel."""
    if fmt is None:
        kind = conn.execute("SELECT media_kind FROM briefs WHERE id = %s", (brief_id,)).fetchone()[0]
        fmt = "reel" if kind == "video" else "feed"
    with conn.transaction():
        kv = current_version(conn)
        cid = conn.execute("INSERT INTO content_items (brief_id, format, knowledge_version, status) "
                           "VALUES (%s, %s, %s, 'BRIEF') RETURNING id", (brief_id, fmt, kv)).fetchone()[0]
        rid = conn.execute("INSERT INTO pipeline_runs (kind, ref_id, status, knowledge_version) "
                           "VALUES ('content', %s, 'BRIEF', %s) RETURNING id", (cid, kv)).fetchone()[0]
    return rid, cid


def _brief_text(conn: psycopg.Connection, brief_id: int) -> tuple[int, str, list[str], bool, str]:
    brand_id, goal, audience, notes, images, read_images, media_kind = conn.execute(
        "SELECT brand_id, goal, audience, notes, image_keys, read_images, media_kind FROM briefs WHERE id = %s",
        (brief_id,)).fetchone()
    text = f"Tujuan: {goal}\nAudiens: {audience or '-'}\nCatatan: {notes or '-'}\nJumlah foto lampiran: {len(images)}"
    return brand_id, text, list(images), bool(read_images), media_kind


def resume_run(ctx: Ctx, run_id: int) -> str:
    """Jalankan/lanjutkan run sampai AWAITING_APPROVAL, FAILED, atau BLOCKED_BUDGET. Kembalikan status akhir."""
    conn = ctx.conn
    status, cid, blocked_step = conn.execute(
        "SELECT status, ref_id, blocked_step FROM pipeline_runs WHERE id = %s AND kind = 'content'",
        (run_id,)).fetchone()
    brief_id, fmt = conn.execute("SELECT brief_id, format FROM content_items WHERE id = %s", (cid,)).fetchone()
    brand_id, brief, images, read_images, media_kind = _brief_text(conn, brief_id)
    ai_image, ai_video = media_kind == "image", media_kind == "video"
    name, voice, banned = _brand(conn, brand_id)
    extra_pen = prompts.PENULIS_GAMBAR if ai_image else prompts.PENULIS_VIDEO if ai_video else ""
    extra_qa = prompts.QA_GAMBAR if ai_image else prompts.QA_VIDEO if ai_video else ""
    templates = (("analis", prompts.ANALIS), ("penulis", prompts.PENULIS + extra_pen), ("qa", prompts.QA + extra_qa))
    sys_ = {k: prompts.system(t, brand=name, voice=voice, banned=banned, knowledge=ctx.knowledge)
            for k, t in templates}
    step = blocked_step if status == "BLOCKED_BUDGET" else status
    if step in ("AWAITING_APPROVAL", "SCRIPT_APPROVAL", "FAILED", "PUBLISHED", "REJECTED"):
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

        if step == "VIDEO_GENERATING":   # lanjutan setelah BLOCKED_BUDGET: naskah sudah disetujui
            return submit_video(ctx, run_id, cid)
        if step == "IMAGE_GENERATING":   # lanjutan (mis. setelah BLOCKED_BUDGET): teks sudah lolos QA
            draft = prev("penulis") or {}
            caption = str(draft.get("caption", "")).strip()
            tags = [str(h).strip() for h in draft.get("hashtags", []) if str(h).strip().startswith("#")][:30]
            return _generate_image(ctx, run_id, cid, fmt, caption, tags, draft, photo_flags)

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
            image_prompt = str(draft.get("image_prompt", "")).strip() if ai_image else ""
            if ai_image and len(image_prompt) < 20:
                local.append("image_prompt kosong/terlalu pendek: tulis deskripsi visual 40–120 kata")
            if ai_video:
                local += _video_checks(draft)
            _set_status(conn, run_id, cid, "TEXT_QA", blocked_step=None)
            qa_user = f"BRIEF:\n{brief}\n\nCAPTION:\n{caption}\n\nHASHTAG: {' '.join(tags)}"
            if ai_image:
                qa_user += f"\n\nIMAGE PROMPT:\n{image_prompt}"
            if ai_video:
                qa_user += (f"\n\nSCRIPT ({draft.get('seconds')} detik):\n{draft.get('script', '')}"
                            f"\n\nVIDEO PROMPT:\n{draft.get('video_prompt', '')}")
            verdict = _step(ctx, run_id, cid, "qa", sys_["qa"], qa_user)
            issues = [str(i) for i in verdict.get("issues", [])] + local
            if verdict.get("pass") is True and not local:
                if ai_image:
                    return _generate_image(ctx, run_id, cid, fmt, caption, tags, draft, photo_flags)
                if ai_video:
                    return _await_script_approval(ctx, run_id, cid, caption, tags, draft)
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


# ------------------------------------------------------------------ video Reels (MEDIA_ARCHITECTURE §6)
MAX_SCRIPT_WORDS = 75
VIDEO_ATTEMPTS = 2          # 1x ulang bila provider gagal (approval naskah tetap berlaku)


def _norm(t: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def _video_checks(draft: dict) -> list[str]:
    """Pengaman deterministik naskah & prompt video (di samping QA LLM)."""
    issues = []
    script = str(draft.get("script", "")).strip()
    prompt = str(draft.get("video_prompt", "")).strip()
    try:
        seconds = int(draft.get("seconds") or 0)
    except (TypeError, ValueError):
        seconds = 0
    if not script:
        issues.append("script (ucapan presenter) kosong")
    elif len(script.split()) > MAX_SCRIPT_WORDS:
        issues.append(f"script {len(script.split())} kata, maksimal {MAX_SCRIPT_WORDS} (±30 detik)")
    if not 10 <= seconds <= 30:
        issues.append("seconds harus bilangan bulat 10–30")
    if len(prompt) < 40:
        issues.append("video_prompt kosong/terlalu pendek: 60–150 kata")
    elif script and _norm(script) not in _norm(prompt):
        issues.append("ucapan di video_prompt harus PERSIS sama dengan script")
    return issues


def _await_script_approval(ctx: Ctx, run_id: int, cid: int, caption: str, tags: list[str], draft: dict) -> str:
    """SCRIPT_APPROVAL: naskah disetujui manusia DULU sebelum video (mahal) dibuat (§4.3, keputusan user 2026-12-30)."""
    import hashlib
    conn = ctx.conn
    script = str(draft["script"]).strip()
    payload = {"action": "video_script", "content_id": cid, "text": script, "seconds": int(draft["seconds"]),
               "video_prompt": str(draft["video_prompt"]).strip(), "caption": caption, "hashtags": tags}
    with conn.transaction():
        conn.execute("UPDATE content_items SET caption = %s, hashtags = %s, script = %s, script_hash = %s "
                     "WHERE id = %s", (caption, tags, script, hashlib.sha256(script.encode()).hexdigest(), cid))
        kv = conn.execute("SELECT knowledge_version FROM content_items WHERE id = %s", (cid,)).fetchone()[0]
        aid = conn.execute(
            "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, knowledge_version, risk_flags, "
            "status, expires_at) VALUES ('script', %s, %s, %s, %s, '{video_ai}', 'PENDING', now() + %s) RETURNING id",
            (cid, json.dumps(payload, ensure_ascii=False), payload_hash(payload, ctx.hmac_key), kv,
             APPROVAL_TTL)).fetchone()[0]
        _set_status(conn, run_id, cid, "SCRIPT_APPROVAL")
    _notify(ctx, {"kind": "approval_request", "audience": "approver", "approval_id": aid, "subject_type": "script",
                  "content_id": cid})
    return "SCRIPT_APPROVAL"


def _approved_script(ctx: Ctx, cid: int) -> dict:
    from ara_common import verify_payload_hash
    row = ctx.conn.execute("SELECT payload_json, payload_hash FROM approvals WHERE subject_type = 'script' "
                           "AND subject_id = %s AND status = 'APPROVED' ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
    if row is None or not verify_payload_hash(row[0], row[1], ctx.hmac_key):
        raise LLMError("naskah video yang disetujui tidak ditemukan / hash tidak cocok")
    return row[0]


def submit_video(ctx: Ctx, run_id: int, cid: int) -> str:
    """VIDEO_GENERATING: kirim ke cost-gateway (Seedance). Hanya dari naskah yang DISETUJUI (hash diverifikasi).
    Submit tidak pasti (timeout) → FAILED + cek manual; TIDAK diulang otomatis (Seedance tanpa idempotency)."""
    conn = ctx.conn
    spec = _approved_script(ctx, cid)
    attempt = conn.execute("SELECT count(*) FROM run_steps WHERE run_id = %s AND agent_role = 'video'",
                           (run_id,)).fetchone()[0] + 1
    if attempt > VIDEO_ATTEMPTS:
        raise LLMError(f"video gagal dibuat setelah {VIDEO_ATTEMPTS} percobaan")
    _set_status(conn, run_id, cid, "VIDEO_GENERATING", blocked_step=None)
    try:
        out = ctx.llm.video_submit(spec["video_prompt"], seconds=int(spec["seconds"]), content_id=cid, run_id=run_id)
    except MediaUnknown as e:
        conn.execute("INSERT INTO run_steps (run_id, agent_role, status, error, finished_at) "
                     "VALUES (%s, 'video', 'failed', %s, now())", (run_id, str(e)[:500]))
        _set_status(conn, run_id, cid, "FAILED", finished_at=_now(conn))
        _notify(ctx, {"kind": "content_failed", "audience": "admin", "run_id": run_id, "content_id": cid,
                      "reason": "status submit video TIDAK PASTI (timeout) — cek tagihan/dashboard BytePlus; "
                                "tidak dikirim ulang otomatis supaya tidak bayar dua kali", "issues": []})
        return "FAILED"
    conn.execute("INSERT INTO run_steps (run_id, agent_role, status, input_json, output_json) "
                 "VALUES (%s, 'video', 'running', %s, %s)",
                 (run_id, json.dumps({"seconds": spec["seconds"], "attempt": attempt}),
                  json.dumps({"job_id": out["job_id"], "attempt": attempt})))
    return "VIDEO_GENERATING"


def advance_video(ctx: Ctx, run_id: int) -> str:
    """Dipanggil worker tiap tick untuk run VIDEO_GENERATING: poll → simpan → compose → approval akhir."""
    from . import video_compose
    conn = ctx.conn
    cid = conn.execute("SELECT ref_id FROM pipeline_runs WHERE id = %s", (run_id,)).fetchone()[0]
    step = conn.execute("SELECT id, output_json FROM run_steps WHERE run_id = %s AND agent_role = 'video' "
                        "AND status = 'running' ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    if step is None:   # belum pernah submit (mis. lanjutan dari BLOCKED_BUDGET)
        return resume_run(ctx, run_id)
    sid, info = step
    try:
        out = ctx.llm.video_poll(int(info["job_id"]))
    except LLMUnavailable:
        return "VIDEO_GENERATING"    # cost-gateway/provider sibuk: coba lagi tick berikutnya
    except LLMError as e:
        out = {"status": "FAILED", "error": str(e)[:200]}
    if out.get("status") in ("RUNNING", "SUBMITTED"):
        return "VIDEO_GENERATING"
    if out.get("status") != "SUCCEEDED":
        conn.execute("UPDATE run_steps SET status = 'failed', error = %s, finished_at = now() WHERE id = %s",
                     (str(out.get("error") or out.get("status"))[:500], sid))
        try:
            return resume_run(ctx, run_id)   # VIDEO_GENERATING → submit ulang (maks VIDEO_ATTEMPTS)
        except LLMError as e:
            _set_status(conn, run_id, cid, "FAILED", finished_at=_now(conn))
            _notify(ctx, {"kind": "content_failed", "audience": "admin", "run_id": run_id, "content_id": cid,
                          "reason": str(e)[:200], "issues": [str(out.get("error") or "")[:200]]})
            return "FAILED"
    raw = _video_bytes(out)
    try:
        final, note = video_compose.compose(raw)
    except video_compose.ComposeError as e:
        conn.execute("UPDATE run_steps SET status = 'failed', error = %s, finished_at = now() WHERE id = %s",
                     (str(e)[:500], sid))
        _set_status(conn, run_id, cid, "FAILED", finished_at=_now(conn))
        _notify(ctx, {"kind": "content_failed", "audience": "admin", "run_id": run_id, "content_id": cid,
                      "reason": f"compose video gagal: {str(e)[:150]}", "issues": []})
        return "FAILED"
    if ctx.media is None:
        from app.core.media import media_store_from_env
        ctx.media = media_store_from_env()
    _set_status(conn, run_id, cid, "COMPOSING", blocked_step=None)
    key = ctx.media.put_bytes(final)
    conn.execute("UPDATE media_jobs SET result_keys = %s WHERE id = %s", ([key], int(info["job_id"])))
    conn.execute("UPDATE run_steps SET status = 'done', output_json = output_json || %s, finished_at = now() "
                 "WHERE id = %s", (json.dumps({"key": key, "compose": note}), sid))
    conn.execute("UPDATE content_items SET video_asset_id = %s WHERE id = %s", (key, cid))
    caption, tags = conn.execute("SELECT caption, hashtags FROM content_items WHERE id = %s", (cid,)).fetchone()
    return _await_approval(ctx, run_id, cid, "reel", caption or "", list(tags or []), [key], ["video_ai"])


def _video_bytes(out: dict) -> bytes:
    if out.get("video_b64"):
        return base64.b64decode(out["video_b64"])
    url = out.get("video_url")
    if not url:
        raise LLMError("video selesai tanpa file/URL")
    import httpx
    r = httpx.get(url, timeout=300, follow_redirects=True)   # URL provider kedaluwarsa 24 jam → salin segera
    r.raise_for_status()
    return r.content


IMAGE_SIZE = "1080x1350"   # feed portrait 4:5


def _generate_image(ctx: Ctx, run_id: int, cid: int, fmt: str, caption: str, tags: list[str], draft: dict,
                    flags: list[str]) -> str:
    """IMAGE_GENERATING (MEDIA_ARCHITECTURE §5): gambar AI lewat cost-gateway → storage → approval.
    Prompt yang sama dengan gambar yang sudah jadi untuk konten ini (mis. revisi caption saja) → dipakai ulang,
    tidak bayar dua kali. Budget habis → BudgetBlocked (dilanjutkan dari langkah ini)."""
    import hashlib
    conn = ctx.conn
    prompt = str(draft.get("image_prompt", "")).strip()
    if not prompt:
        raise LLMError("image_prompt kosong")
    reuse = conn.execute(
        "SELECT result_keys FROM media_jobs WHERE content_id = %s AND kind = 'image' AND status = 'SUCCEEDED' "
        "AND prompt_hash = %s AND cardinality(result_keys) > 0 ORDER BY id DESC LIMIT 1",
        (cid, hashlib.sha256(prompt.encode()).hexdigest())).fetchone()
    if reuse:
        keys = list(reuse[0])
    else:
        _set_status(conn, run_id, cid, "IMAGE_GENERATING", blocked_step=None)
        try:
            out = ctx.llm.image(prompt, size=IMAGE_SIZE, content_id=cid, run_id=run_id)
        except LLMUnavailable:
            time.sleep(RETRY_UNAVAILABLE_S)
            out = ctx.llm.image(prompt, size=IMAGE_SIZE, content_id=cid, run_id=run_id)
        if ctx.media is None:
            from app.core.media import media_store_from_env
            ctx.media = media_store_from_env()
        keys = [ctx.media.put_bytes(base64.b64decode(b)) for b in out.get("images_b64") or []]
        if not keys:
            raise LLMError("generator gambar tidak mengembalikan gambar")
        conn.execute("UPDATE media_jobs SET result_keys = %s WHERE id = %s", (keys, out["job_id"]))
    return _await_approval(ctx, run_id, cid, fmt, caption, tags, keys, list(flags) + ["gambar_ai"])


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


