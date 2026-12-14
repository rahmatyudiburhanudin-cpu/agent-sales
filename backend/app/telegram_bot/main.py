"""telegram-bot (ARCHITECTURE.md §3, §7). Polling keluar ke Telegram; tidak punya akses DB.

    python -m app.telegram_bot.main

Secret: telegram_bot_token. Env: API_URL (default http://localhost:8000), API_SERVICE_TOKEN.
Semua identitas dicek oleh api dari `from_user.id`. Hanya chat pribadi.
Fase 0: /start, /cost. Approval, /brief, notifikasi stream menyusul (Fase 1–2).
"""
from __future__ import annotations

import logging
import os

import httpx
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, filters

from app.core.secrets import get_secret

from .formatting import format_cost, not_registered

log = logging.getLogger("telegram_bot")


class ApiError(Exception):
    def __init__(self, status: int, error: str | None):
        super().__init__(f"{status} {error}")
        self.status, self.error = status, error


class ApiClient:
    def __init__(self, base_url: str, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(base_url=base_url, timeout=15,
                                         headers={"Authorization": f"Bearer {token}"}, transport=transport)

    async def _get(self, path: str, telegram_user_id: int) -> dict:
        r = await self._client.get(path, params={"telegram_user_id": telegram_user_id})
        if r.status_code != 200:
            try:
                detail = r.json().get("detail")
                err = detail.get("error") if isinstance(detail, dict) else str(detail)
            except ValueError:
                err = None
            raise ApiError(r.status_code, err)
        return r.json()

    async def me(self, telegram_user_id: int) -> dict:
        return await self._get("/internal/telegram/me", telegram_user_id)

    async def cost(self, telegram_user_id: int) -> dict:
        return await self._get("/internal/telegram/cost", telegram_user_id)

    async def aclose(self) -> None:
        await self._client.aclose()


async def reply_for(api: ApiClient, command: str, telegram_user_id: int) -> str:
    """Logika perintah tanpa objek Telegram (dites langsung)."""
    try:
        if command == "start":
            u = await api.me(telegram_user_id)
            return (f"Halo {u['name']} ({u['role']}). Bot ARA Sales Agent siap.\n"
                    "Perintah: /cost — pemakaian & budget AI bulan ini.")
        if command == "cost":
            return format_cost(await api.cost(telegram_user_id))
    except ApiError as e:
        if e.status == 403 and e.error == "NOT_REGISTERED":
            return not_registered(telegram_user_id)
        if e.status == 403:
            return "⛔ Role kamu tidak boleh memakai perintah ini."
        log.warning("api error %s pada /%s", e, command)
        return "⚠️ Server sedang bermasalah, coba lagi sebentar."
    except httpx.HTTPError as e:
        log.warning("api tidak bisa dihubungi: %s", type(e).__name__)
        return "⚠️ Server tidak bisa dihubungi, coba lagi sebentar."
    return "Perintah tidak dikenal."


def build_app(token: str, api: ApiClient) -> Application:
    application = Application.builder().token(token).build()

    def handler(command: str):
        async def _h(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if update.effective_user is None or update.effective_message is None:
                return
            text = await reply_for(api, command, update.effective_user.id)
            await update.effective_message.reply_text(text)
        return _h

    private = filters.ChatType.PRIVATE
    application.add_handler(CommandHandler("start", handler("start"), filters=private))
    application.add_handler(CommandHandler("cost", handler("cost"), filters=private))
    return application


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # URL Telegram memuat token bot
    api = ApiClient(os.environ.get("API_URL", "http://localhost:8000"), get_secret("api_service_token"))
    build_app(get_secret("telegram_bot_token"), api).run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
