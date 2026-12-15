# knowledge/ — knowledge pack agent

Semua file `*.md` di folder ini (urut nama, kecuali README) digabung menjadi **knowledge pack** yang dimasukkan
ke system prompt agent (ARCHITECTURE.md §3). Agent **hanya boleh memakai fakta dari sini**.

| File | Isi | Sumber |
|---|---|---|
| `01-profil.md` | Profil, keunggulan, sektor klien | aratechnology.id + Portfolio_Aratech.pdf |
| `02-layanan.md` | Layanan (sistem informasi, mobile, cyber security, training, dll.) | aratechnology.id + portofolio |
| `03-produk-portofolio.md` | 13 produk/portofolio dengan URL | Portfolio_Aratech.pdf |
| `04-kompetensi-penelitian.md` | Kompetensi teknologi, R&D, daftar penelitian & proyek | Portfolio_Aratech.pdf |
| `05-harga-promo.md` | Harga yang DIPUBLIKASIKAN (Corevo, training) | aratechnology.id |
| `06-kontak.md` | Kontak resmi & jam operasional | aratechnology.id |
| `07-aturan-konten.md` | Gaya bahasa, klaim terlarang, aturan harga | kebijakan internal |

Sumber mentah: `sources/Portfolio_Aratech.pdf`, crawl aratechnology.id (15 Des 2026, 7 halaman).

**Perlu validasi manusia sebelum dipakai luas:** alamat kantor (website menulis Thamrin dan di satu halaman Sudirman),
harga promo training (bisa berakhir kapan saja), daftar klien di website (hanya terlihat dari logo).

Mengubah file di sini = perubahan knowledge **material** (§6.6): konten yang menunggu approval sebaiknya dicek ulang.
Repo ini **privat**; knowledge ini adalah informasi publik perusahaan (website + portofolio pemasaran), sehingga boleh
dikirim ke model konten (DeepSeek/kenari). Data customer tetap **tidak boleh** ke model selain Claude.
