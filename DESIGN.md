# DESIGN: Product-to-Video-Prompt Pipeline

Dokumen ini menjelaskan cara membangun sistem yang dijabarkan di `PRD.md`.

## 1. Arsitektur

```
CLI (main.py)          Web UI (web/app.py, FastAPI + Jinja + HTMX)
        \                /
         services.py      ← satu-satunya pintu masuk logika bisnis
        /    |     \      \
 scraper.py  images.py  generator.py  jobs.py (job latar belakang)
                          |
                      schema.py (validasi VideoPlan)
 db.py          PostgreSQL: products, images, video_prompts, checklist, jobs
 config.py      muat .env, konstanta
```

Alur utama:

```
URL → scraper → db.products → images → db.images
                                  ↓
                   generator (Claude) → schema.validate → db.video_prompts → export JSON
```

Setiap modul punya satu tanggung jawab dan tidak saling mengimpor selain lewat dataclass di `models.py`. CLI dan web hanya memanggil fungsi di `services.py`; tidak ada logika bisnis di `main.py` maupun di route web.

## 2. Struktur folder

```
project/
├── main.py
├── config.py
├── models.py          # dataclass ProductData
├── services.py        # logika bisnis bersama CLI dan web
├── jobs.py            # job latar belakang (1 worker)
├── db.py
├── scraper.py
├── images.py
├── generator.py
├── schema.py
├── prompts/
│   └── video_plan_system.txt
├── web/
│   ├── app.py          # FastAPI, route tipis yang memanggil services.py
│   ├── templates/
│   │   ├── base.html
│   │   ├── products_list.html
│   │   ├── product_new.html
│   │   ├── product_detail.html
│   │   ├── prompt_view.html
│   │   └── partials/
│   │       ├── job_status.html
│   │       ├── checklist.html
│   │       └── copy_block.html
│   └── static/
│       ├── style.css
│       ├── htmx.min.js  # disimpan lokal, tanpa CDN
│       └── copy.js      # tombol Copy (navigator.clipboard)
├── tests/
│   ├── test_db.py
│   ├── test_schema.py
│   ├── test_generator.py
│   ├── test_url_parse.py
│   └── test_web.py
├── data/               # dibuat saat runtime, di-.gitignore
│   ├── images/
│   ├── exports/
│   └── logs/
├── requirements.txt
├── .env.example
├── .gitignore
├── PRD.md
├── DESIGN.md
├── AGENTS.md
└── README.md
```

## 3. Skema database (PostgreSQL)

Koneksi lewat `DATABASE_URL` (env). `db.py` membungkus psycopg dengan `Cursor`/`Connection` kecil sehingga SQL lama tetap valid: placeholder `?` diterjemahkan ke `%s`, dan `cursor.lastrowid` diisi lewat `RETURNING id`. `INSERT OR IGNORE` / `INSERT OR REPLACE` di era SQLite sudah ditulis ulang menjadi `ON CONFLICT ... DO NOTHING` / `DO UPDATE`.

```sql
CREATE TABLE products (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  source        TEXT NOT NULL,             -- 'shopee' | 'manual'
  shop_id       TEXT,
  item_id       TEXT,
  url           TEXT,
  name          TEXT NOT NULL,
  price         INTEGER,                   -- rupiah
  price_before  INTEGER,
  sold          INTEGER,
  rating        REAL,
  rating_count  INTEGER,
  description   TEXT,
  shop_name     TEXT,
  affiliate_url TEXT,                      -- diisi manual
  tiktok_product_id TEXT,                  -- Product ID dari modal Showcase products
  tiktok_link_title TEXT,                  -- judul link keranjang kuning (maks 30 char)
  status        TEXT NOT NULL DEFAULT 'new',   -- new|prompted|video_done|posted
  scraped_at    TEXT NOT NULL,             -- ISO 8601
  UNIQUE (shop_id, item_id)
);

CREATE TABLE images (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  position    INTEGER NOT NULL,            -- 1..6
  remote_url  TEXT,
  local_path  TEXT,
  UNIQUE (product_id, position)
);

CREATE TABLE video_prompts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  version     INTEGER NOT NULL,
  style       TEXT,
  duration    INTEGER,
  model       TEXT,
  plan_json   TEXT NOT NULL,               -- VideoPlan tervalidasi
  created_at  TEXT NOT NULL,
  UNIQUE (product_id, version)
);
```

Tabel tambahan untuk web UI:

