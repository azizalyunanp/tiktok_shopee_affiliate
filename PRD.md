# PRD: Product-to-Video-Prompt Pipeline

## 1. Ringkasan

Tool lokal (CLI dan web UI) yang mengambil data dan foto produk marketplace (Shopee), lalu memakai Claude API untuk menghasilkan **JSON prompt video faceless** per produk. Semua data produk dan hasil prompt disimpan di database PostgreSQL dan bisa diekspor ke file JSON.

Pembuatan video dilakukan **manual** oleh pengguna di Google Flow (langganan Google AI Pro). Tool ini hanya menyiapkan bahan: data produk, foto referensi, dan prompt per scene. Web UI lokal dipakai untuk mengelola produk, menyalin prompt per scene ke Flow, dan melacak progres produksi.

## 2. Masalah

- Membuat skrip, prompt klip, caption, dan hashtag untuk tiap produk memakan waktu.
- Generate video di Flow dilakukan manual, jadi pengguna butuh prompt yang siap copy-paste dan konsisten.
- Data produk dan prompt yang sudah dibuat perlu tersimpan supaya tidak mengulang produk yang sama.

## 3. Tujuan

- G1: Dari satu URL produk, hasilkan data produk + foto + satu paket prompt video siap pakai dalam satu perintah.
- G2: Simpan semuanya di PostgreSQL, dengan riwayat versi prompt per produk.
- G3: Output prompt mudah dipakai manual: tiap scene punya prompt Flow (Inggris), teks layar, dan voice over (Indonesia).
- G4: Output hanya memakai fakta dari data produk, tanpa testimoni atau klaim buatan.

## 4. Bukan tujuan (non-goals)

- Tidak generate video (tidak memanggil Veo/Flow, tidak ada otomasi browser ke Flow).
- Tidak posting ke TikTok, Threads, atau platform lain.
- Tidak membuat link affiliate otomatis. Link affiliate diisi manual oleh pengguna.
- Tidak scraping massal. Skala target: puluhan produk per hari.
- Tidak ada hosting publik, login multi-user, atau akses dari luar komputer sendiri. Web UI hanya berjalan lokal (`127.0.0.1`).

## 5. Pengguna

Satu pengguna: kreator affiliate yang menjalankan tool di komputer sendiri lewat terminal dan browser.

## 6. User stories

1. Sebagai pengguna, aku memasukkan URL produk Shopee dan mendapat data produk (nama, harga, terjual, rating, deskripsi) tersimpan di database.
2. Sebagai pengguna, foto produk terunduh ke folder lokal supaya bisa kupakai sebagai gambar referensi di Flow.
3. Sebagai pengguna, aku menjalankan generate dan mendapat JSON berisi hook, scene-scene, caption, hashtag, dan CTA.
4. Sebagai pengguna, aku bisa generate ulang prompt untuk produk yang sama dengan gaya berbeda tanpa kehilangan versi lama.
5. Sebagai pengguna, kalau scraping gagal atau diblokir, aku bisa memasukkan data produk secara manual dan tetap lanjut ke generate.
6. Sebagai pengguna, aku bisa mengekspor semua prompt ke file JSON atau melihat satu per satu di terminal.
7. Sebagai pengguna, aku bisa menandai status produk: `new`, `prompted`, `video_done`, `posted`.
8. Sebagai pengguna, aku menempel satu atau banyak URL Shopee di browser dan melihat progres scrape tanpa membuka terminal.
9. Sebagai pengguna, aku melihat tiap scene sebagai kartu dengan foto referensi dan tombol Copy untuk prompt Flow, voice over, dan caption, supaya tinggal tempel ke Flow.
10. Sebagai pengguna, aku mencentang checklist produksi (klip, voice over, edit, upload) dan status produk ikut berubah.

## 7. Kebutuhan fungsional

### FR-1 Ingest produk
- Input: satu atau banyak URL Shopee (argumen CLI atau file `urls.txt`).
- Ekstrak `shop_id` dan `item_id` dari URL (format `...-i.<shop_id>.<item_id>`).
- Ambil data lewat Playwright dengan menangkap response JSON halaman produk. Fallback: meta tag `og:title`, `og:image`, `og:description`.
- Data yang disimpan: nama, harga, harga coret (jika ada), jumlah terjual, rating, jumlah rating, deskripsi, daftar URL gambar, nama toko, URL asli, waktu scrape.
- Jangan simpan ulang produk yang sudah ada (kunci unik `shop_id + item_id`), kecuali ada flag `--refresh`.

