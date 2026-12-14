"""/privacy, /data-deletion (api) + callback penghapusan data Meta (webhook-receiver) + penyaring path publik."""
import base64
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
import app.webhook_receiver.main as wr

SECRET = "test-app-secret"


@pytest.fixture()
def api(monkeypatch):
    monkeypatch.setenv("PRIVACY_CONTACT_EMAIL", "privacy@contoh.id")
    monkeypatch.setenv("API_SERVICE_TOKEN", "t")
    return TestClient(api_main.app)


PUBLIC = {"host": "agentsales.contoh.id", "x-forwarded-for": "1.2.3.4"}


def test_privacy_page_has_required_sections(api):
    r = api.get("/privacy", headers=PUBLIC)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    t = r.text
    for must in ["Data yang kami simpan", "Tujuan", "Anthropic", "Amerika Serikat", "luar Indonesia",
                 "Masa penyimpanan", "12 bulan", "hapus data saya", "privacy@contoh.id", "disetujui oleh staf"]:
        assert must in t, must
    assert "DeepSeek" in t and "tidak pernah menerima data Anda" in t


def test_default_company_contact(monkeypatch):
    for k in ("PRIVACY_CONTACT_EMAIL", "LEGAL_ENTITY_NAME", "CONTACT_PHONE", "CONTACT_ADDRESS"):
        monkeypatch.delenv(k, raising=False)
    t = TestClient(api_main.app).get("/privacy").text
    for must in ["PT Aratech Nusantara Indonesia", "office@aratechnology.id", "(021) 75999999",
                 "The Plaza Office Tower 41st Floor", "10350"]:
        assert must in t, must
    monkeypatch.setenv("PRIVACY_CONTACT_EMAIL", "")
    assert "(email kontak belum diisi)" in TestClient(api_main.app).get("/privacy").text


def test_oauth_redirect_page_only_shows_code(api):
    r = api.get("/oauth/ig", params={"code": "AQB<x>123#_", "state": "s"}, headers=PUBLIC)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert "AQB&lt;x&gt;123" in r.text and "#_" not in r.text and "<x>" not in r.text
    err = api.get("/oauth/ig", params={"error_description": "User denied"}, headers=PUBLIC).text
    assert "gagal" in err and "User denied" in err


def test_data_deletion_page_and_status_code(api):
    assert "Instruksi Penghapusan Data" in api.get("/data-deletion", headers=PUBLIC).text
    ok = api.get("/data-deletion", params={"code": "0123456789abcdef"}, headers=PUBLIC).text
    assert "0123456789abcdef" in ok and "sudah kami terima" in ok
    bad = api.get("/data-deletion", params={"code": "<script>x</script>"}, headers=PUBLIC).text
    assert "<script>x" not in bad and "tidak dikenali" in bad


def test_internal_endpoints_hidden_from_public(api):
    # dari internet (lewat edge/proxy): endpoint internal 404 walau token benar
    r = api.get("/internal/telegram/me", params={"telegram_user_id": 1},
                headers=dict(PUBLIC, authorization="Bearer t"))
    assert r.status_code == 404
    spoof = api.get("/internal/telegram/me", params={"telegram_user_id": 1},
                    headers={"host": "api.railway.internal", "x-forwarded-for": "1.2.3.4",
                             "authorization": "Bearer t"})
    assert spoof.status_code == 404
    assert api.get("/health", headers=PUBLIC).status_code == 200
    # dari jaringan privat: lolos penyaring (lalu dicek token)
    assert api.get("/internal/telegram/me", params={"telegram_user_id": 1},
                   headers={"host": "api.railway.internal:8000"}).status_code == 401


# ------------------------------------------------------------------ callback Meta (webhook-receiver)
class FakeRedis:
    def __init__(self):
        self.added = []

    def xadd(self, stream, fields, **kw):
        self.added.append((stream, fields))


def _signed(payload: dict, secret: str = SECRET) -> str:
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    p = b64(json.dumps(payload).encode())
    sig = hmac.new(secret.encode(), p.encode(), hashlib.sha256).digest()
    return f"{b64(sig)}.{p}"


@pytest.fixture()
def hook(monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", SECRET)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://agentsales.contoh.id/")
    fake = FakeRedis()
    monkeypatch.setattr(wr, "_redis", fake)
    return TestClient(wr.app), fake


def test_meta_deletion_callback(hook):
    c, fake = hook
    sr = _signed({"algorithm": "HMAC-SHA256", "user_id": "1784140001", "issued_at": 1})
    r = c.post("/webhooks/meta/data-deletion", content=f"signed_request={sr}",
               headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
    code = r.json()["confirmation_code"]
    assert len(code) == 16 and r.json()["url"] == f"https://agentsales.contoh.id/data-deletion?code={code}"
    stream, fields = fake.added[0]
    assert stream == "meta_events" and fields["kind"] == "data_deletion"
    assert json.loads(fields["body"]) == {"kind": "data_deletion", "user_id": "1784140001", "code": code}


@pytest.mark.parametrize("sr", [
    _signed({"algorithm": "HMAC-SHA256", "user_id": "1"}, secret="salah"),
    _signed({"algorithm": "none", "user_id": "1"}),
    _signed({"algorithm": "HMAC-SHA256"}),
    "bukan.format", "",
])
def test_meta_deletion_callback_rejects_invalid(hook, sr):
    c, fake = hook
    r = c.post("/webhooks/meta/data-deletion", content=f"signed_request={sr}",
               headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 400 and fake.added == []