```sql
CREATE TABLE checklist (
  product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  step        TEXT NOT NULL,               -- clips|voiceover|edited|uploaded
  done        INTEGER NOT NULL DEFAULT 0,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (product_id, step)
);

CREATE TABLE jobs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,               -- scrape|generate
  product_id  INTEGER,                     -- NULL sampai scrape selesai
  payload     TEXT,                        -- JSON argumen (url, style, duration)
  status      TEXT NOT NULL DEFAULT 'queued',  -- queued|running|done|failed
  message     TEXT,                        -- pesan hasil atau error
  created_at  TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE scheduled_posts (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id    INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  batch_id      TEXT NOT NULL,             -- batch_YYYYmmdd_HHMMSS_xxxx
  slot_no       INTEGER NOT NULL,
  scheduled_time TEXT NOT NULL,            -- 'YYYY-MM-DD HH:MM' waktu lokal
  caption       TEXT NOT NULL,
  video_path    TEXT NOT NULL,             -- final.mp4 atau variations/slot_N.mp4
  tiktok_product_id TEXT,
  tiktok_link_title TEXT,
  post_mode     TEXT NOT NULL DEFAULT 'schedule',  -- schedule|post|draft
  status        TEXT NOT NULL DEFAULT 'pending',   -- pending|posting|scheduled|posted|draft|failed|cancelled
  result_message TEXT,
  created_at    TEXT NOT NULL,
  executed_at   TEXT
);
```

Catatan:
- Foreign key selalu aktif (PostgreSQL default), tidak ada `PRAGMA`.
- Saat server mulai, job berstatus `running` dari sesi sebelumnya ditandai `failed` dengan pesan "dihentikan saat server mati".
- Status produk mengikuti checklist (lihat bagian 9B).
- Untuk produk manual, `shop_id` dan `item_id` bernilai NULL; PostgreSQL mengizinkan banyak NULL pada UNIQUE, jadi produk manual tidak bentrok.
- `version` dihitung `MAX(version)+1` per produk di dalam satu transaksi.

## 4. Model data (`models.py`)

```python
@dataclass
class ProductData:
    source: str
    name: str
    url: str | None = None
    shop_id: str | None = None
    item_id: str | None = None
    price: int | None = None
    price_before: int | None = None
    sold: int | None = None
    rating: float | None = None
    rating_count: int | None = None
    description: str | None = None
    shop_name: str | None = None
    image_urls: list[str] = field(default_factory=list)
```

`VideoPlan` adalah `dict` yang divalidasi di `schema.py` (lihat PRD bagian 8). Tidak perlu kelas khusus.

## 5. Scraper (`scraper.py`)

Antarmuka:

```python
def parse_shopee_url(url: str) -> tuple[str, str]:
    """Kembalikan (shop_id, item_id). Raise ValueError jika format tidak dikenal."""

def scrape_product(url: str, headless: bool = True) -> ProductData:
    """Buka halaman, tangkap data, kembalikan ProductData. Raise ScrapeError jika gagal."""
```

Strategi berurutan:
1. **Tangkap response jaringan.** Pasang `page.on("response", handler)` sebelum `goto`. Handler menyimpan response JSON yang URL-nya mengandung `/api/v4/` dan isinya memuat objek item (cari kunci seperti `item`, `data`, `name`, `price`, `historical_sold`, `item_rating`). Ekstrak:
   - nama: `name`
   - harga: `price` atau `price_min` (dibagi 100000 bila nilainya dalam format mikro-rupiah Shopee; verifikasi saat implementasi)
   - terjual: `historical_sold`
   - rating: `item_rating.rating_star`, jumlah: `item_rating.rating_count[0]`
   - gambar: daftar `images` (hash) dibentuk menjadi `https://down-id.img.susercontent.com/file/<hash>`
2. **Fallback meta tag.** Jika langkah 1 tidak menghasilkan nama, baca `og:title`, `og:image`, `og:description`.
3. **Gagal.** Jika nama tetap kosong, raise `ScrapeError` dengan saran memakai `add-manual`.

