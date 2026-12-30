"""Halaman publik /privacy dan /data-deletion (ARCHITECTURE.md §5.2; syarat app review Meta).

Isi wajib kebijakan privasi: data yang disimpan, tujuan, pemroses pihak ketiga + transfer ke luar negeri,
masa retensi, cara meminta penghapusan (relevan UU PDP).
Nilai yang bisa berubah diambil dari env:
    LEGAL_ENTITY_NAME, PRIVACY_CONTACT_EMAIL, CONTACT_PHONE, CONTACT_ADDRESS (default = data PT di bawah)
    HOSTING_LOCATION    (default "Singapura dan Amerika Serikat (Railway)")
    PRIVACY_UPDATED     (default tanggal di bawah)
Angka retensi = usulan §5.2, final menunggu keputusan manajemen.
"""
from __future__ import annotations

import html
import os
import re

UPDATED = "14 Desember 2026"

_CSS = """body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:760px;margin:40px auto;
padding:0 20px;line-height:1.6;color:#1f2328}h1{font-size:1.7em}h2{font-size:1.2em;margin-top:1.8em}
table{border-collapse:collapse;width:100%}td,th{border:1px solid #d0d7de;padding:6px 10px;text-align:left;
vertical-align:top}th{background:#f6f8fa}.muted{color:#656d76;font-size:.9em}code{background:#f6f8fa;padding:1px 4px}"""


DEFAULT_ENTITY = "PT Aratech Nusantara Indonesia (ARA Technology)"
DEFAULT_EMAIL = "office@aratechnology.id"
DEFAULT_PHONE = "(021) 75999999"
DEFAULT_ADDRESS = ("The Plaza Office Tower 41st Floor, Jl. M.H. Thamrin Kav. 28-30, "
                   "DKI Jakarta 10350, Indonesia")


def _cfg() -> dict[str, str]:
    email = os.environ.get("PRIVACY_CONTACT_EMAIL", DEFAULT_EMAIL).strip()
    return {
        "entity": html.escape(os.environ.get("LEGAL_ENTITY_NAME", DEFAULT_ENTITY)),
        "phone": html.escape(os.environ.get("CONTACT_PHONE", DEFAULT_PHONE)),
        "address": html.escape(os.environ.get("CONTACT_ADDRESS", DEFAULT_ADDRESS)),
        "email": html.escape(email) if email else "(email kontak belum diisi)",
        "mailto": html.escape(email),
        "hosting": html.escape(os.environ.get("HOSTING_LOCATION", "Singapura dan Amerika Serikat (Railway)")),
        "updated": html.escape(os.environ.get("PRIVACY_UPDATED", UPDATED)),
    }


def _page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="id"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{title}</title><style>{_CSS}</style></head><body>{body}</body></html>")


