"""Pengingat approval sisa < 2 jam (ARCHITECTURE §7): worker → notifikasi sekali; bot melewati yang sudah diputuskan."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import fakeredis
from ara_common import payload_hash

from app.core.notify import STREAM, ListPublisher
from app.engine import worker
from app.engine.content_pipeline import make_ctx
from app.telegram_bot.notifications import ensure_group, format_notification, process_batch, reminder_prefix


def _approval(db, hours: float, status="PENDING", subject="content"):
    payload = {"action": "publish", "text": "x", "asset_keys": []}
    return db.execute(
        "INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, status, expires_at) "
        f"VALUES (%s, 1, %s, %s, %s, now() + interval '{hours} hours') RETURNING id",
        (subject, json.dumps(payload), payload_hash(payload, b"k"), status)).fetchone()[0]


def test_reminder_sent_once_for_pending_within_two_hours(db, as_role):
    soon = _approval(db, 1.5)
    _approval(db, 5)                          # masih lama
    _approval(db, -1)                         # sudah lewat
    _approval(db, 1, subject="template")      # bukan jenis yang diingatkan
    pub = ListPublisher()
    ctx = make_ctx(as_role("app_worker"), None, pub, knowledge="K", hmac_key=b"k")
    assert worker.approval_reminders(ctx) == [soon]
    assert worker.approval_reminders(ctx) == []                                   # tidak dobel
    ev = pub.events[0]
    assert ev["kind"] == "approval_reminder" and ev["audience"] == "approver" and ev["approval_id"] == soon
    assert "PENGINGAT" in format_notification(ev)


def test_reminder_prefix_text():
    now = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)
    assert "45 menit lagi" in reminder_prefix((now + timedelta(minutes=45)).isoformat(), now)
    assert "1 jam 30 menit lagi" in reminder_prefix((now + timedelta(minutes=90)).isoformat(), now)


def test_bot_skips_reminder_when_render_says_decided():
    async def go():
        r = fakeredis.aioredis.FakeRedis()
        await ensure_group(r)
        await r.xadd(STREAM, {"data": json.dumps({"kind": "approval_reminder", "audience": "approver",
                                                  "approval_id": 7, "subject_type": "content",
                                                  "expires_at": "2027-01-01T10:00:00+00:00"})})
        sent = []

        async def recipients(aud):
            return [11]

        async def send(chat, text, rows=None):
            sent.append(text)

        async def render(ev, chat):
            return False                      # approval sudah diputuskan di dashboard
        acked = await process_batch(r, "c1", recipients, send, render=render, pending=False, block_ms=10)
        return acked, sent

    acked, sent = asyncio.run(go())
    assert acked == 1 and sent == []