### FR-2 Unduh gambar
- Unduh maksimal 6 gambar per produk ke `data/images/<product_id>/` dengan nama `01.jpg`, `02.jpg`, dan seterusnya.
- Catat path lokal di database.

### FR-3 Input manual
- Perintah `add-manual` menerima nama, harga, terjual, rating, deskripsi, dan daftar path/URL gambar, lalu menyimpannya sebagai produk dengan `source = manual`.

### FR-4 Generate prompt video
- Memanggil Claude API dengan data produk dan menghasilkan satu objek JSON sesuai skema di bagian 8.
- Tiap scene maksimal 8 detik (batas klip Veo). Total durasi 15 sampai 30 detik.
- Opsi gaya lewat flag: `--style` (contoh: `santai`, `informatif`, `storytelling`) dan `--duration`.
- Output divalidasi terhadap skema. Jika tidak valid, ulangi maksimal 2 kali dengan pesan error ke model, lalu gagal dengan pesan jelas.
- Setiap generate membuat **baris baru** di tabel `video_prompts` (versi bertambah), tidak menimpa.

### FR-5 Batasan konten (guardrail)
- Narasi dan caption hanya boleh memakai fakta yang ada di data produk (terjual, rating, harga, fitur dari deskripsi).
- Dilarang membuat testimoni pengalaman pribadi ("sudah kupakai sebulan"), klaim medis/kesehatan, perbandingan dengan merek lain, atau demo fungsi yang tidak ada di deskripsi.
- Output wajib memuat daftar `claims_used` yang menunjuk fakta sumber, untuk memudahkan pengecekan.
- Output wajib memuat penanda disclosure: konten AI dan konten affiliate.

### FR-6 Ekspor dan lihat
- `list`: tampilkan produk dan status.
- `show <id>`: tampilkan data produk + prompt terbaru.
- `export`: tulis JSON ke `data/exports/<product_id>_v<n>.json`, atau satu file gabungan dengan `--all`.

### FR-7 Status
- `status <id> <status>` mengubah status produk. Status valid: `new`, `prompted`, `video_done`, `posted`.
- Status otomatis jadi `prompted` setelah generate pertama berhasil.

### FR-8 Web UI (lokal)
- Dijalankan dengan `python main.py serve`, hanya bind ke `127.0.0.1:8000`.
- Halaman:
  1. **Daftar produk** (`/`): tabel dengan foto kecil, nama, harga, terjual, rating, status, jumlah versi prompt; filter status dan pencarian nama.
  2. **Tambah produk** (`/products/new`): tempel satu atau banyak URL Shopee (satu per baris) untuk memicu scrape, atau tab form input manual termasuk unggah gambar.
  3. **Detail produk** (`/products/<id>`): galeri foto, data produk, kolom link affiliate (simpan langsung), pilihan gaya dan durasi, tombol **Generate prompt**, daftar versi prompt, dan checklist produksi.
  4. **Hasil prompt** (`/products/<id>/prompts/<version>`): kartu per scene berisi foto referensi, `flow_prompt` dengan tombol **Copy**, gerak kamera, teks layar, dan voice over dengan tombol Copy. Ada blok caption + hashtag + CTA dengan tombol Copy, daftar `claims_used`, pemilih versi, dan tombol Unduh JSON.
- **Checklist produksi** per produk: `klip selesai`, `voice over`, `diedit`, `diupload`. Status produk mengikuti: `new` → `prompted` (setelah generate) → `video_done` (saat `diedit` dicentang) → `posted` (saat `diupload` dicentang). Menghapus centang mengembalikan status ke tahap sebelumnya.
- Scrape dan generate berjalan sebagai job latar belakang. UI menampilkan status (`queued`, `running`, `done`, `failed`) lewat polling dan pesan error yang jelas.
- Halaman hasil prompt menampilkan pengingat: beri label AI-generated dan tanda konten affiliate saat upload.
- Semua fitur CLI tetap tersedia. CLI dan web memakai layer layanan yang sama.

## 8. Skema output JSON (video plan)

```json
{
  "product_id": 12,
  "video_title": "string",
  "aspect_ratio": "9:16",
  "total_duration_sec": 24,
  "hook": "string, kalimat pembuka maksimal 12 kata",
  "scenes": [
    {
      "scene_no": 1,
      "duration_sec": 4,
      "visual_type": "product_photo | ai_clip",
      "reference_image": "01.jpg | null",
      "flow_prompt": "string (Inggris), deskripsi visual untuk Flow, tanpa wajah/orang yang terlihat jelas",
      "camera_motion": "string, contoh: slow zoom in",
      "on_screen_text": "string, maksimal 8 kata",
      "voiceover": "string (Indonesia)"
    }
  ],
  "voiceover_full": "string, gabungan voiceover semua scene",
  "caption": "string",
  "hashtags": ["string"],
  "cta": "string",
  "disclosure": { "ai_generated": true, "affiliate": true },
  "claims_used": [
    { "claim": "string", "source_field": "sold | rating | price | description" }
  ]
}
```