def privacy_html() -> str:
    c = _cfg()
    contact = f'<a href="mailto:{c["mailto"]}">{c["email"]}</a>' if c["mailto"] else c["email"]
    return _page(f"Kebijakan Privasi — {c['entity']}", f"""
<h1>Kebijakan Privasi</h1>
<p class="muted">{c['entity']} · Terakhir diperbarui: {c['updated']}</p>
<p>Kebijakan ini menjelaskan bagaimana {c['entity']} ("kami") memproses data pribadi saat Anda berinteraksi
dengan akun Instagram resmi kami melalui pesan langsung (DM) atau komentar. Sistem kami memakai bantuan AI
untuk menyusun draf balasan; <strong>setiap balasan diperiksa dan disetujui oleh staf kami sebelum dikirim</strong>.</p>

<h2>1. Data yang kami simpan</h2>
<ul>
<li>Username dan ID akun Instagram Anda (ID yang diberikan Instagram untuk akun bisnis kami).</li>
<li>Isi pesan langsung (DM) dan komentar yang Anda kirim ke akun kami, beserta balasan kami.</li>
<li>Catatan tindak lanjut penjualan (misalnya minat terhadap layanan tertentu).</li>
</ul>
<p>Kami <strong>tidak</strong> meminta atau menyimpan kata sandi, data pembayaran, atau data dari akun lain.</p>

<h2>2. Tujuan pemrosesan</h2>
<ul>
<li>Menjawab pertanyaan Anda tentang produk dan layanan kami.</li>
<li>Menindaklanjuti minat Anda sebagai calon pelanggan.</li>
<li>Menjaga kualitas layanan dan keamanan sistem.</li>
</ul>
<p>Kami tidak menjual data Anda dan tidak memakainya untuk iklan pihak ketiga.</p>

<h2>3. Pemroses pihak ketiga dan transfer ke luar negeri</h2>
<table>
<tr><th>Pemroses</th><th>Fungsi</th><th>Lokasi</th></tr>
<tr><td>Meta Platforms (Instagram)</td><td>Saluran pesan dan komentar</td><td>Amerika Serikat dan lainnya</td></tr>
<tr><td>Anthropic (Claude)</td><td>Menyusun draf balasan untuk pesan Anda</td><td>Amerika Serikat</td></tr>
<tr><td>DeepSeek</td><td>Hanya untuk konten promosi umum; <strong>tidak pernah menerima data Anda</strong></td><td>—</td></tr>
<tr><td>Penyedia server</td><td>Penyimpanan database aplikasi</td><td>{c['hosting']}</td></tr>
</table>
<p>Dengan demikian data Anda dapat diproses di luar Indonesia. Kami hanya mengirim data yang diperlukan
untuk menyusun balasan, dan pemroses tersebut terikat ketentuan perlindungan data masing-masing.</p>

<h2>4. Masa penyimpanan</h2>
<table>
<tr><th>Data</th><th>Lama disimpan</th></tr>
<tr><td>Isi pesan, komentar, username</td><td>12 bulan sejak pesan terakhir (untuk pelanggan: selama hubungan
berjalan + 12 bulan)</td></tr>
<tr><td>Catatan kerja AI (untuk perbaikan sistem)</td><td>90 hari</td></tr>
<tr><td>Cadangan (backup)</td><td>Dirotasi setiap 30 hari</td></tr>
<tr><td>Catatan biaya dan audit</td><td>Disimpan, tetapi <strong>tidak berisi isi pesan atau data pribadi</strong></td></tr>
</table>
<p>Setelah masa tersebut, data dihapus atau dianonimkan secara otomatis.</p>

<h2>5. Hak Anda dan cara meminta penghapusan</h2>
<p>Anda dapat meminta akses, koreksi, atau penghapusan data Anda kapan saja dengan:</p>
<ul>
<li>mengirim DM ke akun Instagram kami dengan kata <strong>"hapus data saya"</strong>, atau</li>
<li>mengirim email ke {contact}.</li>
</ul>
<p>Permintaan diproses paling lambat 14 hari kerja. Seluruh pesan, username, dan catatan terkait akan
dianonimkan dari sistem kami. Lihat juga <a href="/data-deletion">instruksi penghapusan data</a>.</p>

<h2>6. Keamanan</h2>
<p>Akses ke data dibatasi per komponen sistem, token akses Instagram disimpan terenkripsi, dan setiap
tindakan penting tercatat di log audit tanpa isi pesan.</p>

<h2>7. Kontak</h2>
<p>Pertanyaan tentang kebijakan ini:<br>
<strong>{c['entity']}</strong><br>
{c['address']}<br>
Email: {contact} · Telepon: {c['phone']}</p>

<hr><p class="muted"><strong>English summary.</strong> {c['entity']} stores Instagram usernames/IDs and the content
of DMs and comments sent to our official account, solely to answer enquiries and follow up with prospective
customers. Replies are drafted with AI (Anthropic, USA) and approved by staff before sending. Data is kept for up
to 12 months after the last message, then deleted or anonymised. To request deletion, DM us "delete my data" or
email {contact}. See <a href="/data-deletion">data deletion instructions</a>.</p>
""")


_CODE = re.compile(r"^[0-9a-f]{16}$")


