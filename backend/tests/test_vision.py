"""Dua mode brief bergambar: /brief (tempel) vs /briefbaca (AI membaca foto) + estimasi token gambar."""
import json
from decimal import Decimal

import pytest

from app.core.media import DirMediaStore
from app.core.notify import ListPublisher
from app.cost_gateway.llm import IMAGE_TOKENS_EST, estimate_input_tokens
from app.engine.content_pipeline import make_ctx, resume_run, start_run
from app.engine.llm_client import LLMReply
from app.telegram_bot.photos import parse_caption

JPEG = b"\xff\xd8\xff\xe0" + b"dashboard" * 40
A = {"angle": "a", "audience": "b", "key_points": ["c"], "cta": "DM"}
D = {"caption": "Dashboard absensi Corevo di laptop. DM kami!", "hashtags": ["#a", "#b", "#c"]}
OK = {"pass": True, "issues": []}
SEEN = {"foto": [{"isi": "laptop menampilkan dashboard absensi", "teks_terbaca": "Corevo", "cocok_untuk": "HR"}],
        "ringkasan": "dashboard HR Corevo", "sensitif": False, "alasan_sensitif": ""}


class FakeLLM:
    def __init__(self, **q):
        self.q = {k: list(v) for k, v in q.items()}
        self.calls = []

    def complete(self, role, system, user, **kw):
        self.calls.append((role, user, kw.get("images")))
        return LLMReply(json.dumps(self.q[role].pop(0)), 1, "0")


def test_parse_caption_modes():
    assert parse_caption("/brief Promosi Corevo") == ("Promosi Corevo", False)
    assert parse_caption("/briefbaca Promosi Corevo") == ("Promosi Corevo", True)
    assert parse_caption("/BriefBaca@ara_sales_agent_bot x") == ("x", True)
    assert parse_caption("halo") is None


def test_image_tokens_estimated_not_base64_chars():
    msg = [{"role": "user", "content": [{"type": "text", "text": "a" * 300},
                                        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + "A" * 500_000}}]}]
    est = estimate_input_tokens("", msg, Decimal("3"))
    assert est == 110 + IMAGE_TOKENS_EST                 # 300/3×1,1 + 1 gambar; base64 500rb karakter tidak dihitung


@pytest.fixture()
def brief_with_photo(seed, db, tmp_path):
    store = DirMediaStore(tmp_path)
    key = store.put_bytes(JPEG)

    def make(read: bool) -> int:
        return db.execute("INSERT INTO briefs (brand_id, goal, image_keys, read_images, source) VALUES "
                          "(%s, 'promosi corevo', %s, %s, 'telegram') RETURNING id",
                          (seed["brand"], [key], read)).fetchone()[0]
    return make, store


def test_briefbaca_runs_vision_and_feeds_description(brief_with_photo, as_role):
    make, store = brief_with_photo
    conn = as_role("app_worker")
    rid, cid = start_run(conn, make(True))
    llm = FakeLLM(pembaca_foto=[SEEN], analis=[A], penulis=[D], qa=[OK])
    assert resume_run(make_ctx(conn, llm, ListPublisher(), knowledge="K", hmac_key=b"k", media=store), rid) == \
        "AWAITING_APPROVAL"
    role, user, images = llm.calls[0]
    assert role == "pembaca_foto" and images == [JPEG]                                   # foto asli dikirim
    assert "laptop menampilkan dashboard absensi" in llm.calls[1][1]                     # deskripsi ke Analis
    assert "DESKRIPSI FOTO" in llm.calls[2][1] and "DESKRIPSI FOTO" in llm.calls[3][1]  # Penulis & QA


def test_brief_tempel_does_not_call_vision(brief_with_photo, as_role):
    make, store = brief_with_photo
    conn = as_role("app_worker")
    rid, _ = start_run(conn, make(False))
    llm = FakeLLM(analis=[A], penulis=[D], qa=[OK])
    resume_run(make_ctx(conn, llm, None, knowledge="K", hmac_key=b"k", media=store), rid)
    assert [c[0] for c in llm.calls] == ["analis", "penulis", "qa"] and all(c[2] is None for c in llm.calls)


def test_sensitive_photo_stops_pipeline(brief_with_photo, as_role, db):
    make, store = brief_with_photo
    conn = as_role("app_worker")
    rid, cid = start_run(conn, make(True))
    pub = ListPublisher()
    llm = FakeLLM(pembaca_foto=[dict(SEEN, sensitif=True, alasan_sensitif="terlihat KTP")])
    assert resume_run(make_ctx(conn, llm, pub, knowledge="K", hmac_key=b"k", media=store), rid) == "FAILED"
    assert pub.events[0]["kind"] == "content_failed" and "sensitif" in pub.events[0]["reason"]
    assert db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0


def test_names_from_photo_never_reach_caption(brief_with_photo, as_role):
    make, store = brief_with_photo
    conn = as_role("app_worker")
    rid, _ = start_run(conn, make(True))
    seen = dict(SEEN, nama_terlihat=["Rahmat Yudi Burhanuddin"])
    leaky = dict(D, caption="Clock in langsung dari ponsel, seperti Rahmat Yudi B. pagi ini. DM kami!")
    llm = FakeLLM(pembaca_foto=[seen], analis=[A], penulis=[leaky, D], qa=[OK, OK])
    assert resume_run(make_ctx(conn, llm, None, knowledge="K", hmac_key=b"k", media=store), rid) == "AWAITING_APPROVAL"
    assert "Rahmat" not in llm.calls[2][1]                                  # nama tidak diteruskan ke Penulis
    assert "nama orang dari foto" in llm.calls[4][1]                        # QA lolos, tapi cek kode memaksa tulis ulang


def test_photo_risk_flags_shown_to_approver(brief_with_photo, as_role, db):
    from app.telegram_bot.approval import approval_message
    make, store = brief_with_photo
    conn = as_role("app_worker")
    rid, _ = start_run(conn, make(True))
    seen = dict(SEEN, nama_terlihat=["Budi Santoso"], data_internal_terlihat=True)
    llm = FakeLLM(pembaca_foto=[seen], analis=[A], penulis=[D], qa=[OK])
    resume_run(make_ctx(conn, llm, None, knowledge="K", hmac_key=b"k", media=store), rid)
    flags = db.execute("SELECT risk_flags FROM approvals").fetchone()[0]
    assert flags == ["foto_nama_terlihat", "foto_data_internal"]
    text, _ = approval_message({"id": 1, "subject_id": 2, "status": "PENDING", "hash_prefix": "0" * 16,
                                "expires_at": "2026-12-21T09:27:00+00:00", "payload": {"text": "x"},
                                "risk_flags": flags})
    assert "NAMA ORANG" in text and "DATA INTERNAL" in text
