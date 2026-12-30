"""Klien Instagram Graph API (Instagram API with Instagram Login) untuk publish feed/carousel (§4.4).

Endpoint mengikuti dokumentasi Meta "Content Publishing". Verifikasi ulang versi & nama field saat Meta App dibuat.
Tidak ada retry otomatis di sini; idempotensi diatur publish.py lewat publish_jobs (write-ahead).
"""
from __future__ import annotations

from typing import Any

import httpx

from .instagram_oauth import GRAPH, GRAPH_VERSION


class GraphError(RuntimeError):
    def __init__(self, status: int, message: str, code: int | None = None):
        super().__init__(f"{status} {message}")
        self.status, self.code = status, code

    @property
    def token_invalid(self) -> bool:  # OAuthException 190 = token tidak valid/kedaluwarsa/dicabut
        return self.code == 190


class GraphClient:
    def __init__(self, token: str, http: httpx.Client | None = None, host: str = GRAPH):
        """host: graph.instagram.com (Instagram login) atau graph.facebook.com (Unified login)."""
        self.token = token
        self.http = http or httpx.Client(timeout=30)
        self.base = f"{host}/{GRAPH_VERSION}"

    def _call(self, method: str, path: str, *, json_body: dict | None = None, **params: Any) -> dict:
        r = self.http.request(method, f"{self.base}/{path}", params={**params, "access_token": self.token},
                              json=json_body)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or "error" in data:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            raise GraphError(r.status_code, str(err.get("message", "error"))[:200], err.get("code"))
        return data

    # kuota publish 24 jam (Content Publishing API)
    def publishing_quota(self, ig_user_id: str) -> tuple[int, int]:
        d = self._call("GET", f"{ig_user_id}/content_publishing_limit", fields="quota_usage,config")
        row = (d.get("data") or [{}])[0]
        return int(row.get("quota_usage", 0)), int((row.get("config") or {}).get("quota_total", 100))

    def create_image_container(self, ig_user_id: str, image_url: str, caption: str | None,
                               carousel_item: bool = False) -> str:
        params: dict[str, Any] = {"image_url": image_url}
        if carousel_item:
            params["is_carousel_item"] = "true"
        elif caption is not None:
            params["caption"] = caption
        return self._call("POST", f"{ig_user_id}/media", **params)["id"]

    def create_carousel_container(self, ig_user_id: str, children: list[str], caption: str) -> str:
        return self._call("POST", f"{ig_user_id}/media", media_type="CAROUSEL", children=",".join(children),
                          caption=caption)["id"]

    def create_reel_container(self, ig_user_id: str, video_url: str, caption: str) -> str:
        """Reels: Instagram mengunduh video dari URL (presigned); pemrosesan bisa beberapa menit (IN_PROGRESS)."""
        return self._call("POST", f"{ig_user_id}/media", media_type="REELS", video_url=video_url, caption=caption,
                          share_to_feed="true")["id"]

    def container_status(self, container_id: str) -> str:
        """FINISHED | IN_PROGRESS | ERROR | EXPIRED | PUBLISHED."""
        return str(self._call("GET", container_id, fields="status_code").get("status_code", ""))

    def publish(self, ig_user_id: str, container_id: str) -> str:
        return self._call("POST", f"{ig_user_id}/media_publish", creation_id=container_id)["id"]

    # ------------------------------------------------------------ balasan lead (§4.4: tanpa idempotency → tanpa retry)
    def send_dm(self, ig_user_id: str, recipient_id: str, text: str) -> str:
        d = self._call("POST", f"{ig_user_id}/messages",
                       json_body={"recipient": {"id": recipient_id}, "message": {"text": text}})
        return str(d.get("message_id") or d.get("id") or "")

    def private_reply(self, ig_user_id: str, comment_id: str, text: str) -> str:
        """Private Reply: DM ke orang yang berkomentar (recipient.comment_id). Meta: 1x per komentar, ≤ 7 hari."""
        d = self._call("POST", f"{ig_user_id}/messages",
                       json_body={"recipient": {"comment_id": comment_id}, "message": {"text": text}})
        return str(d.get("message_id") or d.get("id") or "")

    def reply_comment(self, comment_id: str, text: str) -> str:
        return str(self._call("POST", f"{comment_id}/replies", message=text).get("id") or "")

    # ------------------------------------------------------------ hapus postingan (izin instagram_manage_contents)
    def delete_media(self, media_id: str) -> bool:
        """DELETE /{ig-media-id}. Error code 100 = media tidak ada ATAU izin instagram_manage_contents belum
        diberikan (Meta tidak membedakan) — pemanggil tidak boleh menganggapnya 'sudah terhapus'."""
        return bool(self._call("DELETE", media_id).get("success", True))
