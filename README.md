# Bot Affiliate TikTok: Shopee & TikTok Shop to Video Prompt Pipeline

CLI dan Web UI lokal (Python) untuk mengelola produk marketplace (**Shopee & TikTok Shop**), memantau produk viral/trending, dan menggunakan AI (Claude API / 9router Gemini) untuk menghasilkan **JSON prompt video faceless vertikal 9:16 per scene** yang siap di-generate manual di Google Flow / Veo.

Semua data produk, galeri gambar, riwayat versi prompt, checklist produksi video, dan job antrean tersimpan di database PostgreSQL (set `DATABASE_URL` di `.env`).

---

## 🌟 Fitur Utama

- **Katalog Trending TikTok Shop Realtime**:
  - Peringkat produk viral di Indonesia lengkap dengan volume terjual, harga diskon, persentase tren penjualan mingguan, dan rating.
  - **20 Kategori Resmi TikTok Shop**: Mulai dari *Kecantikan (Beauty)*, *Parfum & Wewangian (Fragrance)*, *Fashion Wanita/Pria*, *Gadget*, *Perlengkapan Rumah*, *Makanan & Minuman*, hingga *Otomotif* & *Hobi*.
  - **Re-Ranking Dinamis**: Saat memilih kategori tertentu (misal: Parfum), ranking otomatis diurutkan **#1 s/d #20** khusus kategori tersebut.
  - **Pagination Fleksibel**: Pilihan 10, 20, atau 30 produk per halaman untuk "Semua Kategori" maupun per kategori.
  - **1-Click Import**: Tombol instan untuk memasukkan produk trending langsung ke antrean database.

- **Persistent Session TikTok Affiliate**:
  - Perintah `python main.py tiktok-login` membuka browser Chromium resmi untuk login akun affiliate Anda sekali saja (lolos scan QR / OTP / captcha).
  - Sesi tersimpan aman di `.tiktok_session.json` (otomatis diabaikan oleh `.gitignore`).
  - Auto-sync katalog produk via `python main.py tiktok-sync`.

- **Multi-Source Ingestion (Shopee & TikTok Shop)**:
  - Otomatis mendeteksi domain link produk: Shopee (`shopee.co.id`), TikTok Video/Affiliate (`vt.tiktok.com`), dan TikTok Shop (`shop.tiktok.com`).
  - Dilengkapi fitur **Input Manual** (`add-manual`) jika terjadi kendala jaringan atau pembatasan anti-bot.

- **AI Prompt Generator (Faceless 9:16)**:
  - Menghasilkan hook (<12 kata), durasi per scene (1–8 detik sesuai limit Google Flow/Veo), visual prompt sinematik berbahasa Inggris, gerakan kamera, teks layar (<8 kata), narasi voiceover natural (Bahasa Indonesia), caption, dan hashtag rekomendasi.
  - Mendukung Claude API resmi maupun gateway **9router** (Google Gemini 2.5 Pro / Flash).

- **Guardrails Konten Ketat**:
  - Wajib konsep faceless (tanpa wajah manusia nyata yang terlihat jelas).
  - Melarang testimoni fiktif, pengalaman pribadi buatan, atau klaim medis yang tidak tertera pada data produk.
  - Wajib menyertakan sumber klaim fakta (`claims_used`) dan penanda disclosure (`is_ai_generated: true` & `affiliate_disclosure: true`).

- **Web UI Lokal & Checklist Produksi**:
  - Berjalan eksklusif di `127.0.0.1:8000` dengan perlindungan host header.
  - Tombol Copy 1-klik untuk visual prompt dan voiceover per scene.
  - Checklist interaktif (`Clips`, `Voiceover`, `Diedit`, `Diupload`) yang otomatis mensinkronkan status produk (`new` &rarr; `prompted` &rarr; `video_done` &rarr; `posted`).

---

## 📋 Persyaratan Sistem

- Python 3.11+
- PostgreSQL 14+ (lokal atau remote)
- Playwright Chromium
- Koneksi Internet (untuk scraping & API LLM)

---

## 🚀 Instalasi

1. **Clone repositori dan buat virtual environment**:
   ```bash
   python -m venv .venv
   source .venv/bin/activate  # Di Windows: .venv\Scripts\activate
   ```

2. **Pasang dependensi Python**:
   ```bash
   pip install -r requirements.txt
   ```

3. **Pasang browser Playwright Chromium**:
   ```bash
   playwright install chromium
   ```

4. **Siapkan database PostgreSQL**:
   ```bash
   createdb bot_affiliate
   createdb bot_affiliate_testing   # dipakai pytest
   ```

