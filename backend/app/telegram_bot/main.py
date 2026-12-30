"""telegram-bot (ARCHITECTURE.md §3, §7). Polling keluar ke Telegram; tidak punya akses DB.

    python -m app.telegram_bot.main

Secret: telegram_bot_token. Env: API_URL (default http://localhost:8000), API_SERVICE_TOKEN,
BOT_REDIS_URL (baca stream notifications; tanpa ini notifikasi otomatis nonaktif).
Semua identitas dicek oleh api dari `from_user.id`. Hanya chat pribadi.
Fase 0: /start, /menu (tombol), /cost, /setlimit (admin, konfirmasi), /help. Approval, /brief, notifikasi stream menyusul (Fase 1–2).
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket

import httpx
from telegram import BotCommand, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.error import BadRequest, Conflict
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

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

    async def recipients(self, audience: str) -> list[int]:
        r = await self._client.get("/internal/telegram/recipients", params={"audience": audience})
        r.raise_for_status()
        return r.json()["chat_ids"]

    async def _post(self, path: str, body: dict) -> dict:
        r = await self._client.post(path, json=body)
        if r.status_code != 200:
            try:
                detail = r.json().get("detail")
                err = detail.get("error") if isinstance(detail, dict) else str(detail)
            except ValueError:
                err = None
            raise ApiError(r.status_code, err)
        return r.json()

    async def set_limit(self, telegram_user_id: int, scope: str, limit_idr: int) -> dict:
        return await self._post("/internal/telegram/budget-limit", {
            "telegram_user_id": telegram_user_id, "scope": scope, "limit_idr": limit_idr})

    async def set_markup(self, telegram_user_id: int, value) -> dict:
        return await self._post("/internal/telegram/fx-markup", {"telegram_user_id": telegram_user_id,
                                                                 "value": str(value)})

    async def topup(self, telegram_user_id: int, service: str, amount_usd, amount_idr: int, reference: str) -> dict:
        return await self._post("/internal/telegram/topup", {
            "telegram_user_id": telegram_user_id, "service": service, "amount_usd": str(amount_usd),
            "amount_idr": amount_idr, "reference": reference})

    async def adjust(self, telegram_user_id: int, service: str, amount_usd, note: str) -> dict:
        return await self._post("/internal/telegram/adjustment", {
            "telegram_user_id": telegram_user_id, "service": service, "amount_usd": str(amount_usd), "note": note})

    async def brief(self, telegram_user_id: int, text: str, images_b64: list[str] | None = None,
                    read_images: bool = False, media_kind: str = "none") -> dict:
        return await self._post("/internal/telegram/brief", {
            "telegram_user_id": telegram_user_id, "text": text, "images_b64": images_b64 or [],
            "read_images": read_images, "media_kind": media_kind})

    async def approval_images(self, telegram_user_id: int, approval_id: int) -> list[bytes]:
        return (await self.approval_media(telegram_user_id, approval_id))[0]

    async def approval_media(self, telegram_user_id: int, approval_id: int) -> tuple[list[bytes], list[bytes]]:
        """(gambar, video) untuk pratinjau approval."""
        import base64
        d = await self._get(f"/internal/telegram/approval/{approval_id}/images", telegram_user_id)
        return ([base64.b64decode(x) for x in d.get("images_b64", [])],
                [base64.b64decode(x) for x in d.get("videos_b64", [])])

    async def approval(self, telegram_user_id: int, approval_id: int) -> dict:
        return await self._get(f"/internal/telegram/approval/{approval_id}", telegram_user_id)

    async def hold(self, telegram_user_id: int, approval_id: int) -> dict:
        return await self._post("/internal/telegram/approval/hold",
                                {"telegram_user_id": telegram_user_id, "approval_id": approval_id})

    async def autopilot(self, telegram_user_id: int) -> dict:
        return await self._get("/internal/telegram/autopilot", telegram_user_id)

    async def set_autopilot(self, telegram_user_id: int, **kw) -> dict:
        return await self._post("/internal/telegram/autopilot", {"telegram_user_id": telegram_user_id, **kw})

    async def lead(self, telegram_user_id: int, lead_id: int) -> dict:
        return await self._get(f"/internal/telegram/lead/{lead_id}", telegram_user_id)

    async def edit_approve(self, telegram_user_id: int, approval_id: int, hash_prefix: str, text: str) -> dict:
        return await self._post("/internal/telegram/approval/edit-approve", {
            "telegram_user_id": telegram_user_id, "approval_id": approval_id, "hash_prefix": hash_prefix,
            "text": text})

    async def decide(self, telegram_user_id: int, approval_id: int, decision: str, hash_prefix: str,
                     note: str | None = None) -> dict:
        return await self._post("/internal/telegram/approval/decide", {
            "telegram_user_id": telegram_user_id, "approval_id": approval_id, "decision": decision,
            "hash_prefix": hash_prefix, "note": note})

    async def content(self, telegram_user_id: int, ref: str) -> dict:
        r = await self._client.get("/internal/telegram/content",
                                   params={"telegram_user_id": telegram_user_id, "ref": ref})
        if r.status_code != 200:
            try:
                detail = r.json().get("detail")
                err = detail.get("error") if isinstance(detail, dict) else str(detail)
            except ValueError:
                err = None
            raise ApiError(r.status_code, err)
        return r.json()

    async def content_cancel(self, telegram_user_id: int, content_id: int) -> dict:
        return await self._post(f"/internal/telegram/content/{content_id}/cancel",
                                {"telegram_user_id": telegram_user_id})

    async def content_delete(self, telegram_user_id: int, content_id: int) -> dict:
        return await self._post(f"/internal/telegram/content/{content_id}/delete",
                                {"telegram_user_id": telegram_user_id})

    async def aclose(self) -> None:
        await self._client.aclose()


async def reply_for(api: ApiClient, command: str, telegram_user_id: int) -> str:
    """Logika perintah tanpa objek Telegram (dites langsung)."""
    try:
        if command == "start":
            u = await api.me(telegram_user_id)
            return f"Halo {u['name']} ({u['role']}). Bot ARA Sales Agent siap."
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


def _markup(rows) -> InlineKeyboardMarkup | None:
    if not rows:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


BRIEF_HELP = ("Format: /brief <isi brief>\n"
              "Contoh: /brief Promosi jasa website untuk UMKM, tekankan konsultasi gratis dan garansi 3 bulan")
GAMBAR_HELP = ("Format: /gambar <isi brief>  (alias /image)\n"
               "AI menulis caption DAN membuat gambarnya (tanpa perlu kirim foto).\n"
               "Contoh: /gambar Promosi aplikasi kasir untuk UMKM kuliner, suasana warung modern")
VIDEO_HELP = ("Format: /video <isi brief>\n"
              "AI menulis NASKAH presenter AI + caption → kamu setujui naskah dulu → video dibuat → approval akhir.\n"
              "Contoh: /video Kenalkan jasa pembuatan aplikasi mobile untuk UMKM, ajak konsultasi gratis")
BRIEF_HELP_BY_KIND = {"none": BRIEF_HELP, "image": GAMBAR_HELP, "video": VIDEO_HELP}
BRIEF_ACCEPTED = {
    "none": ("📥 Brief #{id} diterima. AI (Analis → Penulis → QA) sedang menyusun konten; "
             "draf akan muncul di sini untuk disetujui (±1–3 menit)."),
    "image": ("🎨 Brief #{id} diterima. AI menyusun caption lalu MEMBUAT GAMBAR; draf + pratinjau gambar akan "
              "muncul di sini untuk disetujui (±1–3 menit). Biaya gambar masuk budget Gambar (/cost)."),
    "video": ("🎬 Brief #{id} diterima. AI menyusun NASKAH video + caption; naskah dikirim ke sini untuk disetujui "
              "DULU (belum ada biaya video). Setelah disetujui, video dibuat (±2–10 menit) lalu dikirim untuk approval akhir."),
}


def consumer_name() -> str:
    return os.environ.get("RAILWAY_REPLICA_ID") or socket.gethostname()


def build_app(token: str, api: ApiClient, redis_url: str | None = None) -> Application:
    from .menu import COMMANDS, HELP_TEXT, handle_callback

    tasks: list[asyncio.Task] = []

    async def post_init(app: Application) -> None:
        # tombol "Menu" bawaan Telegram di sebelah kolom ketik
        await app.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS])
        if redis_url:
            import redis.asyncio as aioredis

            from .notifications import LEAD_KINDS, reminder_prefix, run_forever
            # socket_timeout > block XREADGROUP (5 dtk); default redis-py 8 ~5 dtk → TimeoutError terus
            r = aioredis.Redis.from_url(redis_url, socket_timeout=30, socket_connect_timeout=10)

            async def send(chat_id: int, text: str, rows=None) -> None:
                await app.bot.send_message(chat_id, text, reply_markup=_markup(rows))

            async def render(ev: dict, chat_id: int):
                # approval: isi diambil dari api (payload yang di-hash), per penerima (otorisasi per user)
                if ev.get("kind") == "approval_request":
                    from .approval import approval_message
                    view = await api.approval(chat_id, ev["approval_id"])
                    if view["payload"].get("asset_keys"):
                        try:
                            imgs, vids = await api.approval_media(chat_id, ev["approval_id"])
                            if imgs:
                                await app.bot.send_media_group(chat_id, [InputMediaPhoto(b) for b in imgs])
                            for v in vids:   # pratinjau video Reels (Bot API maks 50 MB)
                                await app.bot.send_video(chat_id, v, supports_streaming=True,
                                                         caption="🎬 Pratinjau video — tonton sebelum menyetujui")
                        except Exception as e:  # noqa: BLE001 — pratinjau gagal tidak menahan approval
                            log.warning("pratinjau foto gagal: %s", type(e).__name__)
                    return approval_message(view)
                if ev.get("kind") == "approval_reminder":
                    # kirim ulang approval (dengan tombol) hanya bila masih PENDING; sudah diputuskan → lewati
                    from .approval import approval_message
                    view = await api.approval(chat_id, ev["approval_id"])
                    if view.get("status") != "PENDING":
                        return False
                    text, rows = approval_message(view)
                    return reminder_prefix(view["expires_at"]) + text, rows
                if ev.get("kind") in LEAD_KINDS and ev.get("lead_id"):
                    from .notifications import format_notification, lead_suffix
                    base = format_notification(ev)
                    try:
                        return base + lead_suffix(await api.lead(chat_id, ev["lead_id"])), None
                    except Exception:  # noqa: BLE001 — detail lead gagal diambil: kirim teks dasar
                        return None
                return None
            tasks.append(asyncio.create_task(run_forever(r, consumer_name(), api.recipients, send, render)))
            log.info("pembaca stream notifications aktif")
        else:
            log.warning("BOT_REDIS_URL tidak diset: notifikasi otomatis NONAKTIF")

    async def post_shutdown(app: Application) -> None:
        for t in tasks:
            t.cancel()

    application = (Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown).build())

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_user is None or update.effective_message is None:
            return
        greeting = await reply_for(api, "start", update.effective_user.id)
        if not greeting.startswith("Halo"):
            await update.effective_message.reply_text(greeting)
            return
        text, rows = await handle_callback(api, update.effective_user.id, "menu|home")
        await update.effective_message.reply_text(f"{greeting}\n\n{text}", reply_markup=_markup(rows))

    async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_user is None or update.effective_message is None:
            return
        text, rows = await handle_callback(api, update.effective_user.id, "menu|home")
        await update.effective_message.reply_text(text, reply_markup=_markup(rows))

    async def help_(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_message is not None:
            await update.effective_message.reply_text(HELP_TEXT,
                                                      reply_markup=_markup([[("📋 Buka menu", "menu|home")]]))

    async def cost(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_user is None or update.effective_message is None:
            return
        text = await reply_for(api, "cost", update.effective_user.id)
        await update.effective_message.reply_text(text, reply_markup=_markup([[("📋 Menu", "menu|home")]]))

    async def setlimit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_user is None or update.effective_message is None:
            return
        args = list(context.args or [])
        if not args:  # tanpa argumen → langsung ke pilihan scope bertombol
            text, rows = await handle_callback(api, update.effective_user.id, "menu|limit")
            await update.effective_message.reply_text(text, reply_markup=_markup(rows))
            return
        text, confirm = await setlimit_prompt(api, update.effective_user.id, args)
        rows = None
        if confirm:
            scope, amount = confirm
            rows = [[("✅ Ya, ubah", f"lim|{scope}|{amount}"), ("Batal", "lim|cancel")]]
        await update.effective_message.reply_text(text, reply_markup=_markup(rows))

    async def button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        if q is None or q.data is None:
            return
        await q.answer()
        text, rows = await handle_callback(api, q.from_user.id, q.data)
        # pesan diganti → tombol lama hilang (konfirmasi tidak bisa ditekan dua kali)
        await q.edit_message_text(text, reply_markup=_markup(rows))

    async def _brief(update: Update, context: ContextTypes.DEFAULT_TYPE, media_kind: str) -> None:
        if update.effective_user is None or update.effective_message is None:
            return
        text = " ".join(context.args or []).strip()
        if len(text) < 10:
            await update.effective_message.reply_text(BRIEF_HELP_BY_KIND[media_kind])
            return
        try:
            r = await api.brief(update.effective_user.id, text, media_kind=media_kind)
            reply = BRIEF_ACCEPTED[media_kind].format(id=r["brief_id"])
        except ApiError as e:
            reply = (not_registered(update.effective_user.id) if e.error == "NOT_REGISTERED" else
                     "⛔ Hanya approver/admin yang boleh mengirim brief." if e.status == 403 else
                     "⚠️ Brief gagal disimpan, coba lagi.")
        except httpx.HTTPError:
            reply = "⚠️ Server tidak bisa dihubungi, brief BELUM tersimpan."
        await update.effective_message.reply_text(reply)

    async def brief(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _brief(update, context, "none")

    async def gambar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _brief(update, context, "image")

    async def video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _brief(update, context, "video")

    async def approval_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        from .approval import handle_callback as approval_callback
        q = update.callback_query
        if q is None or q.data is None:
            return
        from .approval import needs_prompt, prompt_message
        await q.answer()
        msg_text = q.message.text if q.message is not None else None
        text, rows = await approval_callback(api, q.from_user.id, q.data, context.user_data, msg_text)
        try:
            await q.edit_message_text(text, reply_markup=_markup(rows))
        except BadRequest as e:  # tombol ditekan dua kali → isi sama
            if "not modified" not in str(e).lower():
                raise
        ask = needs_prompt(q.data)
        if ask is not None and rows is not None and q.message is not None:
            # prompt ForceReply membawa penanda [ref:...] → tetap jalan walau bot restart sebelum user membalas
            await q.message.reply_text(prompt_message(*ask), reply_markup=ForceReply(
                selective=True, input_field_placeholder="Ketik di sini lalu kirim"))

    async def plain_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        from .approval import handle_text
        if update.effective_user is None or update.effective_message is None:
            return
        m = update.effective_message
        reply_to = m.reply_to_message.text if m.reply_to_message is not None else None
        reply = await handle_text(api, update.effective_user.id, m.text or "", context.user_data, reply_to)
        text, rows = reply if reply else (
            "Ketik /menu untuk melihat perintah. Untuk revisi/edit konten: tekan tombolnya, lalu BALAS (reply) "
            "pesan permintaan dari bot.", None)
        await update.effective_message.reply_text(text, reply_markup=_markup(rows))

    async def hapus(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        from .takedown import handle_command
        if update.effective_user is None or update.effective_message is None:
            return
        text, rows = await handle_command(api, update.effective_user.id, list(context.args or []))
        await update.effective_message.reply_text(text, reply_markup=_markup(rows))

    async def content_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        from .takedown import handle_callback
        q = update.callback_query
        if q is None or q.data is None:
            return
        await q.answer()
        text, rows = await handle_callback(api, q.from_user.id, q.data)
        try:
            await q.edit_message_text(text, reply_markup=_markup(rows))
        except BadRequest as e:  # tombol ditekan dua kali → isi sama
            if "not modified" not in str(e).lower():
                raise

    async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        for k in ("revise", "edit", "edit_text"):
            context.user_data.pop(k, None)
        if update.effective_message is not None:
            await update.effective_message.reply_text("Dibatalkan.")

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        err = context.error
        if isinstance(err, Conflict):  # dua instance saat redeploy; hilang sendiri
            log.warning("Conflict getUpdates (instance lain sedang berjalan)")
            return
        log.error("handler error: %s: %s", type(err).__name__, str(err)[:300])
        msg = getattr(update, "effective_message", None)
        if msg is not None:
            try:
                await msg.reply_text("⚠️ Terjadi kesalahan saat memproses. Coba lagi; bila berulang, hubungi admin.")
            except Exception:  # noqa: BLE001
                pass

    application.add_error_handler(on_error)
    from .photos import AlbumCollector, submit_album

    async def album_ready(album) -> None:
        async def download(file_id: str) -> bytes:
            f = await application.bot.get_file(file_id)
            return bytes(await f.download_as_bytearray())
        reply = await submit_album(api, album, download)
        await application.bot.send_message(album.chat_id, reply)

    collector = AlbumCollector(album_ready)

    async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        m = update.effective_message
        if m is None or update.effective_user is None or not m.photo:
            return
        await collector.add(m.media_group_id, update.effective_user.id, m.chat_id, m.photo[-1].file_id, m.caption)

    private = filters.ChatType.PRIVATE
    application.add_handler(MessageHandler(private & filters.PHOTO, photo))
    def admin_cmd(fn):
        async def _h(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            if update.effective_user is None or update.effective_message is None:
                return
            await update.effective_message.reply_text(
                await fn(api, update.effective_user.id, list(context.args or [])))
        return _h

    from .admin_cmds import adjust_cmd, autopilot_cmd, markup_cmd, topup_cmd
    application.add_handler(CommandHandler("autopilot", admin_cmd(autopilot_cmd), filters=private))
    application.add_handler(CommandHandler("markup", admin_cmd(markup_cmd), filters=private))
    application.add_handler(CommandHandler("adjust", admin_cmd(adjust_cmd), filters=private))
    application.add_handler(CommandHandler("topup", admin_cmd(topup_cmd), filters=private))
    application.add_handler(CommandHandler("brief", brief, filters=private))
    application.add_handler(CommandHandler(["gambar", "image"], gambar, filters=private))
    application.add_handler(CommandHandler("video", video, filters=private))
    application.add_handler(CommandHandler("batal", cancel, filters=private))
    application.add_handler(CommandHandler("hapus", hapus, filters=private))
    application.add_handler(CallbackQueryHandler(content_button, pattern=r"^cnt\|"))
    application.add_handler(CallbackQueryHandler(approval_button, pattern=r"^(apv|apd)\|"))
    application.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, plain_text))
    application.add_handler(CommandHandler("start", start, filters=private))
    application.add_handler(CommandHandler("menu", menu, filters=private))
    application.add_handler(CommandHandler("help", help_, filters=private))
    application.add_handler(CommandHandler("cost", cost, filters=private))
    application.add_handler(CommandHandler("setlimit", setlimit, filters=private))
    application.add_handler(CallbackQueryHandler(button, pattern=r"^(menu|lim|lim_s|lim_p)\|"))
    return application


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # URL Telegram memuat token bot
    api = ApiClient(os.environ.get("API_URL", "http://localhost:8000"), get_secret("api_service_token"))
    build_app(get_secret("telegram_bot_token"), api, os.environ.get("BOT_REDIS_URL")).run_polling(
        allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
