"""Perilaku debounce ZSET (§4.2) — diverifikasi di Fase 0.

Default memakai fakeredis (Lua). Set ARA_TEST_REDIS_URL (mis. redis://localhost:6379/15) untuk menjalankan
tes yang sama + tes konkurensi terhadap Redis sungguhan.
"""
import os
import threading

import fakeredis
import pytest
import redis

from app.engine.debounce import KEY, WINDOW_S, pending, pop_due, touch

REAL = os.environ.get("ARA_TEST_REDIS_URL")


@pytest.fixture(params=["fake"] + (["real"] if REAL else []))
def r(request):
    if request.param == "fake":
        yield fakeredis.FakeRedis()
        return
    client = redis.Redis.from_url(REAL)
    client.delete(KEY)
    yield client
    client.delete(KEY)


def test_burst_of_messages_becomes_one_run(r):
    # "halo" (t=0), "kak" (t=20), "mau tanya harga" (t=50) → satu run di t=50+75
    for t in (0, 20, 50):
        touch(r, 7, now=1000 + t)
    assert pop_due(r, now=1000 + 50 + WINDOW_S - 1) == []      # timer di-reset pesan terakhir
    assert pop_due(r, now=1000 + 50 + WINDOW_S) == [7]
    assert pop_due(r, now=1000 + 999) == []                     # sudah diambil, tidak ganda


def test_new_message_resets_timer_not_keeps_first(r):
    touch(r, 1, now=0)
    touch(r, 1, now=60)
    assert pending(r) == {1: 60 + WINDOW_S}                     # skor ditimpa, bukan ditambah member baru


def test_only_due_leads_are_popped(r):
    touch(r, 1, now=0)
    touch(r, 2, now=30)
    touch(r, 3, now=100)
    assert sorted(pop_due(r, now=30 + WINDOW_S)) == [1, 2]
    assert pending(r) == {3: 100 + WINDOW_S}


def test_limit_leaves_rest_for_next_tick(r):
    for lead in range(1, 6):
        touch(r, lead, now=0)
    assert len(pop_due(r, now=WINDOW_S, limit=2)) == 2
    assert len(pop_due(r, now=WINDOW_S, limit=10)) == 3


def test_message_after_pop_starts_new_window(r):
    touch(r, 9, now=0)
    assert pop_due(r, now=WINDOW_S) == [9]
    touch(r, 9, now=WINDOW_S + 5)                               # customer menulis lagi saat run berjalan
    assert pop_due(r, now=WINDOW_S + 5 + WINDOW_S) == [9]       # run berikutnya (snapshot → SUPERSEDED)


@pytest.mark.skipif(not REAL, reason="butuh ARA_TEST_REDIS_URL (Redis sungguhan)")
def test_concurrent_schedulers_never_double_pop():
    client = redis.Redis.from_url(REAL)
    client.delete(KEY)
    for lead in range(500):
        touch(client, lead, now=0)
    got: list[int] = []
    lock = threading.Lock()

    def scheduler():
        c = redis.Redis.from_url(REAL)
        while True:
            batch = pop_due(c, now=WINDOW_S, limit=7)
            if not batch:
                return
            with lock:
                got.extend(batch)

    threads = [threading.Thread(target=scheduler) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    client.delete(KEY)
    assert sorted(got) == list(range(500))                     # tiap lead tepat sekali
