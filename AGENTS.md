# AGENTS.md

Petunjuk untuk agen coding yang mengerjakan repo ini. Baca `PRD.md` (apa yang dibangun) dan `DESIGN.md` (bagaimana membangunnya) sebelum menulis kode. Jika dokumen bertentangan dengan permintaan pengguna, ikuti pengguna dan tandai pertentangannya.

## Proyek

CLI + web UI lokal (Python) yang mengambil data dan foto produk Shopee, lalu memakai Claude API untuk membuat JSON prompt video faceless per scene. Data disimpan di PostgreSQL. Pembuatan video dilakukan manual/diotomatiskan lewat Google Flow. Fitur **jadwal post TikTok Studio** (disetujui eksplisit pengguna) mengunggah `final.mp4` yang sudah ada ke TikTok Studio, menautkan produk Showcase lewat `tiktok_product_id`, dan mengatur jadwal tayang. Bot tidak membuat akun dan tidak melewati captcha.

## Stack

- Python 3.11+
- PostgreSQL (driver `psycopg[binary]`, koneksi via `DATABASE_URL`)
- Playwright (Chromium) untuk scraping
- `httpx` untuk unduh gambar
- `anthropic` SDK untuk Claude API
- FastAPI + Uvicorn + Jinja2 + HTMX (file lokal) untuk web UI
- `pytest` untuk tes

## Perintah

```
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium

python main.py init
python main.py scrape <url>
python main.py add-manual --name "..." --price 100000 --sold 500 --rating 4.8 --desc "..." --images a.jpg
python main.py generate <id> --style santai --duration 24
python main.py export --all
python main.py serve            # web UI di http://127.0.0.1:8000

# TikTok Studio auto-post (butuh login + Product ID Showcase)
python main.py tiktok-login
python main.py set-tiktok <id> --product-id 1737767276926698984 --link-title "Judul Singkat"
python main.py tiktok-schedule <id> --slots 3 --interval 4 --mode schedule
python main.py tiktok-post <post_id>

pytest -q
```

## Urutan pengerjaan

Ikuti milestone di `PRD.md` bagian 12. Selesaikan dan uji satu milestone sebelum lanjut:

1. `models.py`, `config.py`, `db.py`, `services.py`, `main.py` (perintah `init`, `add-manual`, `list`, `show`, `export`, `status`, `set-affiliate`) + `tests/test_db.py`
2. `schema.py`, `prompts/video_plan_system.txt`, `generator.py` + `tests/test_schema.py`, `tests/test_generator.py`
3. `scraper.py`, `images.py` + `tests/test_url_parse.py` dan tes ekstraksi payload dengan fixture
4. Web UI: `jobs.py`, `web/app.py`, template, static, perintah `serve` + `tests/test_web.py`
5. Poles: logging, pesan error, README

## Konvensi kode

- Type hints di semua fungsi publik. Gunakan `from __future__ import annotations`.
- Satu tanggung jawab per modul, sesuai diagram di `DESIGN.md`. Jangan membuat modul baru tanpa alasan jelas.
- Semua logika bisnis ada di `services.py`. `main.py` dan route di `web/app.py` hanya mem-parse input, memanggil `services`, dan menampilkan hasil.
- Web UI: Jinja2 dengan autoescape aktif, HTMX dari file lokal (tanpa CDN), tanpa framework JS dan tanpa build step. Jangan memakai `|safe` pada data produk atau output model.
- Scrape dan generate dari web selalu lewat `jobs.py` (satu worker). Jangan menjalankan Playwright langsung di handler request.
- Tidak ada variabel global yang berubah. Konfigurasi hanya dibaca lewat `config.py`.
- SQL memakai parameter (`?`), tidak pernah f-string dengan input pengguna.
- Aktifkan `PRAGMA foreign_keys = ON` di setiap koneksi database.
- Fungsi menjatuhkan exception khusus (`ScrapeError`, `GenerationError`, `ValidationError`); hanya `main.py` yang mengubahnya menjadi pesan terminal dan kode keluar.
- Kode keluar CLI: 0 sukses, 1 kesalahan pengguna, 2 kegagalan eksternal.
- Pesan untuk pengguna dan komentar penjelasan dalam bahasa Indonesia; nama variabel, fungsi, dan kolom dalam bahasa Inggris.
- Jaga sederhana. Jangan menambah abstraksi, kelas dasar, atau dependensi yang tidak diminta.
- Format dengan `ruff format` dan lint dengan `ruff check` bila tersedia.

