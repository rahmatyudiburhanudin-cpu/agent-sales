"""Instagram API with Instagram Login — OAuth & refresh token (ARCHITECTURE.md §4.4, §12).

Endpoint mengikuti dokumentasi Meta "Instagram API with Instagram Login". Verifikasi ulang versi Graph
API dan nama scope di dokumentasi saat app dibuat; konstanta di bawah sengaja dikumpulkan di satu tempat.
"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
SHORT_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
GRAPH = "https://graph.instagram.com"
GRAPH_VERSION = "v23.0"
SCOPES = (
    "instagram_business_basic",
    "instagram_business_content_publish",
    "instagram_business_manage_comments",
    "instagram_business_manage_messages",
    "instagram_business_manage_insights",
)
# Staging Railway: IG_REDIRECT_URI=https://<domain api>/oauth/ig (harus sama persis dengan di Meta App)
REDIRECT_URI = os.environ.get("IG_REDIRECT_URI", "https://agentsales.aratechnology.id/oauth/ig")


class OAuthError(RuntimeError):
    pass


@dataclass(frozen=True)
class LongLivedToken:
    access_token: str
    expires_at: datetime


def new_state() -> str:
    return secrets.token_urlsafe(24)


def authorize_url(app_id: str, state: str, redirect_uri: str = REDIRECT_URI) -> str:
    return AUTHORIZE_URL + "?" + urlencode({
        "client_id": app_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": ",".join(SCOPES), "state": state,
    })


def clean_code(code: str) -> str:
    """Instagram kadang menambahkan '#_' di akhir code pada URL redirect."""
    return code.strip().removesuffix("#_")


def _json(resp: httpx.Response, what: str) -> dict:
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.status_code != 200 or "error" in data or "error_message" in data:
        msg = data.get("error_message") or (data.get("error") or {}).get("message") or resp.text[:200]
        raise OAuthError(f"{what} gagal ({resp.status_code}): {msg}")
    return data


def exchange_code(http: httpx.Client, *, app_id: str, app_secret: str, code: str,
                  redirect_uri: str = REDIRECT_URI) -> tuple[str, str]:
    """code → (short-lived token, user_id)."""
    data = _json(http.post(SHORT_TOKEN_URL, data={
        "client_id": app_id, "client_secret": app_secret, "grant_type": "authorization_code",
        "redirect_uri": redirect_uri, "code": clean_code(code)}), "tukar code")
    # respons bisa berbentuk {"access_token","user_id"} atau {"data":[{...}]}
    item = (data.get("data") or [data])[0]
    return item["access_token"], str(item["user_id"])


def exchange_long_lived(http: httpx.Client, *, app_secret: str, short_token: str,
                        now: datetime | None = None) -> LongLivedToken:
    data = _json(http.get(f"{GRAPH}/access_token", params={
        "grant_type": "ig_exchange_token", "client_secret": app_secret, "access_token": short_token}),
        "tukar long-lived token")
    return LongLivedToken(data["access_token"], (now or datetime.now(timezone.utc)) +
                          timedelta(seconds=int(data["expires_in"])))


def refresh(http: httpx.Client, token: str, now: datetime | None = None) -> LongLivedToken:
    """Perpanjang long-lived token (tidak butuh app secret)."""
    data = _json(http.get(f"{GRAPH}/refresh_access_token", params={
        "grant_type": "ig_refresh_token", "access_token": token}), "refresh token")
    return LongLivedToken(data["access_token"], (now or datetime.now(timezone.utc)) +
                          timedelta(seconds=int(data["expires_in"])))


def me(http: httpx.Client, token: str) -> dict:
    return _json(http.get(f"{GRAPH}/{GRAPH_VERSION}/me", params={
        "fields": "user_id,username", "access_token": token}), "baca profil")
