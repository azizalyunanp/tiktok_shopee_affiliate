# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Kreator affiliate perorangan yang menjalankan operasi konten secara lokal lewat browser dan terminal untuk mengelola produk marketplace (Shopee/TikTok), menyusun video faceless, dan menjadwalkan upload ke TikTok Studio.

## Product Purpose

Mengubah data produk dan foto menjadi paket produksi video faceless (JSON prompt per scene untuk Google Flow/Veo, voiceover Indonesia via ElevenLabs, caption, dan hashtag) serta mengelola antrean jadwal tayang otomatis ke TikTok Studio dengan tautan produk Showcase.

Keberhasilan berarti satu pengguna bisa membawa produk dari tahap input/scrape hingga video terunggah dan terjadwal tanpa duplikasi konten, tanpa klaim palsu, dan tanpa mengetik ulang prompt secara manual.

## Positioning

Pipeline produksi affiliate lokal end-to-end (data produk -> prompt scene tervalidasi -> variasi audio/video -> jadwal rolling TikTok Studio) yang berjalan di mesin pengguna sendiri (`127.0.0.1`) dengan kontrol penuh atas data, sesi login, dan guardrail konten.

## Operating Context

- Lingkungan lokal (`http://127.0.0.1:8000` atau port lokal terkonfigurasi), database PostgreSQL (`DATABASE_URL`), dan satu worker antrean (`jobs.py`) untuk tugas Playwright/AI.
- Aset lokal: foto produk di `data/images/<product_id>/`, video hasil render di `data/videos/<product_id>/v<n>/final.mp4`, dan ekspor JSON di `data/exports/`.
- Alat eksternal yang terhubung: Claude API (`ANTHROPIC_API_KEY`), Google Flow/Veo, ElevenLabs (opsional untuk voiceover), dan TikTok Studio (sesi login Playwright lokal).

## Capabilities and Constraints

- **Kapabilitas inti:**
  - Ingest produk via scrape Shopee, input manual, atau impor produk trending.
  - Manajemen galeri foto (atur foto utama, hapus background putih polos).
  - Generasi Video Plan berversi (`v1`, `v2`, ...) lengkap dengan guardrail konten (hanya fakta produk, wajib `claims_used` + disclosure AI & affiliate, visual faceless).
  - Generasi variasi caption TikTok tanpa mengulang generasi video plan.
  - Penjadwalan massal TikTok Studio (AI Schedule Advisor, mode Rolling A -> B -> C, reschedule jadwal gagal, serta toggle otomatis label konten AI).
- **Batasan & keamanan:**
  - Hanya berjalan lokal (`127.0.0.1`, menolak header `Host` non-lokal); tanpa hosting publik atau multi-user auth.
  - Tidak membuat akun otomatis, tidak melewati captcha, dan tidak mengotomatiskan posting di luar TikTok Studio.
  - Tidak mencetak atau menampilkan API key di UI maupun log.

## Evidence on Hand

- Spesifikasi produk & teknis: `PRD.md`, `DESIGN.md`, dan `AGENTS.md`.
- Kode aplikasi & template: `services.py`, `generator.py`, `tiktok_uploader.py`, `web/app.py`, dan `web/templates/`.
- Suite pengujian otomatis: `tests/` (136 tes lulus via `pytest -q`).

## Product Principles

1. **Alur operasional cepat & terstruktur:** setiap layar melayani satu tahap kerja yang jelas (kelola produk, produksi konten, atau eksekusi jadwal).
2. **Fakta & kepatuhan konten:** semua klaim dan label AI/affiliate tervalidasi sebelum masuk tahap produksi atau tayang.
3. **Kontrol lokal penuh:** data, sesi browser, dan eksekusi jadwal tetap berada di komputer pengguna dengan status yang transparan.
4. **Anti-duplikasi jadwal:** penjadwalan mendorong rotasi produk berbeda dan variasi materi agar performa tayang tidak tertekan.
