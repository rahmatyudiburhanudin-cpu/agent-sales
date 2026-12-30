"""Pembaca stream `notifications` (consumer group) → kirim ke Telegram (ARCHITECTURE.md §6.7).

At-least-once: XACK hanya setelah semua penerima terkirim. Bila api/Telegram gagal, pesan tetap
pending dan dicoba lagi (pending dibaca dulu sebelum pesan baru). Dedupe ada di sumber, bukan di sini.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from app.core.notify import STREAM

from .formatting import SCOPE_LABEL, rupiah

log = logging.getLogger("telegram_bot.notifications")
GROUP = "telegram-bot"
HEARTBEAT_KEY = "heartbeat:telegram-bot"
Send = Callable[[int, str], Awaitable[Any]]


HANDOFF_REASON = {"eskalasi_sales": "minta demo/penawaran/keluhan", "di_luar_knowledge": "di luar knowledge",
                  "risiko_tinggi": "berisiko", "verifikasi_gagal": "jawaban AI tidak lolos cek fakta",
                  "angka_tidak_dikenal": "angka tak dikenal", "tautan_tidak_dikenal": "tautan tak dikenal",
                  "klaim_terlarang": "klaim terlarang", "terlalu_panjang": "terlalu panjang",
                  "bukan_pertanyaan_umum": "bukan pertanyaan umum"}
LEAD_KINDS = ("lead_needs_human", "lead_qualified", "reply_sent", "reply_failed", "comment_handoff")


def lead_suffix(lead: dict[str, Any]) -> str:
    """Detail lead (diambil dari api per penerima, bukan dari stream) untuk notifikasi lead."""
    who = f"@{lead['username']}" if lead.get("username") else "(username tidak diketahui)"
    last = next((m for m in reversed(lead.get("messages") or []) if m["direction"] == "in"), None)
    out = f"\nCustomer: {who}"
    if last:
        out += f"\nPesan terakhir ({'DM' if last['thread'] == 'dm' else 'komentar'}): {last['text'][:200]}"
    return out


def reminder_prefix(expires_at: str, now: datetime | None = None) -> str:
    left = datetime.fromisoformat(expires_at) - (now or datetime.now(timezone.utc))
    mins = max(1, int(left.total_seconds() // 60))
    when = f"{mins} menit" if mins < 60 else f"{mins // 60} jam {mins % 60} menit"
    return f"⏰ PENGINGAT: approval ini berakhir {when} lagi. Setelah itu draf tidak bisa disetujui.\n\n"


def format_notification(ev: dict[str, Any]) -> str | None:
    if ev.get("kind") == "budget_alert":
        scope = SCOPE_LABEL.get(ev["scope"], ev["scope"])
        used, limit = ev["used_idr"], ev["limit_idr"]
        pct = used / limit * 100 if limit else 100
        if ev["threshold"] >= 100:
            head = f"⛔ Budget {scope} HABIS ({ev['period']})"
            body = ("Panggilan AI di scope ini sekarang DITOLAK otomatis (tidak ada biaya yang lolos)."
                    if ev["scope"] != "lead_cap" else
                    "Balasan lead otomatis berhenti; lead dialihkan ke sales manusia.")
        else:
            head = f"⚠️ Budget {scope} sudah {pct:.0f}% ({ev['period']})"
            body = ("Tugas prioritas rendah (P2) mulai ditahan. Konten (P1) masih jalan sampai 100%."
                    if ev["scope"] != "lead_cap" else "Jatah balasan lead hampir habis.")
        return (f"{head}\nTerpakai {rupiah(used)} dari {rupiah(limit)}.\n{body}\n\n"
                f"Naikkan limit: /setlimit {ev['scope'].replace('_cap', '')} <nominal> · cek: /cost")
    if ev.get("kind") == "approval_reminder":   # cadangan bila detail approval gagal diambil
        return (f"⏰ PENGINGAT: approval #{ev['approval_id']} berakhir kurang dari 2 jam lagi. "
                "Putuskan lewat pesan approval sebelumnya atau dashboard.")
    if ev.get("kind") == "budget_rollover":
        rows = "\n".join(f"• {SCOPE_LABEL.get(x['scope'], x['scope'])}: {rupiah(x['limit_idr'])}" for x in ev["limits"])
        return (f"🗓 Budget {ev['period']} dibuat otomatis (limit sama dengan bulan lalu, pemakaian mulai 0):\n{rows}\n\n"
                "Ubah bila perlu: /setlimit <scope> <nominal> · cek: /cost")
    if ev.get("kind") == "ig_token_expiring":
        icon = "⛔" if ev["stage"] <= 3 else "⚠️"
        return (f"{icon} Token Instagram @{ev['username']} kedaluwarsa dalam {ev['days_left']} hari "
                f"({(ev.get('expires_at') or '')[:10]}).\nRefresh otomatis belum berhasil. Bila sampai kedaluwarsa, "
                "posting & balasan DM/komentar BERHENTI. Hubungkan ulang: python -m app.ig_gateway.oauth_cli start")
    if ev.get("kind") == "ig_token_refresh_failed":
        return (f"⚠️ Refresh token Instagram @{ev['username']} gagal hari ini. Token lama masih dipakai; "
                "dicoba lagi besok. Cek log ig-gateway.")
    if ev.get("kind") == "ig_token_dead":
        why = "dicabut" if ev.get("revoked") else "sudah kedaluwarsa"
        return (f"⛔ Token Instagram @{ev['username']} {why}. Posting & balasan DM/komentar BERHENTI.\n"
                "Hubungkan ulang akun: python -m app.ig_gateway.oauth_cli start")
    if ev.get("kind") == "estimate_miss":
        return (f"⚠️ Estimasi token agent {ev['agent']} meleset {ev['ratio']}x "
                f"(estimasi {ev['est_input_tokens']}, aktual {ev['actual_input_tokens']} token input, {ev['model']}).\n"
                "Cek agents.chars_per_token atau prompt yang berubah. Budget tetap aman (dicatat biaya aktual).")
    if ev.get("kind") == "content_failed":
        issues = "".join(f"\n• {i}" for i in ev.get("issues") or [])
        return (f"❌ Konten #{ev['content_id']} gagal dibuat: {ev.get('reason', '-')}{issues}\n"
                "Kirim /brief baru bila perlu.")
    if ev.get("kind") == "content_blocked":
        return (f"⛔ Konten #{ev['content_id']} berhenti di langkah {ev['step']} karena budget habis.\n"
                "Naikkan limit (/setlimit); worker melanjutkan otomatis dari langkah yang sama dalam ±10 menit.")
    if ev.get("kind") == "retention_failed":
        return (f"🚨 Retensi data harian GAGAL: {ev.get('reason', '-')}\n"
                "Data customer lama belum dianonimkan hari ini; dicoba ulang otomatis. Cek log worker.")
    if ev.get("kind") == "meta_data_deletion":
        who = (f"{ev['leads']} lead dianonimkan." if ev.get("leads") else
               "Tidak ada lead yang cocok (biasanya akun yang mencabut akses app, mis. akun ARA sendiri).")
        return (f"🗑 Permintaan hapus data dari Meta #{ev['request_id']} selesai diproses. {who}\n"
                "Bila akun Instagram ARA yang mencabut akses: posting & balasan berhenti sampai akun dihubungkan ulang.")
    if ev.get("kind") == "provider_low_balance":
        days = f", ±{ev['days_left']} hari lagi" if ev.get("days_left") is not None else ""
        return (f"⚠️ Saldo {ev['service']} menipis: estimasi ${ev['balance_usd']}{days}.\n"
                "Bila saldo habis, API provider berhenti walau budget internal masih ada (balasan lead ikut berhenti "
                "bila Claude). Top-up di console provider lalu catat: /topup <service> <USD> <Rp> <referensi>")
    if ev.get("kind") == "recon_mismatch":
        d = "; ".join(f"{x['scope']}: budget Rp{x['budget_spent_idr']} vs ledger Rp{x['ledger_idr']}" for x in ev["diffs"])
        return f"⚠️ Rekonsiliasi internal {ev['period']} tidak cocok: {d}. Cek log cost-gateway / adjustment terakhir."
    if ev.get("kind") == "lead_needs_human":
        return (f"🙋 Lead #{ev['lead_id']} perlu dibalas MANUAL: {ev.get('reason', '-')}\n"
                "Buka DM/komentar di aplikasi Instagram @aratechnusantara.")
    if ev.get("kind") == "lead_qualified":
        info = f"\nKebutuhan: {ev['info']}" if ev.get("info") else ""
        return (f"📞 Lead potensial #{ev['lead_id']} ({ev.get('intent', '-')}, skor {ev.get('score', '-')}).{info}\n"
                "Draf balasan sudah dikirim untuk disetujui; tim sales sebaiknya menindaklanjuti.")
    if ev.get("kind") == "reply_sent":
        how = " otomatis (🤖 autopilot)" if ev.get("auto") else ""
        return f"✅ Balasan {'DM' if ev.get('thread') == 'dm' else 'komentar'} ke lead #{ev['lead_id']} terkirim{how}."
    if ev.get("kind") == "reply_failed":
        what = "STATUS TIDAK PASTI (mungkin terkirim, mungkin tidak)" if ev.get("state") == "SEND_UNKNOWN" else "GAGAL"
        return (f"❌ Balasan ke lead #{ev['lead_id']} {what}: {ev.get('reason', '-')}\n"
                "Cek percakapan di aplikasi Instagram; sistem TIDAK mengirim ulang otomatis supaya tidak dobel.")
    if ev.get("kind") == "content_published":
        return f"✅ Konten #{ev['content_id']} sudah terposting di Instagram (media id {ev.get('ig_media_id') or '-'})."
    if ev.get("kind") == "publish_failed":
        return (f"❌ Konten #{ev['content_id']} GAGAL diposting: {ev.get('reason', '-')}\n"
                "Konten tidak diposting. Cek token IG / kuota / alasan di atas, lalu kirim ulang brief bila perlu.")
    if ev.get("kind") == "comment_handoff":
        why = ", ".join(HANDOFF_REASON.get(r, r) for r in ev.get("reasons") or [])
        info = f"\nInfo untuk sales: {ev['info']}" if ev.get("info") else ""
        return (f"📞 Komentar penting dari lead #{ev['lead_id']} ({why}).\n"
                "Balasan ajakan DM sudah dikirim otomatis di kolom komentar. Bila orang itu mengirim DM, draf "
                "balasannya masuk ke approval kamu (lead potensial)."
                + info)
    if ev.get("kind") == "content_deleted":
        return f"🗑 Konten #{ev['content_id']} sudah dihapus dari Instagram."
    if ev.get("kind") == "delete_failed":
        return (f"❌ Konten #{ev['content_id']} GAGAL dihapus dari Instagram: {ev.get('reason', '-')}\n"
                "Postingan masih ada. Bila alasannya izin, tambahkan instagram_manage_contents di Meta App lalu "
                "login ulang (oauth_cli); setelah itu ulangi /hapus.")
    if ev.get("kind") == "knowledge_updated":
        return (f"📚 Knowledge diperbarui (versi {ev['version']}, perubahan material). "
                f"{ev['stale_content']} konten yang menunggu approval/terjadwal di-QA ulang dengan data baru; "
                "draf baru akan dikirim untuk disetujui lagi.")
    if ev.get("kind") == "backup_failed":
        return (f"🚨 Backup database GAGAL: {ev.get('reason', '-')}\n"
                "Backup berikutnya dicoba besok. Cek log (proses backup) dan ruang storage; jalankan manual: "
                "python -m app.ops.backup once")
    if ev.get("kind") == "fx_stale":
        last = ev.get("last_date") or "belum pernah"
        return (f"⚠️ Kurs USD→IDR basi (terakhir: {last}).\nJob kurs harian gagal. Setelah 5 hari tanpa kurs, "
                "cost-gateway MENOLAK semua panggilan AI (fail closed). Cek log cost-gateway.")
    if ev.get("kind") == "weekly_cost":
        lines = [f"📊 Ringkasan biaya AI minggu {ev['week']}", f"Total 7 hari: {rupiah(ev['total_idr'])}", ""]
        lines.append("Per layanan:")
        lines += [f"  {r['key']}: {rupiah(r['cost_idr'])} · {r['calls']}x" for r in ev["by_service"]] or ["  (tidak ada)"]
        lines.append("Per agent:")
        lines += [f"  {r['key']}: {rupiah(r['cost_idr'])} · {r['calls']}x" for r in ev["by_agent"]] or ["  (tidak ada)"]
        lines += ["", "Detail: /cost"]
        return "\n".join(lines)
    return None


async def ensure_group(r) -> None:
    try:
        await r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except Exception as e:  # BUSYGROUP = sudah ada
        if "BUSYGROUP" not in str(e):
            raise


async def process_batch(r, consumer: str, recipients: Callable[[str], Awaitable[list[int]]], send: Send,
                        *, pending: bool, block_ms: int = 5000, render=None) -> int:
    """Proses satu batch. Kembalikan jumlah pesan yang di-ACK."""
    resp = await r.xreadgroup(GROUP, consumer, {STREAM: "0" if pending else ">"}, count=20,
                              block=None if pending else block_ms)
    acked = 0
    for _stream, messages in resp or []:
        for msg_id, fields in messages:
            raw = fields.get(b"data") or fields.get("data")
            try:
                ev = json.loads(raw)
            except (TypeError, ValueError):
                log.warning("notifikasi rusak %s di-ACK tanpa dikirim", msg_id)
                await r.xack(STREAM, GROUP, msg_id)
                acked += 1
                continue
            text = format_notification(ev)
            if text is not None or render is not None:
                try:
                    for chat_id in await recipients(ev.get("audience", "admin")):
                        custom = await render(ev, chat_id) if render is not None else None
                        if custom is False:      # render memutuskan tidak perlu dikirim (mis. sudah diputuskan)
                            continue
                        if custom is not None:
                            await send(chat_id, custom[0], custom[1])
                        elif text is not None:
                            await send(chat_id, text)
                except Exception as e:  # biarkan pending → dicoba lagi
                    log.warning("kirim notifikasi %s gagal: %s", msg_id, type(e).__name__)
                    return acked
            else:
                log.warning("jenis notifikasi tidak dikenal: %s", ev.get("kind"))
            await r.xack(STREAM, GROUP, msg_id)
            acked += 1
    return acked


async def run_forever(r, consumer: str, recipients, send: Send, render=None) -> None:
    await ensure_group(r)
    while True:
        try:
            await process_batch(r, consumer, recipients, send, pending=True, render=render)   # sisa gagal dulu
            await process_batch(r, consumer, recipients, send, pending=False, render=render)  # lalu pesan baru
            await r.set(HEARTBEAT_KEY, str(int(time.time())), ex=300)  # dibaca /status (monitor)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("loop notifikasi: %s", type(e).__name__)
            await asyncio.sleep(5)