Perilaku browser:
- `launch_persistent_context` dengan folder `data/browser_profile/` supaya cookie bertahan.
- Locale `id-ID`, timezone `Asia/Jakarta`, viewport desktop standar.
- Tunggu `networkidle` dengan batas 20 detik, lalu tunggu tambahan 2 detik untuk request lambat.
- Jeda acak 3 sampai 8 detik antar produk (`random.uniform`).
- Jika halaman menampilkan captcha atau halaman login (deteksi dari URL atau teks), berhenti dan beri pesan agar pengguna menyelesaikannya manual dengan `--headed`.
- Struktur JSON Shopee bisa berubah. Letakkan semua pemetaan field di satu fungsi `_extract_from_payload(payload)` supaya mudah diperbaiki.

## 6. Unduh gambar (`images.py`)

```python
def download_images(product_id: int, urls: list[str], limit: int = 6) -> list[Path]:
```

- Simpan ke `data/images/<product_id>/NN.jpg`.
- Memakai `httpx` dengan timeout 15 detik dan satu kali retry.
- Lewati file yang sudah ada.
- Kegagalan satu gambar tidak membatalkan yang lain; catat ke log.

## 7. Generator (`generator.py`)

```python
def generate_video_plan(product: dict, image_files: list[str], style: str, duration: int) -> dict:
```

Langkah:
1. Bangun pesan pengguna berisi data produk sebagai JSON (hanya field fakta) dan daftar nama file gambar yang tersedia.
2. Kirim ke Claude API dengan system prompt dari `prompts/video_plan_system.txt`. Model dibaca dari `CLAUDE_MODEL` (default `claude-sonnet-5-5`), `max_tokens` 2000, temperature 0.8.
3. Minta model membalas **hanya JSON**. Ekstrak objek JSON dari teks (potong dari `{` pertama sampai `}` terakhir).
4. Validasi dengan `schema.validate_plan(plan, available_images, duration)`.
5. Jika gagal validasi, kirim ulang dengan daftar error (maksimal 2 retry). Setelah itu raise `GenerationError`.

Isi `video_plan_system.txt` (poin wajib):
- Peran: penulis skrip video affiliate pendek bergaya faceless untuk TikTok.
- Gunakan hanya fakta dari data produk. Jangan mengarang testimoni, pengalaman pribadi, klaim kesehatan, perbandingan merek, atau fungsi yang tidak ada di deskripsi.
- Faceless: tidak ada wajah atau orang yang jelas terlihat dalam `flow_prompt`.
- Scene pertama memakai foto produk pertama sebagai `product_photo`; pertahankan kemasan, merek, warna, label, teks cetak, bentuk, dan komposisi. Jangan generasikan ulang produk.
- Campur `product_photo` (untuk gambar asli produk) dan `ai_clip` (untuk suasana/b-roll, bukan demo produk).
- Tiap scene maksimal 8 detik, jumlah durasi sama dengan target.
- `flow_prompt` ditulis dalam bahasa Inggris, spesifik (subjek, latar, pencahayaan, gerak kamera), format vertikal 9:16.
- `voiceover`, `on_screen_text`, `caption`, `cta` dalam bahasa Indonesia santai, sesuai `style`.
- Isi `claims_used` untuk setiap angka atau fitur yang disebut.
- `disclosure` selalu `{"ai_generated": true, "affiliate": true}`.
- Balas hanya dengan satu objek JSON sesuai skema.

## 8. Validasi (`schema.py`)

Fungsi `validate_plan(plan, available_images, target_duration) -> list[str]` mengembalikan daftar pesan error (kosong berarti valid). Cek:
- Semua kunci wajib ada dan bertipe benar.
- `aspect_ratio == "9:16"`.
- Jumlah scene 3 sampai 7, `scene_no` berurutan dari 1.
- Tiap `duration_sec` bilangan bulat 1 sampai 8.
- Jumlah `duration_sec` sama dengan `total_duration_sec`, dan `total_duration_sec` dalam rentang target ±3 detik.
- `visual_type` salah satu nilai valid; `product_photo` wajib punya `reference_image` yang ada di `available_images`.
- `hook` maksimal 12 kata, `on_screen_text` maksimal 8 kata per scene.
- `disclosure.ai_generated` dan `disclosure.affiliate` bernilai `true`.
- `claims_used` tidak kosong bila voiceover memuat angka.
- Larangan kata tertentu pada voiceover/caption (pemeriksaan sederhana tanpa mengandalkan model): "sudah kupakai", "sudah aku pakai", "aku coba", "terbukti menyembuhkan", "paling bagus se-Indonesia". Daftar ada di konstanta dan mudah ditambah.

## 9. CLI (`main.py`, memakai `argparse` atau `typer`)

