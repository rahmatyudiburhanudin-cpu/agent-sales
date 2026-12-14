"""Debounce lead dengan Redis sorted set (ARCHITECTURE.md §4.2).

Bukan `_job_id` arq: di arq, enqueue dengan _job_id yang sudah ada TIDAK me-reset timer.
- Setiap pesan masuk: ZADD lead_debounce <lead_id> <now + 75 dtk>. Menimpa skor = me-reset timer.
- Scheduler tiap 5–10 dtk: ambil lead dengan skor <= now lalu hapus SECARA ATOMIK (Lua),
  sehingga dua scheduler yang berjalan bersamaan tidak pernah membuat run ganda untuk lead yang sama.
"""
from __future__ import annotations

import time

KEY = "lead_debounce"
WINDOW_S = 75

# KEYS[1]=zset, ARGV[1]=now, ARGV[2]=limit → daftar member yang jatuh tempo, sudah dihapus
_POP_DUE = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[2]))
if #due > 0 then redis.call('ZREM', KEYS[1], unpack(due)) end
return due
"""


def touch(r, lead_id: int, *, now: float | None = None, window_s: int = WINDOW_S) -> float:
    """Pesan masuk untuk lead ini: (re)set timer. Kembalikan waktu jatuh tempo."""
    due = (now if now is not None else time.time()) + window_s
    r.zadd(KEY, {str(lead_id): due})
    return due


def pop_due(r, *, now: float | None = None, limit: int = 100) -> list[int]:
    """Lead yang sudah sepi ≥ window: dihapus dari ZSET dan dikembalikan (atomik)."""
    now = now if now is not None else time.time()
    members = r.eval(_POP_DUE, 1, KEY, repr(now), limit)
    return [int(m) for m in members]


def pending(r) -> dict[int, float]:
    return {int(m): s for m, s in r.zrange(KEY, 0, -1, withscores=True)}