def data_deletion_html(code: str | None = None, state: str | None = None) -> str:
    """state dari data_deletion_requests: RECEIVED / COMPLETED / UNKNOWN (belum tercatat); None = tidak dicek."""
    c = _cfg()
    contact = f'<a href="mailto:{c["mailto"]}">{c["email"]}</a>' if c["mailto"] else c["email"]
    status = ""
    if code is not None:
        if _CODE.match(code) and state == "COMPLETED":
            status = (f'<p style="padding:12px;background:#dafbe1;border:1px solid #4ac26b">Permintaan penghapusan '
                      f"dengan kode <code>{code}</code> sudah <strong>selesai</strong>: data terkait telah dihapus/dianonimkan. "
                      "/ Your deletion request has been completed.</p>")
        elif _CODE.match(code) and state == "UNKNOWN":
            status = (f'<p style="padding:12px;background:#fff8c5">Kode <code>{code}</code> belum tercatat. Bila permintaan '
                      "baru saja dikirim, muat ulang halaman ini beberapa menit lagi. / Not found yet; please retry "
                      "in a few minutes.</p>")
        elif _CODE.match(code):
            status = (f'<p style="padding:12px;background:#ddf4ff;border:1px solid #54aeff">Permintaan penghapusan '
                      f"dengan kode <code>{code}</code> sudah kami terima dan sedang diproses (paling lambat 14 hari "
                      "kerja). / Your deletion request has been received and is being processed.</p>")
        else:
            status = '<p style="padding:12px;background:#fff8c5">Kode konfirmasi tidak dikenali.</p>'
    return _page(f"Penghapusan Data — {c['entity']}", f"""
<h1>Instruksi Penghapusan Data</h1>
<p class="muted">{c['entity']} · Terakhir diperbarui: {c['updated']}</p>
{status}
<h2>Jika Anda pernah mengirim DM atau komentar ke akun Instagram kami</h2>
<ol>
<li>Kirim DM ke akun Instagram resmi kami dengan kata <strong>"hapus data saya"</strong>, atau email ke {contact}
dengan menyebut username Instagram Anda.</li>
<li>Kami memverifikasi bahwa permintaan berasal dari akun yang sama.</li>
<li>Dalam paling lambat 14 hari kerja, semua pesan, komentar, username, dan catatan tindak lanjut terkait akun
Anda dianonimkan dari sistem kami, termasuk riwayat draf AI. Kami akan mengonfirmasi lewat saluran yang sama.</li>
</ol>
<h2>Jika Anda menghubungkan akun ke aplikasi kami (Login Instagram)</h2>
<p>Aplikasi ini hanya dipakai oleh akun bisnis {c['entity']} sendiri. Pencabutan akses lewat pengaturan
Instagram/Meta ("Aplikasi dan situs web") otomatis mengirim permintaan penghapusan ke kami; token akses dicabut
dan data terkait dihapus. Status permintaan dapat dicek melalui tautan yang diberikan Meta.</p>
<hr><p class="muted"><strong>English.</strong> To delete your data, DM our Instagram account "delete my data" or
email {contact} with your Instagram username. We anonymise all related messages, comments and records within 14
business days. See our <a href="/privacy">privacy policy</a>.</p>
""")


def oauth_code_html(code: str | None, error: str | None) -> str:
    """Halaman redirect OAuth Instagram: HANYA menampilkan code untuk disalin ke CLI ig-gateway.
    Code tidak ditukar di sini (api tidak memegang app secret maupun token IG)."""
    if error or not code:
        body = f"<h1>Login Instagram gagal</h1><p>{html.escape(error or 'code tidak ada')}</p>"
    else:
        c = html.escape(code.strip().removesuffix("#_"))
        body = ("<h1>Login Instagram berhasil</h1><p>Salin code berikut ke terminal admin "
                "(<code>python -m app.ig_gateway.oauth_cli finish --code ...</code>). "
                "Code hanya berlaku beberapa menit dan sekali pakai.</p>"
                f'<p><textarea readonly rows="4" style="width:100%;font-family:monospace">{c}</textarea></p>')
    return _page("OAuth Instagram", body)