5. **Konfigurasi Environment (`.env`)**:
   Salin `.env.example` ke `.env`:
   ```bash
   cp .env.example .env
   ```
   Atur isi `.env`:
   ```ini
   ANTHROPIC_API_KEY=your_api_key_or_9router_key

   # Jika menggunakan 9router (contoh: Google Gemini 2.5 Pro):
   ANTHROPIC_BASE_URL=https://your-9router-endpoint.com/v1
   CLAUDE_MODEL=gemini-2.5-pro

   DATABASE_URL=postgresql://postgres@127.0.0.1:5432/bot_affiliate

   DATA_DIR=./data
   SCRAPE_DELAY_MIN=3
   SCRAPE_DELAY_MAX=8
   MAX_IMAGES=6
   WEB_PORT=8000
   ```

---

## 📖 Panduan Penggunaan

### 1. Inisialisasi Database
```bash
python main.py init
```

### 2. Hubungkan Akun TikTok Affiliate (Opsional tapi Direkomendasikan)
Buka jendela browser login untuk menyimpan sesi:
```bash
python main.py tiktok-login
```
*Scan QR code atau login dengan akun Anda. Tekan ENTER di terminal setelah berhasil login. Sesi akan tersimpan lokal di `.tiktok_session.json`.*

Tarik katalog produk trending:
```bash
python main.py tiktok-sync --category Fragrance --pages 2
```

### 3. Tambah Produk ke Database
- **Otomatis via URL Shopee / TikTok:**
  ```bash
  python main.py scrape "https://shopee.co.id/product-name-i.12345.67890"
  python main.py scrape "https://vt.tiktok.com/ZSeXYZ123/"
  ```

- **Input Manual (Offline / Tanpa Scraping):**
  ```bash
  python main.py add-manual \
    --name "HMNS Perfume Orgasm EDP 100ml" \
    --price 328000 \
    --price-before 398000 \
    --sold 41200 \
    --rating 4.9 \
    --desc "Aroma floral manis segar Apple, Rose, Vanilla tahan 12 jam." \
    --shop-name "HMNS Official Store" \
    --images "hmns1.jpg,hmns2.jpg"
  ```

### 4. Generate Prompt Video dengan AI
Generate untuk produk spesifik:
```bash
python main.py generate 1 --style santai --duration 24
```
Atau generate semua produk baru yang belum memiliki prompt:
```bash
python main.py generate --all-new --style informatif
```
*Opsi gaya narasi:* `santai`, `informatif`, `storytelling`.

### 5. KaloData Real-Time Trending & AI Review Insights (Opsional)
Jika Anda memiliki KaloData API Key, sistem otomatis mengakses ranking produk trending real-time (omset miliaran rupiah, volume penjualan) serta review pain-points pembeli:
```bash
python main.py kalodata-rank --region ID --limit 10       # Lihat ranking live TikTok Shop ID
python main.py kalodata-import <product_id>               # Impor produk lengkap dengan galeri HD & review insights
```

### 6. Kelola Produk & Ekspor JSON
```bash
python main.py list                            # Daftar semua produk
python main.py show 1                          # Lihat detail dan scene prompt
python main.py set-affiliate 1 "https://vt.tiktok.com/affiliate-link"
python main.py export 1                        # Ekspor ke data/exports/1_v1.json
python main.py export --all                     # Ekspor seluruh prompt aktif
```

### 6. Jalankan Web UI Lokal
```bash
python main.py serve
```
Buka browser di **`http://127.0.0.1:8000`**.
- Akses halaman **🔥 Produk Trending** di `http://127.0.0.1:8000/trending` untuk melihat produk viral, filter 20 kategori, pagination, dan 1-click import.
- Akses **Daftar Produk** untuk mengelola checklist dan menyalin prompt Google Flow / Veo per scene.

---

## 🧪 Menjalankan Tes

Semua pengujian unit dan integrasi dapat dijalankan secara offline tanpa memerlukan API key eksternal:

```bash
pytest -q
```

Tes memakai database `bot_affiliate_testing` (bisa diganti lewat `TEST_DATABASE_URL`), bukan database produksi. `tests/conftest.py` mengosongkan tabel di antara tes.
*(52 unit & integration tests lulus)*

---

## 🔒 Keamanan & Kebijakan Data

1. **Tanpa Akses Jaringan Luar**: Server Web UI terikat eksklusif ke host lokal `127.0.0.1`, menolak host header eksternal untuk mencegah DNS rebinding.
2. **Kerahasiaan Akun**: File `.env`, `.tiktok_session.json`, serta seluruh isi direktori `data/` telah terdaftar di `.gitignore` dan tidak akan ter-commit ke version control.
3. **Scraping Beretika**: Menggunakan delay random 3–8 detik antar permintaan untuk menghargai beban server marketplace.