| Perintah | Fungsi |
|---|---|
| `init` | Buat folder `data/` dan skema database |
| `scrape <url> [<url>...]` | Scrape dan simpan; `--file urls.txt`, `--headed`, `--refresh` |
| `add-manual` | Tambah produk manual; opsi `--name --price --sold --rating --desc --images a.jpg,b.jpg` |
| `generate <id>` | Buat prompt; `--style santai`, `--duration 24`; `--all-new` untuk semua produk berstatus `new` |
| `list` | Tabel produk (id, nama, harga, terjual, status, versi prompt terakhir) |
| `show <id>` | Cetak data produk dan JSON prompt versi terbaru; `--version N` |
| `export <id>` / `export --all` | Tulis JSON ke `data/exports/` |
| `status <id> <status>` | Ubah status |
| `set-affiliate <id> <url>` | Simpan link affiliate untuk produk |
| `serve` | Jalankan web UI di `127.0.0.1:8000`; opsi `--port` |

Kode keluar: 0 sukses, 1 kesalahan pengguna (argumen/data), 2 kegagalan eksternal (jaringan, API, scraping).

## 9A. Layer layanan (`services.py`)

Semua fitur lewat fungsi berikut. CLI dan web hanya memanggilnya.

```python
ingest_url(url: str, refresh: bool = False) -> int                  # product_id
add_manual_product(data: dict, image_paths: list[Path]) -> int
generate_prompt(product_id: int, style: str, duration: int) -> int  # nomor versi
list_products(status: str | None = None, q: str | None = None) -> list[dict]
get_product(product_id: int) -> dict                                # termasuk gambar, versi, checklist
get_prompt(product_id: int, version: int | None = None) -> dict
export_prompt(product_id: int, version: int | None = None) -> Path
set_status(product_id: int, status: str) -> None
set_affiliate(product_id: int, url: str) -> None
toggle_checklist(product_id: int, step: str, done: bool) -> dict    # mengembalikan status produk terbaru
```

Aturan sinkronisasi checklist → status:
- `generate_prompt` pertama: `new` → `prompted`.
- `edited` dicentang: status `video_done`. Centang dilepas: kembali ke `prompted`.
- `uploaded` dicentang: status `posted`. Centang dilepas: kembali ke `video_done` bila `edited` masih tercentang, kalau tidak ke `prompted`.
- `clips` dan `voiceover` hanya penanda, tidak mengubah status.

### Job latar belakang (`jobs.py`)

```python
def submit(kind: str, fn: Callable, payload: dict) -> int   # job_id
def get(job_id: int) -> dict
```

- `ThreadPoolExecutor(max_workers=1)`: scrape dan generate berjalan satu per satu, sehingga hanya ada satu sesi Playwright.
- Pembungkus mencatat `running` → `done` atau `failed` ke tabel `jobs`, dengan `message` berisi hasil atau error yang bisa ditindaklanjuti (error kustom diubah jadi satu kalimat).
- Scrape banyak URL = satu job per URL, dengan jeda acak antar job (sesuai aturan scraping sopan).
- Playwright memakai API sinkron di dalam thread worker.

## 9B. Web UI (`web/app.py`)

Stack: FastAPI, Jinja2 (autoescape aktif), HTMX (file lokal), CSS sederhana tanpa build step. Tidak ada framework JS; satu file kecil `copy.js` untuk tombol Copy.

### Route

