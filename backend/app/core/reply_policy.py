"""Kebijakan autopilot balasan lead (keputusan 2026-12-17) — dipakai worker (menandai kandidat) DAN api
(memeriksa ulang sebelum menyetujui atas nama "Autopilot"), supaya worker yang salah/dibobol tidak bisa
meloloskan teks sembarangan.

Otomatis HANYA bila: intent pertanyaan umum, risiko rendah, tidak eskalasi, tidak di luar knowledge,
lolos pemeriksa kedua (LLM verifier, di worker) dan lolos pemeriksaan kode di bawah:
- tidak ada klaim terlarang brand,
- setiap angka ≥ 2 digit di draf ADA di knowledge (harga, jumlah proyek, jam, telepon, dsb.),
- setiap tautan/domain di draf ADA di knowledge,
- panjang dalam batas.
Selain itu → manusia (sales).
"""
from __future__ import annotations

import re

AUTO_INTENTS = frozenset({"lainnya", "tanya_layanan", "tanya_harga"})   # salam/umum, layanan/lokasi/jam/portofolio, harga
BLOCKING = frozenset({"klaim_terlarang", "terlalu_panjang", "eskalasi_sales", "angka_tidak_dikenal",
                      "tautan_tidak_dikenal", "di_luar_knowledge", "verifikasi_gagal", "risiko_tinggi",
                      "batas_autopilot"})
MAX_LEN = {"send_dm": 1000, "reply_comment": 300, "private_reply": 1000}

# Komentar → DM otomatis (keputusan user 2026-12-28). Komentar penting/berisiko (keluhan, minta demo/penawaran,
# di luar knowledge, gagal pemeriksaan) TIDAK dijawab AI: dikirim teks serah-terima tetap ini (direview lewat git),
# lalu sales diberi tahu. api memeriksa teksnya PERSIS sama sebelum menyetujui atas nama Autopilot.
HANDOFF_FLAG = "komentar_serah_terima"
HANDOFF_TEXT = ("Halo, terima kasih sudah berkomentar di postingan kami! 🙏 Tim ARA Technology akan segera "
                "membantu Anda lewat DM ini. Silakan balas pesan ini bila ingin menambahkan detail kebutuhan Anda.")

_NUM = re.compile(r"\d[\d.,]*\d|\d")
_URL = re.compile(r"(?:https?://)?(?:www\.)?(?:[a-z0-9-]+\.)+(?:co\.id|id|com|net|org|io|run|app)(?:/[^\s)]*)?", re.I)


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def numbers_in(text: str) -> set[str]:
    return {d for d in (_digits(m) for m in _NUM.findall(text or "")) if len(d) >= 2}


def _norm_url(u: str) -> str:
    u = u.lower().rstrip(".,;:!?)")
    return re.sub(r"^(https?://)?(www\.)?", "", u).rstrip("/")


def code_flags(text: str, knowledge: str, banned: list[str] | None, *, action: str = "send_dm") -> list[str]:
    """Pemeriksaan deterministik (tanpa LLM). Kosong = lolos."""
    flags: list[str] = []
    low = (text or "").lower()
    if any(b and b.lower() in low for b in banned or []):
        flags.append("klaim_terlarang")
    if len(text or "") > MAX_LEN.get(action, 1000):
        flags.append("terlalu_panjang")
    known_nums = numbers_in(knowledge or "")
    if any(n not in known_nums for n in numbers_in(text)):
        flags.append("angka_tidak_dikenal")
    kl = (knowledge or "").lower()
    if any(_norm_url(u) not in kl for u in _URL.findall(text or "")):
        flags.append("tautan_tidak_dikenal")
    return flags


def eligible(flags: list[str] | set[str]) -> bool:
    return "autopilot" in set(flags) and not (set(flags) & BLOCKING)


def handoff_ok(flags: list[str] | set[str], text: str) -> bool:
    """Serah-terima komentar: hanya teks tetap HANDOFF_TEXT (bukan teks AI)."""
    return HANDOFF_FLAG in set(flags) and (text or "").strip() == HANDOFF_TEXT
