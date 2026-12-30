"""Konsumer stream `meta_events` (ARCHITECTURE.md §4.5, §6.5) — dijalankan worker (worker_role).

webhook-receiver hanya memverifikasi tanda tangan lalu XADD payload mentah. Di sini:
1. XREADGROUP (group `worker`), payload divalidasi skema Pydantic; tidak valid → dicatat lalu di-ACK (dibuang).
2. Validasi bisnis: akun IG dikenal & aktif, bukan pesan/komentar dari akun kita sendiri (echo).
3. Pengirim → lead (lewat lead_identities; DM dan komentar bisa beda ID → dua identitas, digabung manual bila perlu).
4. messages.ig_message_id UNIQUE → event ganda (webhook + polling) diabaikan.
5. Rate limit per pengirim (maks RATE_PER_HOUR pesan masuk/jam diproses) → di atas itu pesan tetap disimpan,
   tapi tidak memicu AI (biaya nol); notifikasi "perlu dibalas manual" sekali per jam.
6. Debounce per lead (ZSET, §4.2) → run balasan dibuat scheduler setelah percakapan sepi ±75 detik.
XACK hanya setelah event diproses; error DB → event tetap pending dan dicoba lagi.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import psycopg
from pydantic import BaseModel, ConfigDict, ValidationError

from . import debounce

log = logging.getLogger("worker.meta_events")
STREAM = "meta_events"
GROUP = "worker"
RATE_PER_HOUR = 10
MAX_TEXT = 4000


# ---------------------------------------------------------------- skema payload Meta (field yang dipakai saja)
class _M(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _Id(_M):
    id: str


class _From(_M):
    id: str
    username: str | None = None


class _Message(_M):
    mid: str
    text: str | None = None
    is_echo: bool = False
    attachments: list[dict[str, Any]] | None = None


class _Messaging(_M):
    sender: _Id
    recipient: _Id
    timestamp: int | None = None
    message: _Message | None = None  # read receipt / reaction / postback tidak punya `message`


class _CommentValue(_M):
    id: str
    text: str | None = None
    from_: _From | None = None
    media: _Id | None = None
    parent_id: str | None = None

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    @classmethod
    def parse(cls, d: dict) -> "_CommentValue":
        return cls.model_validate({**d, "from_": d.get("from")})


class _Change(_M):
    field: str
    value: dict[str, Any]


class _Entry(_M):
    id: str
    time: int | None = None
    messaging: list[_Messaging] | None = None
    changes: list[_Change] | None = None


class _Body(_M):
    object: str
    entry: list[_Entry]


@dataclass(frozen=True)
class Inbound:
    thread: str            # 'dm' | 'comment'
    account_ig_id: str     # entry.id = akun IG kita
    sender_id: str         # IGSID (DM) / id pengomentar
    username: str | None
    ig_message_id: str     # mid (DM) / comment id
    text: str
    media_id: str | None = None


def parse(body: dict) -> list[Inbound]:
    """Payload webhook → daftar pesan masuk. ValidationError bila struktur tidak sesuai."""
    b = _Body.model_validate(body)
    if b.object != "instagram":
        return []
    out: list[Inbound] = []
    for e in b.entry:
        for m in e.messaging or []:
            if m.message is None or m.message.is_echo or m.sender.id == e.id:
                continue  # bukan pesan baru dari customer (echo balasan kita, read receipt, reaction)
            text = (m.message.text or "").strip() or ("[lampiran]" if m.message.attachments else "")
            if text:
                out.append(Inbound("dm", e.id, m.sender.id, None, m.message.mid, text[:MAX_TEXT]))
        for ch in e.changes or []:
            if ch.field != "comments":
                continue
            v = _CommentValue.parse(ch.value)
            if v.from_ is None or v.from_.id == e.id or not (v.text or "").strip():
                continue  # komentar akun kita sendiri (mis. balasan kita) tidak diproses
            out.append(Inbound("comment", e.id, v.from_.id, v.from_.username, v.id, v.text.strip()[:MAX_TEXT],
                               v.media.id if v.media else None))
    return out


# ---------------------------------------------------------------- validasi bisnis + simpan
def ingest(conn: psycopg.Connection, r, ev: Inbound, *, notify=None) -> str:
    """Kembalikan: new | dup | unknown_account | rate_limited."""
    acc = conn.execute("SELECT id FROM ig_accounts WHERE ig_user_id = %s AND active", (ev.account_ig_id,)).fetchone()
    if acc is None:
        return "unknown_account"
    kind = "dm_sender" if ev.thread == "dm" else "comment_author"
    with conn.transaction():
        row = conn.execute("SELECT lead_id FROM lead_identities WHERE external_id = %s", (ev.sender_id,)).fetchone()
        if row is None:
            lead_id = conn.execute("INSERT INTO leads (ig_account_id, username) VALUES (%s, %s) RETURNING id",
                                   (acc[0], ev.username)).fetchone()[0]
            conn.execute("INSERT INTO lead_identities (lead_id, kind, external_id) VALUES (%s, %s, %s)",
                         (lead_id, kind, ev.sender_id))
        else:
            lead_id = row[0]
        mid = conn.execute(
            "INSERT INTO messages (lead_id, thread, direction, text, ig_message_id) VALUES (%s, %s, 'in', %s, %s) "
            "ON CONFLICT (ig_message_id) DO NOTHING RETURNING id", (lead_id, ev.thread, ev.text, ev.ig_message_id)
        ).fetchone()
        if mid is None:
            return "dup"
        conn.execute("UPDATE leads SET last_inbound_at = now(), stage = CASE WHEN stage IN ('NURTURING', 'LOST') "
                     "THEN 'ENGAGED' ELSE stage END WHERE id = %s", (lead_id,))
        recent = conn.execute("SELECT count(*) FROM messages WHERE lead_id = %s AND direction = 'in' "
                              "AND created_at > now() - interval '1 hour'", (lead_id,)).fetchone()[0]
    if recent > RATE_PER_HOUR:
        if notify is not None and recent == RATE_PER_HOUR + 1:  # sekali saat batas terlewati
            notify({"kind": "lead_needs_human", "audience": "approver", "lead_id": lead_id,
                    "reason": f"lebih dari {RATE_PER_HOUR} pesan dalam 1 jam (batas otomatis)"})
        return "rate_limited"
    debounce.touch(r, lead_id)
    return "new"


def record_deletion_request(conn: psycopg.Connection, body: str) -> bool:
    """Catat permintaan hapus dari callback Meta (hanya hash ID). Body rusak → dibuang (sudah divalidasi receiver)."""
    try:
        ev = json.loads(body)
        code, uid = str(ev["code"]), str(ev["user_id"])
    except (ValueError, KeyError, TypeError):
        log.warning("event data_deletion rusak, dibuang")
        return False
    if not re.fullmatch(r"[0-9a-f]{16}", code) or not uid:
        log.warning("event data_deletion tidak valid, dibuang")
        return False
    conn.execute("INSERT INTO data_deletion_requests (code, user_id_sha256) VALUES (%s, %s) "
                 "ON CONFLICT (code) DO NOTHING", (code, hashlib.sha256(uid.encode()).hexdigest()))
    return True


# ---------------------------------------------------------------- loop konsumer
def ensure_group(r) -> None:
    try:
        r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except Exception as e:  # BUSYGROUP = sudah ada
        if "BUSYGROUP" not in str(e):
            raise


def _field(fields: dict, name: str):
    v = fields.get(name.encode()) if name.encode() in fields else fields.get(name)
    return v.decode() if isinstance(v, bytes) else v


def consume(conn: psycopg.Connection, r, consumer: str, *, count: int = 50, notify=None) -> dict[str, int]:
    """Satu batch: pesan pending milik consumer ini dulu (gagal sebelumnya), lalu pesan baru. Tidak memblokir."""
    stats: dict[str, int] = {}
    for start in ("0", ">"):
        resp = r.xreadgroup(GROUP, consumer, {STREAM: start}, count=count)
        for _s, messages in resp or []:
            for msg_id, fields in messages:
                if not fields:
                    continue  # entri pending yang sudah dipangkas MAXLEN
                kind = _field(fields, "kind")
                if kind == "data_deletion":  # callback Meta → dicatat; dianonimkan oleh job retensi (app_retention)
                    res = "data_deletion" if record_deletion_request(conn, _field(fields, "body") or "") else "invalid"
                    stats[res] = stats.get(res, 0) + 1
                    r.xack(STREAM, GROUP, msg_id)
                    continue
                if kind:
                    log.info("event %s: kind=%s (dilewati konsumer pesan)", msg_id, kind)
                    stats["other"] = stats.get("other", 0) + 1
                    r.xack(STREAM, GROUP, msg_id)
                    continue
                try:
                    items = parse(json.loads(_field(fields, "body") or ""))
                except (ValueError, ValidationError) as e:
                    log.warning("event %s tidak valid, dibuang: %s", msg_id, type(e).__name__)
                    stats["invalid"] = stats.get("invalid", 0) + 1
                    r.xack(STREAM, GROUP, msg_id)
                    continue
                for ev in items:  # error DB → exception naik, event TIDAK di-ACK (dicoba lagi)
                    res = ingest(conn, r, ev, notify=notify)
                    stats[res] = stats.get(res, 0) + 1
                r.xack(STREAM, GROUP, msg_id)
    return stats