| Method | Path | Fungsi |
|---|---|---|
| GET | `/` | Daftar produk; query `?status=` dan `?q=` |
| GET | `/products/new` | Form: tab "URL Shopee" dan tab "Manual" |
| POST | `/products/new/urls` | Terima textarea URL (satu per baris), buat satu job per URL, tampilkan daftar job |
| POST | `/products/new/manual` | Form manual + unggah gambar (`multipart/form-data`) |
| GET | `/products/{id}` | Detail produk, galeri, form affiliate, tombol Generate, versi prompt, checklist |
| POST | `/products/{id}/affiliate` | Simpan link affiliate (HTMX, ganti fragmen) |
| POST | `/products/{id}/generate` | Buat job generate (form: style, duration); kembalikan fragmen status job |
| GET | `/jobs/{job_id}` | Fragmen status job; HTMX polling tiap 2 detik sampai `done`/`failed` |
| GET | `/products/{id}/prompts/{version}` | Halaman hasil prompt |
| GET | `/products/{id}/prompts/{version}.json` | Unduh JSON |
| POST | `/products/{id}/checklist/{step}` | Toggle centang; kembalikan fragmen checklist + badge status |
| GET | `/images/{product_id}/{filename}` | Sajikan gambar dari `data/images/` (validasi path agar tidak keluar folder) |
| GET | `/videos/{product_id}/{version}/{filename}` | Sajikan video dari `data/videos/` (validasi path) |
| GET | `/schedules` | Antrean jadwal post TikTok Studio + status login |
| POST | `/products/{id}/tiktok-info` | Simpan `tiktok_product_id` + `tiktok_link_title` |
| POST | `/products/{id}/schedule` | Buat batch jadwal (slot, waktu mulai, interval, mode) |
| POST | `/schedules/{id}/execute` | Jalankan upload satu jadwal lewat job background |
| POST | `/schedules/{id}/cancel` | Batalkan jadwal berstatus `pending` |
| GET | `/schedules/{id}/row` | Fragmen baris tabel (HTMX polling) |
| POST | `/tiktok/login` | Buka jendela Chromium login TikTok (job); jendela tetap terbuka sampai pengguna menutupnya |
| GET | `/schedules/login-status` | Fragmen badge status sesi + jam pengecekan |

### TikTok Studio (jadwal post)

`tiktok_uploader.py` mengotomatiskan `https://www.tiktok.com/tiktokstudio/upload` dengan sesi `.tiktok_session.json`:

1. `input[type=file]` diisi `final.mp4`; tunggu editor Draft.js muncul.
2. Caption diketik ke `div[contenteditable=true]` (baris baru = `Shift+Enter`).
3. Label konten AI diaktifkan bila toggle tersedia (no-op jika tidak ada).
4. Tautan produk: tombol `Tambah` → modal "Tambah tautan" (Jenis: Produk) → `Berikutnya` → tab "Produk etalase" → pilih baris `tiktok_product_id`. Jika etalase kosong, upload lanjut tanpa tautan dan `product_linked=false`.
5. `Waktu posting`: radio `Jadwalkan` (klik label, input radio tersembunyi) → kalender `.scheduled-picker` (`.month-title` + `.day-span-container .day.valid`) → timepicker jam/menit.
6. Submit: `Jadwal` / `Posting` / `Simpan draf` sesuai `post_mode`.

`services.create_schedule_batch` memilih `final.mp4` per versi yang tersedia; slot berlebih memakai versi terakhir + variasi `ffmpeg` (`create_video_variation`, micro speed shift + metadata) di `variations/slot_N.mp4`. Caption per slot dari `generator.generate_caption_options`.

### Sesi TikTok (`.tiktok_session.json`)

- Bot memakai sesi Playwright sendiri, bukan cookie Chrome pengguna.
- `launch_tiktok_login` membuka jendela dan **tidak menutupnya sendiri**; loop berjalan sampai pengguna menutup jendela (atau timeout 600s). Sesi disimpan setiap kali cookie berubah.
- Simpan sesi atomik: tulis `<file>.tmp` lalu `os.replace`, supaya pembaca lain tidak melihat file setengah jadi. Bila file gagal dibaca, `_new_context` lanjut tanpa sesi lama.
- `TIKTOK_HEADLESS=1` di `.env` menjalankan browser tanpa jendela (captcha tidak bisa diselesaikan manual).

### Perilaku UI

- **Daftar produk:** tabel dengan thumbnail, nama (tautan ke detail), harga (format `Rp 1.234.567`), terjual, rating, badge status berwarna, jumlah versi.
- **Tambah produk:** setelah submit URL, tampil daftar job dengan status; ketika `done`, nama produk menjadi tautan ke detail. Jika `failed`, tampil pesan dan tautan "Isi manual".
- **Detail produk:** tombol Generate memakai `hx-post`, respons berupa fragmen yang berpolling ke `/jobs/{id}`. Saat `done`, HTMX mengirim header `HX-Redirect` ke halaman hasil versi baru.
- **Hasil prompt:** satu kartu per scene (foto referensi di kiri; `flow_prompt`, gerak kamera, teks layar, voice over di kanan, masing-masing dengan tombol Copy). Di bawahnya blok caption + hashtag + CTA (satu tombol Copy untuk keseluruhan), daftar `claims_used`, dan pengingat label AI + affiliate. Pemilih versi di bagian atas. Tombol "Copy semua flow_prompt" menggabungkan prompt berurutan dengan penomoran scene.
- **Scene `product_photo`:** tampilkan foto referensinya besar dan tandai "pakai foto asli, tidak perlu generate di Flow".
- **Tombol Copy:** `copy.js` membaca atribut `data-copy` dan memakai `navigator.clipboard.writeText`; ubah label menjadi "Tersalin" selama 1,5 detik. Sediakan fallback `textarea` + `execCommand('copy')`.
- **Checklist:** empat kotak centang dengan `hx-post`; badge status di header diperbarui dari respons yang sama.
- Pesan kesalahan ditampilkan sebagai banner di atas halaman, bukan halaman error mentah.

