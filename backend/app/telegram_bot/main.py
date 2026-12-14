"""telegram-bot (ARCHITECTURE.md §3, §7). Polling keluar ke Telegram; tidak punya akses DB.

    python -m app.telegram_bot.main

Secret: telegram_bot_token. Env: API_URL (default http://localhost:8000), API_SERVICE_TOKEN.
Semua identitas dicek oleh api dari `from_user.id`. Hanya chat pribadi.
Fase 0: /start, /cost, /setlimit (admin, dengan tombol konfirmasi). Approval, /brief, notifikasi stream menyusul (Fase 1–2).
"""
from __future__ import annotations

import logging
import os

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, filters

from app.core.secrets import get_secret

from .formatting import SCOPE_LABEL, SETLIMIT_HELP, format_cost, not_registered, parse_setlimit, rupiah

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

    async def set_limit(self, telegram_user_id: int, scope: str, limit_idr: int) -> dict:
        r = await self._client.post("/internal/telegram/budget-limit", json={
            "telegram_user_id": telegram_user_id, "scope": scope, "limit_idr": limit_idr})
        if r.status_code != 200:
            try:
                detail = r.json().get("detail")
                err = detail.get("error") if isinstance(detail, dict) else str(detail)
            except ValueError:
                err = None
            raise ApiError(r.status_code, err)
        return r.json()

    async def aclose(self) -> None:
        await self._client.aclose()


async def reply_for(api: ApiClient, command: str, telegram_user_id: int) -> str:
    """Logika perintah tanpa objek Telegram (dites langsung)."""
    try:
        if command == "start":
            u = await api.me(telegram_user_id)
            return (f"Halo {u['name']} ({u['role']}). Bot ARA Sales Agent siap.\n"
                    "Perintah:\n/cost — pemakaian & budget AI bulan ini"
                    + ("\n/setlimit — ubah limit budget (contoh: /setlimit total 500rb)"
                       if u["role"] == "admin" else ""))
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


def _api_error_text(e: ApiError, telegram_user_id: int) -> str:
    if e.status == 403 and e.error == "NOT_REGISTERED":
        return not_registered(telegram_user_id)
    if e.status == 403:
        return "⛔ Hanya admin yang boleh mengubah limit."
    if e.status == 422:
        return "⚠️ Nilai ditolak (maksimal Rp100.000.000 per scope)."
    log.warning("api error %s", e)
    return "⚠️ Server sedang bermasalah, coba lagi sebentar."


async def setlimit_prompt(api: ApiClient, telegram_user_id: int, args: list[str]) -> tuple[str, tuple[str, int] | None]:
    """Langkah 1: validasi + cek admin. Kembalikan (teks, (scope, nominal)) bila perlu tombol konfirmasi."""
    parsed = parse_setlimit(args)
    if parsed is None:
        return SETLIMIT_HELP, None
    try:
        u = await api.me(telegram_user_id)
    except ApiError as e:
        return _api_error_text(e, telegram_user_id), None
    except httpx.HTTPError:
        return "⚠️ Server tidak bisa dihubungi, coba lagi sebentar.", None
    if u["role"] != "admin":
        return "⛔ Hanya admin yang boleh mengubah limit.", None
    scope, amount = parsed
    return (f"Ubah limit {SCOPE_LABEL.get(scope, scope)} bulan ini menjadi {rupiah(amount)}?", parsed)


async def setlimit_confirm(api: ApiClient, telegram_user_id: int, scope: str, amount: int) -> str:
    """Langkah 2 (tombol Ya). Role dicek ulang oleh api saat eksekusi."""
    try:
        r = await api.set_limit(telegram_user_id, scope, amount)
    except ApiError as e:
        return _api_error_text(e, telegram_user_id)
    except httpx.HTTPError:
        return "⚠️ Server tidak bisa dihubungi, limit TIDAK diubah."
    old = rupiah(r["old_limit_idr"]) if r["old_limit_idr"] is not None else "(belum ada)"
    pct = r["used_idr"] / r["limit_idr"] * 100 if r["limit_idr"] else 0
    return (f"✅ Limit {SCOPE_LABEL.get(scope, scope)} {r['period']}: {old} → {rupiah(r['limit_idr'])}\n"
            f"Terpakai {rupiah(r['used_idr'])} ({pct:.1f}%). Tercatat di audit log.")


def build_app(token: str, api: ApiClient) -> Application:
    application = Application.builder().token(token).build()

    def handler(command: str):
        async def _h(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if update.effective_user is None or update.effective_message is None:
                return
            text = await reply_for(api, command, update.effective_user.id)
            await update.effective_message.reply_text(text)
        return _h

    async def setlimit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_user is None or update.effective_message is None:
            return
        text, confirm = await setlimit_prompt(api, update.effective_user.id, list(context.args or []))
        markup = None
        if confirm:
            scope, amount = confirm
            markup = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Ya, ubah", callback_data=f"lim|{scope}|{amount}"),
                InlineKeyboardButton("Batal", callback_data="lim|cancel")]])
        await update.effective_message.reply_text(text, reply_markup=markup)

    async def setlimit_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        if q is None or q.data is None:
            return
        await q.answer()
        parts = q.data.split("|")
        if len(parts) == 3 and parts[2].isdigit():
            text = await setlimit_confirm(api, q.from_user.id, parts[1], int(parts[2]))
        else:
            text = "Dibatalkan. Limit tidak diubah."
        await q.edit_message_text(text)  # tombol hilang → tidak bisa ditekan dua kali

    private = filters.ChatType.PRIVATE
    application.add_handler(CommandHandler("start", handler("start"), filters=private))
    application.add_handler(CommandHandler("cost", handler("cost"), filters=private))
    application.add_handler(CommandHandler("setlimit", setlimit, filters=private))
    application.add_handler(CallbackQueryHandler(setlimit_button, pattern=r"^lim\|"))
    return application


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # URL Telegram memuat token bot
    api = ApiClient(os.environ.get("API_URL", "http://localhost:8000"), get_secret("api_service_token"))
    build_app(get_secret("telegram_bot_token"), api).run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
