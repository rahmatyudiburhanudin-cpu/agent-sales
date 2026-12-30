"""Publish feed/carousel ke Instagram (ARCHITECTURE.md §4.4) — dijalankan ig-gateway sebagai iggw_role.

Idempoten & aman dari dobel:
1. Write-ahead: publish_jobs dibuat DULU (UNIQUE approval_id → approval yang sama tidak pernah dieksekusi dua kali;
   trigger DB menolak approval yang bukan APPROVED / kedaluwarsa / dianonimkan).
2. Pemeriksaan (gagal → job FAILED dengan kode jelas, tidak diposting):
   HASH_MISMATCH (payload ≠ payload_hash), KNOWLEDGE_STALE (knowledge_version < material terakhir),
   ASSET_MISMATCH (isi file ≠ hash di key), NO_IG_ACCOUNT, TOKEN_INVALID, NO_PUBLIC_MEDIA.
3. Kuota publish 24 jam → QUOTA_WAIT (bukan gagal).
4. Container dibuat dengan presigned URL (≈2 jam), container_id DISIMPAN, lalu status dicek; FINISHED → media_publish.
   Saat dilanjutkan (mis. setelah timeout), status container dicek dulu: PUBLISHED → selesai tanpa publish ulang;
   ERROR/EXPIRED → container dibuat ulang.
Hanya isi approvals.payload_json yang dikirim — tidak pernah teks dari tabel lain.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

import httpx
import psycopg
from ara_common import verify_payload_hash

from .graph import GraphClient, GraphError
from .instagram_oauth import graph_host
from .tokens import TokenUnavailable, get_token

MAX_ATTEMPTS = 5
PRESIGN_S = 7200
TERMINAL = ("PUBLISHED", "FAILED", "SENT", "SEND_UNKNOWN", "DELETED")
REPLY_ACTIONS = ("send_dm", "reply_comment", "private_reply")


def _job(conn: psycopg.Connection, approval_id: int, action: str) -> tuple:
    """(id, send_state, container_id, ig_object_id, attempts, baru_dibuat)."""
    row = conn.execute("SELECT id, send_state, container_id, ig_object_id, attempts FROM publish_jobs "
                       "WHERE approval_id = %s", (approval_id,)).fetchone()
    if row is not None:
        return (*row, False)
    created = conn.execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s, %s) ON CONFLICT (approval_id) "
                           "DO NOTHING RETURNING id", (approval_id, action)).fetchone()
    row = conn.execute("SELECT id, send_state, container_id, ig_object_id, attempts FROM publish_jobs "
                       "WHERE approval_id = %s", (approval_id,)).fetchone()
    return (*row, created is not None)


def _set(conn: psycopg.Connection, job_id: int, **cols: Any) -> None:
    sets = ", ".join(f"{k} = %({k})s" for k in cols)
    conn.execute(f"UPDATE publish_jobs SET {sets} WHERE id = %(id)s", {**cols, "id": job_id})


def _fail(conn: psycopg.Connection, job_id: int, code: str, detail: str = "") -> dict[str, Any]:
    _set(conn, job_id, send_state="FAILED", last_error=f"{code}: {detail}"[:300], finished_at=_now(conn))
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                 "VALUES ('ig-gateway', 'publish_failed', 'publish_job', %s, %s)", (job_id, json.dumps({"code": code})))
    return {"state": "FAILED", "error": code}


def _now(conn: psycopg.Connection):
    return conn.execute("SELECT now()").fetchone()[0]


def publish_approval(conn: psycopg.Connection, approval_id: int, *, media: Any, hmac_key: bytes,
                     graph_factory: Callable[..., GraphClient] = GraphClient) -> dict[str, Any]:
    row = conn.execute("SELECT payload_json, payload_hash, knowledge_version FROM approvals WHERE id = %s",
                       (approval_id,)).fetchone()
    if row is None:
        return {"state": "FAILED", "error": "NOT_FOUND"}
    payload, h, kv = row
    try:
        job_id, state, container_id, ig_id, attempts, created = _job(conn, approval_id, payload.get("action", ""))
    except psycopg.Error as e:  # trigger: bukan APPROVED / kedaluwarsa / dianonimkan / action beda
        return {"state": "REJECTED", "error": str(e).splitlines()[0][:120]}
    if state in TERMINAL:
        return {"state": state, "ig_media_id": ig_id}
    if payload.get("action") in REPLY_ACTIONS:
        return _send_reply(conn, job_id, payload, h, kv, created=created, hmac_key=hmac_key, graph_factory=graph_factory)
    if payload.get("action") == "delete_media":
        return _delete_media(conn, job_id, payload, h, attempts, hmac_key=hmac_key, graph_factory=graph_factory)
    if payload.get("action") != "publish_post":
        return _fail(conn, job_id, "UNSUPPORTED_ACTION")

    # ---------------------------------------------------------------- pemeriksaan sebelum menyentuh Instagram
    if not verify_payload_hash(payload, h, hmac_key):
        return _fail(conn, job_id, "HASH_MISMATCH", "isi approval berubah setelah disetujui")
    last_material = conn.execute("SELECT max(version) FROM knowledge_versions WHERE change_class = 'material'"
                                 ).fetchone()[0]
    if last_material is not None and (kv or 0) < last_material:
        return _fail(conn, job_id, "KNOWLEDGE_STALE", f"versi {kv} < material {last_material}")
    acc = conn.execute("SELECT id, login_path FROM ig_accounts WHERE ig_user_id = %s AND active",
                       (payload.get("ig_account_id"),)).fetchone()
    if acc is None:
        return _fail(conn, job_id, "NO_IG_ACCOUNT", "akun IG pada payload tidak terdaftar/aktif")
    keys = list(payload.get("asset_keys") or [])
    if not keys:
        return _fail(conn, job_id, "NO_IMAGE", "feed Instagram wajib minimal 1 gambar")
    if conn.execute("SELECT 1 FROM media_jobs WHERE provider = 'fake' AND result_keys && %s::text[] LIMIT 1",
                    (keys,)).fetchone():   # aset dari provider palsu (uji tanpa token) tidak pernah terbit
        return _fail(conn, job_id, "FAKE_ASSET", "gambar/video hasil provider uji (MEDIA_PROVIDER=fake)")
    if not hasattr(media, "presign_get"):
        return _fail(conn, job_id, "NO_PUBLIC_MEDIA", "storage tidak bisa membuat URL untuk diunduh Instagram")
    for k in keys:
        if hashlib.sha256(media.get_bytes(k)).hexdigest() != k.split("/")[-1].split(".")[0]:
            return _fail(conn, job_id, "ASSET_MISMATCH", k)
    try:
        graph = graph_factory(get_token(conn, acc[0]), host=graph_host(acc[1]))
    except TokenUnavailable as e:
        return _fail(conn, job_id, "TOKEN_INVALID", str(e))
    ig_user, caption = payload["ig_account_id"], payload.get("text") or ""

    try:
        # ------------------------------------------------------------ lanjutkan container yang sudah ada
        if container_id:
            status = graph.container_status(container_id)
            if status == "PUBLISHED":  # publish sebelumnya ternyata sukses (mis. timeout saat menunggu jawaban)
                _set(conn, job_id, send_state="PUBLISHED", finished_at=_now(conn), last_error="published (id dari retry)")
                return {"state": "PUBLISHED", "ig_media_id": ig_id}
            if status in ("ERROR", "EXPIRED"):
                container_id = None
                _set(conn, job_id, container_id=None, send_state="PENDING_SEND", last_error=f"container {status}")
        # ------------------------------------------------------------ kuota & container baru
        if not container_id:
            used, total = graph.publishing_quota(ig_user)
            if used >= total:
                _set(conn, job_id, send_state="QUOTA_WAIT", last_error=f"kuota {used}/{total}")
                return {"state": "QUOTA_WAIT"}
            urls = [media.presign_get(k, PRESIGN_S) for k in keys]
            if payload.get("format") == "reel":
                if len(keys) != 1 or not keys[0].endswith(".mp4"):
                    return _fail(conn, job_id, "BAD_REEL", "Reels butuh tepat satu file MP4")
                container_id = graph.create_reel_container(ig_user, urls[0], caption)
            elif len(urls) == 1:
                container_id = graph.create_image_container(ig_user, urls[0], caption)
            else:
                children = [graph.create_image_container(ig_user, u, None, carousel_item=True) for u in urls[:10]]
                container_id = graph.create_carousel_container(ig_user, children, caption)
            _set(conn, job_id, container_id=container_id, send_state="CONTAINER_CREATED", attempts=attempts + 1)
            status = graph.container_status(container_id)
        if status in ("IN_PROGRESS", ""):
            return {"state": "CONTAINER_CREATED", "container_id": container_id}
        if status != "FINISHED" and status != "PUBLISHED":
            _set(conn, job_id, container_id=None, send_state="PENDING_SEND", last_error=f"container {status}")
            return {"state": "PENDING_SEND"}
        media_id = graph.publish(ig_user, container_id)
        _set(conn, job_id, send_state="PUBLISHED", ig_object_id=media_id, finished_at=_now(conn), last_error=None)
        conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                     "VALUES ('ig-gateway', 'published', 'publish_job', %s, %s)",
                     (job_id, json.dumps({"payload_hash": h, "ig_media_id": media_id})))
        return {"state": "PUBLISHED", "ig_media_id": media_id}
    except GraphError as e:
        if e.token_invalid:
            return _fail(conn, job_id, "TOKEN_INVALID", str(e))
        attempts += 1
        if attempts >= MAX_ATTEMPTS:
            return _fail(conn, job_id, "GRAPH_ERROR", str(e))
        _set(conn, job_id, attempts=attempts, last_error=str(e)[:300])
        return {"state": "RETRY", "error": str(e)[:120]}
    except httpx.HTTPError as e:  # timeout/jaringan: TIDAK publish ulang buta — langkah berikut cek status container
        _set(conn, job_id, attempts=attempts + 1, last_error=f"network {type(e).__name__}")
        return {"state": "RETRY", "error": type(e).__name__}


def _delete_media(conn: psycopg.Connection, job_id: int, payload: dict, h: str, attempts: int, *, hmac_key: bytes,
                  graph_factory: Callable[..., GraphClient]) -> dict[str, Any]:
    """Hapus postingan buatan sistem (approval action delete_media). Hanya media_id dari payload yang di-hash.
    Error code 100 TIDAK dianggap sukses (bisa berarti izin instagram_manage_contents belum ada) → FAILED, dicek manusia."""
    if not verify_payload_hash(payload, h, hmac_key):
        return _fail(conn, job_id, "HASH_MISMATCH", "isi approval berubah setelah disetujui")
    media_id = str(payload.get("ig_media_id") or "").strip()
    if not media_id.isdigit():
        return _fail(conn, job_id, "NO_TARGET", "ig_media_id tidak valid")
    acc = conn.execute("SELECT id, login_path FROM ig_accounts WHERE ig_user_id = %s AND active",
                       (payload.get("ig_account_id"),)).fetchone()
    if acc is None:
        return _fail(conn, job_id, "NO_IG_ACCOUNT", "akun IG pada payload tidak terdaftar/aktif")
    try:
        graph = graph_factory(get_token(conn, acc[0]), host=graph_host(acc[1]))
    except TokenUnavailable as e:
        return _fail(conn, job_id, "TOKEN_INVALID", str(e))
    try:
        graph.delete_media(media_id)
    except GraphError as e:
        if e.token_invalid:
            return _fail(conn, job_id, "TOKEN_INVALID", str(e))
        if e.code == 100:
            return _fail(conn, job_id, "NOT_DELETED", "media tidak ditemukan atau izin instagram_manage_contents "
                                                     f"belum diberikan ({e})")
        attempts += 1
        if attempts >= MAX_ATTEMPTS:
            return _fail(conn, job_id, "GRAPH_ERROR", str(e))
        _set(conn, job_id, attempts=attempts, last_error=str(e)[:300])
        return {"state": "RETRY", "error": str(e)[:120]}
    except httpx.HTTPError as e:
        _set(conn, job_id, attempts=attempts + 1, last_error=f"network {type(e).__name__}")
        return {"state": "RETRY", "error": type(e).__name__}
    _set(conn, job_id, send_state="DELETED", ig_object_id=media_id, finished_at=_now(conn), last_error=None,
         attempts=attempts + 1)
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                 "VALUES ('ig-gateway', 'media_deleted', 'publish_job', %s, %s)",
                 (job_id, json.dumps({"payload_hash": h, "ig_media_id": media_id})))
    return {"state": "DELETED", "ig_media_id": media_id}


def _send_reply(conn: psycopg.Connection, job_id: int, payload: dict, h: str, kv: int | None, *, created: bool,
                hmac_key: bytes, graph_factory: Callable[..., GraphClient]) -> dict[str, Any]:
    """Kirim DM / balas komentar (§4.4). Tidak ada idempotency di API Meta → TIDAK PERNAH dikirim ulang otomatis:
    job yang sudah ada (percobaan sebelumnya terputus) → SEND_UNKNOWN untuk dicek manusia."""
    if not created:
        _set(conn, job_id, send_state="SEND_UNKNOWN", finished_at=_now(conn),
             last_error="percobaan kirim sebelumnya terputus; cek manual di Instagram (tidak dikirim ulang)")
        return {"state": "SEND_UNKNOWN"}
    if not verify_payload_hash(payload, h, hmac_key):
        return _fail(conn, job_id, "HASH_MISMATCH", "isi approval berubah setelah disetujui")
    acc = conn.execute("SELECT id, login_path FROM ig_accounts WHERE ig_user_id = %s AND active",
                       (payload.get("ig_account_id"),)).fetchone()
    if acc is None:
        return _fail(conn, job_id, "NO_IG_ACCOUNT", "akun IG pada payload tidak terdaftar/aktif")
    text, target = (payload.get("text") or "").strip(), payload.get("target") or {}
    if not text:
        return _fail(conn, job_id, "EMPTY_TEXT")
    try:
        graph = graph_factory(get_token(conn, acc[0]), host=graph_host(acc[1]))
    except TokenUnavailable as e:
        return _fail(conn, job_id, "TOKEN_INVALID", str(e))
    try:
        if payload["action"] == "send_dm":
            if not target.get("recipient_id"):
                return _fail(conn, job_id, "NO_TARGET")
            msg_id = graph.send_dm(payload["ig_account_id"], str(target["recipient_id"]), text)
        elif payload["action"] == "private_reply":
            if not target.get("comment_id"):
                return _fail(conn, job_id, "NO_TARGET")
            msg_id = graph.private_reply(payload["ig_account_id"], str(target["comment_id"]), text)
        else:
            if not target.get("comment_id"):
                return _fail(conn, job_id, "NO_TARGET")
            msg_id = graph.reply_comment(str(target["comment_id"]), text)
    except GraphError as e:
        return _fail(conn, job_id, "TOKEN_INVALID" if e.token_invalid else "GRAPH_ERROR", str(e))
    except httpx.HTTPError as e:  # timeout: pesan MUNGKIN sudah terkirim → jangan kirim ulang
        _set(conn, job_id, send_state="SEND_UNKNOWN", finished_at=_now(conn), last_error=f"network {type(e).__name__}")
        return {"state": "SEND_UNKNOWN"}
    _set(conn, job_id, send_state="SENT", ig_object_id=msg_id or None, finished_at=_now(conn), last_error=None,
         attempts=1)
    conn.execute("INSERT INTO audit_log (actor, action, subject_type, subject_id, hashes_json) "
                 "VALUES ('ig-gateway', 'reply_sent', 'publish_job', %s, %s)",
                 (job_id, json.dumps({"payload_hash": h, "action": payload["action"]})))
    return {"state": "SENT", "ig_message_id": msg_id}