### Keamanan lokal

- Server dijalankan dengan `uvicorn` pada `host="127.0.0.1"`; tidak pernah `0.0.0.0`.
- Middleware menolak request jika header `Host` bukan `127.0.0.1` atau `localhost` (mitigasi DNS rebinding).
- Unggahan gambar: izinkan hanya `.jpg/.jpeg/.png/.webp`, maksimal 10 MB per file, nama file dibuat ulang (`NN.ext`), bukan dari input pengguna.
- Route gambar memverifikasi path hasil resolusi berada di dalam `data/images/`.
- Tidak menampilkan `ANTHROPIC_API_KEY` di UI atau log.

## 10. Konfigurasi

`.env.example`:

```
ANTHROPIC_API_KEY=
CLAUDE_MODEL=claude-sonnet-5-5
DATABASE_URL=postgresql://postgres@127.0.0.1:5432/bot_affiliate
DATA_DIR=./data
SCRAPE_DELAY_MIN=3
SCRAPE_DELAY_MAX=8
MAX_IMAGES=6
WEB_PORT=8000
```

`config.py` memuat `.env` dengan `python-dotenv`, menyediakan nilai default, dan memberi error jelas bila `ANTHROPIC_API_KEY` kosong saat generate dipanggil (bukan saat impor).

Tes memakai database `<nama>_testing` (default `bot_affiliate_testing`, bisa ditimpa `TEST_DATABASE_URL`). `tests/conftest.py` mengarahkan `config.DATABASE_URL` ke sana dan mengosongkan tabel sebelum tiap tes.

## 11. Logging dan error

- `logging` standar ke file `data/logs/app.log` (rotasi 1 MB × 3) dan ringkasan ke terminal.
- Error khusus: `ScrapeError`, `GenerationError`, `ValidationError`. CLI menangkapnya dan mencetak satu baris pesan yang menjelaskan tindakan berikutnya.
- Jangan pernah mencetak API key.

## 12. Pengujian

- `test_url_parse.py`: variasi URL Shopee valid dan tidak valid.
- `test_db.py`: skema, unik `(shop_id, item_id)`, versi prompt bertambah, produk manual ganda tidak bentrok.
- `test_schema.py`: plan valid lolos; setiap aturan validasi punya satu kasus gagal.
- `test_generator.py`: klien Claude ditiru (mock). Kasus: respons valid, respons JSON rusak lalu diperbaiki pada retry, respons tidak valid terus-menerus sehingga raise `GenerationError`.
- `test_web.py`: `fastapi.testclient.TestClient` dengan database sementara dan `services` yang ditiru bila perlu. Kasus: daftar produk tampil, tambah manual dengan gambar, header `Host` asing ditolak (400), generate membuat job lalu status berubah, toggle checklist mengubah status produk sesuai aturan 9A, route gambar menolak path traversal (`../`), tombol Copy memuat teks yang benar di atribut `data-copy`.
- Scraper tidak diuji terhadap situs asli. Uji `_extract_from_payload` dengan payload contoh yang disimpan di `tests/fixtures/`.

## 13. Dependensi

```
playwright
httpx
anthropic
python-dotenv
pytest
fastapi
uvicorn
jinja2
python-multipart   # untuk unggah gambar
typer   # opsional; boleh argparse
rich    # opsional untuk tabel di terminal
```

Setelah `pip install -r requirements.txt`, jalankan `playwright install chromium`.

## 14. Pengembangan lanjutan (di luar versi ini)

- Ambil produk dari dashboard Shopee Affiliate atau Open API sebagai ganti scraping.
- Panggil Veo via Gemini API untuk generate klip otomatis.
- Rakit video dengan FFmpeg + TTS + subtitle.
- Autentikasi dan hosting, bila suatu saat dipakai dari perangkat lain.
