"""Foto lampiran brief: storage berbasis hash isi, api brief + foto, album Telegram, pratinjau approval."""
import asyncio
import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.users import add_user
from app.core.media import DirMediaStore, MediaError, key_for
from app.core.notify import ListPublisher
from app.engine import worker
from app.engine.content_pipeline import make_ctx
from app.engine.llm_client import LLMReply
from app.telegram_bot.main import ApiClient
from app.telegram_bot.photos import Album, AlbumCollector, brief_text_from_caption, submit_album

JPEG = b"\xff\xd8\xff\xe0" + b"foto-satu" * 50
PNG = b"\x89PNG\r\n\x1a\n" + b"foto-dua" * 50
SVC, ADMIN = "svc", 6119971404


def test_key_is_content_hash_and_type_sniffed(tmp_path):
    k = key_for(JPEG)
    assert k.startswith("media/") and k.endswith(".jpg") and len(k) == len("media/") + 64 + 4
    assert key_for(PNG).endswith(".png")
    with pytest.raises(MediaError):
        key_for(b"<html>bukan gambar</html>")
    s = DirMediaStore(tmp_path)
    assert s.put_bytes(JPEG) == s.put_bytes(JPEG) == k                 # idempoten
    assert s.get_bytes(k) == JPEG
    with pytest.raises(MediaError):
        s.get_bytes("../../etc/passwd")                                 # key harus berbentuk hash


def test_caption_parsing():
    assert brief_text_from_caption("/brief Promosi Corevo") == "Promosi Corevo"
    assert brief_text_from_caption("/brief@ara_sales_agent_bot  Promosi") == "Promosi"
    assert brief_text_from_caption("foto saja") is None and brief_text_from_caption(None) is None


def test_album_collected_once():
    async def go():
        got = []

        async def ready(a):
            got.append(a)
        c = AlbumCollector(ready, wait_s=0.05)
        await c.add("g1", 1, 10, "f1", None)
        await c.add("g1", 1, 10, "f2", "/brief Promosi album dua foto")
        await c.add(None, 1, 10, "f3", "/brief tunggal")                # foto tunggal langsung
        await asyncio.sleep(0.15)
        return got
    got = asyncio.run(go())
    assert [a.file_ids for a in got] == [["f3"], ["f1", "f2"]]
    assert got[1].caption == "/brief Promosi album dua foto"


@pytest.fixture()
def env(seed, db, as_role, pg_cluster, monkeypatch, tmp_path):
    monkeypatch.setenv("API_SERVICE_TOKEN", SVC)
    monkeypatch.setenv("PAYLOAD_HMAC_KEY", "k")
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.delenv("MEDIA_S3_BUCKET", raising=False)
    monkeypatch.setenv("API_DATABASE_URL", f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_api")
    add_user(as_role("app_api"), name="Matt", email="m@x.id", role="admin", telegram_id=ADMIN)
    return tmp_path


def _client():
    return ApiClient("http://api", SVC, transport=httpx.ASGITransport(app=api_main.app))


def test_brief_with_photos_end_to_end(env, db, as_role):
    async def submit():
        c = _client()
        try:
            album = Album(ADMIN, ADMIN, "/brief Promosi Corevo pakai foto dashboard ini", ["a", "b", "a2"])
            files = {"a": JPEG, "b": PNG, "a2": JPEG}                    # foto kembar → disimpan sekali

            async def download(fid):
                return files[fid]
            return await submit_album(c, album, download)
        finally:
            await c.aclose()
    reply = asyncio.run(submit())
    assert "dengan 2 foto" in reply
    keys = db.execute("SELECT image_keys FROM briefs").fetchone()[0]
    assert keys == [key_for(JPEG), key_for(PNG)]
    assert (env / "media" / keys[0]).read_bytes() == JPEG

    # pipeline → approval membawa asset_keys → approver bisa mengambil pratinjau foto
    class LLM:
        q = {"analis": [{"angle": "a", "audience": "b", "key_points": ["c"], "cta": "DM"}],
             "penulis": [{"caption": "Corevo! DM kami.", "hashtags": ["#a", "#b", "#c"]}],
             "qa": [{"pass": True, "issues": []}]}

        def complete(self, role, system, user, **ids):
            if role == "analis":
                assert "Jumlah foto lampiran: 2" in user
            return LLMReply(json.dumps(self.q[role].pop(0)), 1, "0")
    pub = ListPublisher()
    worker.tick(make_ctx(as_role("app_worker"), LLM(), pub, knowledge="K", hmac_key=b"k"))
    aid = pub.events[-1]["approval_id"]
    assert db.execute("SELECT payload_json->'asset_keys' FROM approvals WHERE id=%s", (aid,)).fetchone()[0] == keys

    async def preview():
        c = _client()
        try:
            return await c.approval_images(ADMIN, aid)
        finally:
            await c.aclose()
    assert asyncio.run(preview()) == [JPEG, PNG]


def test_bad_image_and_missing_caption(env):
    async def go():
        c = _client()
        try:
            async def dl(fid):
                return b"bukan gambar"
            bad = await submit_album(c, Album(ADMIN, ADMIN, "/brief Promosi dengan foto rusak", ["x"]), dl)
            nocap = await submit_album(c, Album(ADMIN, ADMIN, None, ["x"]), dl)
            return bad, nocap
        finally:
            await c.aclose()
    bad, nocap = asyncio.run(go())
    assert "tidak didukung" in bad and "CAPTION diawali /brief" in nocap


def test_images_endpoint_requires_approver(env, db, as_role):
    add_user(as_role("app_api"), name="V", email="v@x.id", role="viewer", telegram_id=5)
    api = TestClient(api_main.app)
    r = api.get("/internal/telegram/approval/1/images", params={"telegram_user_id": 5},
                headers={"Authorization": f"Bearer {SVC}"})
    assert r.status_code == 403
    r = api.post("/internal/telegram/brief", headers={"Authorization": f"Bearer {SVC}"},
                 json={"telegram_user_id": ADMIN, "text": "brief dengan base64 rusak", "images_b64": ["@@@"]})
    assert r.status_code == 422 and r.json()["detail"]["error"] == "BAD_IMAGE"
    assert base64  # (dipakai di atas lewat submit_album)