## Aturan keamanan dan konten (wajib)

1. **Jangan commit rahasia.** `ANTHROPIC_API_KEY` hanya dari `.env` atau variabel lingkungan. `.env` dan `data/` masuk `.gitignore`. Jangan mencetak key di log atau terminal.
2. **Scraping sopan.** Tanpa login, hanya baca, jeda acak 3 sampai 8 detik antar produk, satu sesi browser. Jangan menambah kemampuan melewati captcha, rotasi IP, atau penyamaran anti-bot. Jika diblokir, berhenti dan arahkan ke `add-manual`.
3. **Otomasi posting hanya TikTok Studio (disetujui pengguna).** Fitur upload/jadwal TikTok Studio boleh ada. Jangan menambah otomasi akun lain (Threads, Shopee, Google Flow posting) atau fitur apa pun yang melewati captcha, membuat akun, atau menyembunyikan bot tanpa persetujuan eksplisit baru.
4. **Guardrail konten tidak boleh dilemahkan.** System prompt dan validator wajib tetap melarang testimoni palsu, pengalaman pribadi yang dikarang, klaim kesehatan, perbandingan merek, dan demo fungsi yang tidak ada di data produk. Output harus memuat `claims_used` dan `disclosure` (AI dan affiliate).
5. Faceless: `flow_prompt` tidak boleh menampilkan wajah atau orang yang jelas terlihat.
6. **Web UI hanya lokal.** Bind ke `127.0.0.1`, tolak header `Host` non-lokal, jangan pernah `0.0.0.0`. Validasi unggahan gambar (ekstensi, maksimal 10 MB) dan path route gambar (cegah path traversal). Jangan menampilkan API key di UI atau log.

## Pengujian

- Tes tidak boleh memerlukan jaringan atau API key. Tiru klien Claude dan gunakan fixture untuk payload scraper.
- Setiap aturan validasi di `schema.py` punya minimal satu tes gagal dan satu tes lolos.
- Web diuji dengan `TestClient` (lihat `DESIGN.md` bagian 12), termasuk penolakan `Host` asing, path traversal, dan aturan checklist → status.
- Jalankan `pytest -q` sebelum menyatakan satu milestone selesai.
- Jangan menguji scraper terhadap situs asli di dalam tes otomatis.

## Hal yang perlu diverifikasi saat implementasi

- Pemetaan field JSON Shopee (harga sering dalam satuan mikro, `historical_sold`, `item_rating`) belum terverifikasi. Simpan semua pemetaan di `_extract_from_payload` dan simpan satu payload contoh di `tests/fixtures/`.
- Nama model Claude default (`claude-sonnet-5-5`) boleh diganti lewat `CLAUDE_MODEL`.
- `htmx.min.js` harus disimpan lokal di `web/static/` (tanpa CDN). Jika agen tidak punya akses jaringan, tulis di README bahwa pengguna perlu menaruh file itu secara manual.

## Definisi selesai

- Semua kriteria penerimaan AC-1 sampai AC-11 di `PRD.md` terpenuhi.
- `pytest -q` lulus.
- `README.md` berisi langkah instalasi, contoh `.env`, dan contoh alur lengkap dari `scrape` sampai `export`.
- Tidak ada rahasia atau data lokal yang masuk repo.

## Saat ragu

Jika sebuah keputusan tidak tercakup di dokumen ini, pilih opsi paling sederhana yang memenuhi `PRD.md`, catat asumsinya di bagian "Asumsi" pada `README.md`, dan lanjut. Hanya berhenti dan bertanya bila keputusannya sulit dibatalkan atau menyentuh aturan keamanan di atas.