Aturan skema:
- `scenes` berisi 3 sampai 7 elemen; jumlah `duration_sec` harus sama dengan `total_duration_sec`.
- `visual_type = product_photo` wajib punya `reference_image` yang ada di folder gambar produk.
- Scene pertama selalu memakai foto produk pertama sebagai `product_photo`; prompt mewajibkan pelestarian bentuk, kemasan, merek, warna, label, dan teks cetak, tanpa reka ulang oleh AI.
- `flow_prompt` untuk `ai_clip` tidak boleh menampilkan produk melakukan sesuatu di luar deskripsinya.
- Faceless: tidak ada wajah atau orang yang jelas terlihat. Tangan, siluet, atau objek diperbolehkan.

## 9. Kebutuhan non-fungsional

- Bahasa: Python 3.11+.
- Berjalan lokal di Windows, macOS, atau Linux.
- Web UI hanya bind ke `127.0.0.1` dan menolak request dengan header `Host` non-lokal. Output template di-escape otomatis. Tidak memakai CDN: file JS/CSS disimpan lokal supaya UI jalan offline.
- Rahasia (API key) hanya dari variabel lingkungan atau file `.env`, tidak pernah di-commit.
- Scraping pelan: jeda acak 3 sampai 8 detik antar produk, maksimal 1 sesi browser berjalan.
- Semua kegagalan dicatat ke `data/logs/app.log` dengan pesan yang bisa ditindaklanjuti.
- Idempoten: menjalankan perintah yang sama dua kali tidak membuat data ganda.

## 10. Risiko

| Risiko | Dampak | Mitigasi |
|---|---|---|
| Shopee memblokir atau mengubah struktur halaman | Scraping gagal | Tangkap response JSON + fallback meta tag + mode `add-manual` |
| Output AI memuat klaim tidak benar | Konten menyesatkan, risiko aturan platform | Guardrail FR-5, `claims_used`, review manual sebelum upload |
| Scraping melanggar ketentuan layanan | Akun/IP dibatasi | Skala kecil, tanpa login, jeda acak, hanya baca |
| Biaya API Claude | Biaya tak terduga | Satu panggilan per generate, batasi retry, log jumlah token |
| Job scrape/generate lama membuat UI terasa macet | Pengalaman buruk | Job latar belakang dengan polling status, satu worker agar satu sesi browser |

## 11. Kriteria penerimaan

- AC-1: `python main.py scrape <url>` menyimpan produk dan mengunduh gambar. Menjalankan lagi tidak membuat duplikat.
- AC-2: `python main.py add-manual ...` membuat produk tanpa jaringan.
- AC-3: `python main.py generate <id>` menghasilkan JSON yang lolos validasi skema dan tersimpan di `video_prompts`.
- AC-4: Generate kedua untuk produk yang sama membuat versi 2, versi 1 tetap ada.
- AC-5: `python main.py export --all` menulis file JSON valid.
- AC-6: Respons model yang tidak valid memicu retry, lalu error yang jelas setelah batas retry.
- AC-7: Tes otomatis lulus tanpa jaringan dan tanpa API key (memakai respons tiruan).
- AC-8: `python main.py serve` membuka web UI di `127.0.0.1`; mengakses lewat host lain ditolak.
- AC-9: Dari web, menempel URL memulai job scrape; status job tampil dan berubah menjadi `done` atau `failed` dengan pesan.
- AC-10: Dari halaman detail, tombol Generate membuat versi prompt baru; halaman hasil menampilkan semua scene dengan tombol Copy yang menyalin teks yang benar.
- AC-11: Mencentang `diedit` mengubah status menjadi `video_done`, mencentang `diupload` menjadi `posted`, dan membatalkan centang mengembalikan status.

## 12. Tahapan

1. M1: skema database, layer layanan, input manual, ekspor (CLI).
2. M2: generator prompt + validasi + guardrail.
3. M3: scraper Playwright + unduh gambar.
4. M4: web UI (daftar, tambah, detail, hasil prompt, checklist, job latar belakang).
5. M5: pemolesan, log, README.
