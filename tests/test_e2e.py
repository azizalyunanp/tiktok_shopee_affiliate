from __future__ import annotations

import os
import subprocess
import time
import pytest
from playwright.sync_api import sync_playwright

import config
import db


@pytest.fixture
def live_server(tmp_path):
    temp_dir = tmp_path / "e2e_data"
    temp_dir.mkdir(parents=True, exist_ok=True)
    images_dir = temp_dir / "images"
    exports_dir = temp_dir / "exports"

    os.environ["DATA_DIR"] = str(temp_dir)
    os.environ["WEB_PORT"] = "8009"

    config.DATA_DIR = temp_dir
    config.IMAGES_DIR = images_dir
    config.EXPORTS_DIR = exports_dir
    config.VIDEOS_DIR = temp_dir / "videos"
    db.init_db()

    # Pre-populate kalodata_cache to keep E2E tests hermetic and offline
    import time
    import json
    sample_items = [
        {
            "rank": 1,
            "item_id": "1734952346944177689",
            "product_id": "1734952346944177689",
            "name": "POCO X8 Pro Series Official",
            "price": 6999000,
            "sold": 2831,
            "revenue": 19722514904.71,
            "revenue_formatted": "Rp 19.7 M",
            "trend_score": "Rp 19.7 M (7day)",
            "shop_name": "Xiaomi Official Store",
            "category": "Gadget",
            "image_urls": [],
            "source": "kalodata",
            "url": "https://shop.tiktok.com/view/product/1734952346944177689",
        }
    ]
    with db.db_session() as conn:
        conn.execute(
            """
            INSERT INTO kalodata_cache (cache_key, response_json, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT (cache_key) DO UPDATE
            SET response_json = EXCLUDED.response_json,
                created_at = EXCLUDED.created_at
            """,
            ("rank:ID:last7Day:::1:15:revenue:False", json.dumps({"items": sample_items, "total_count": 1}), int(time.time())),
        )

    server_process = subprocess.Popen(
        [
            ".venv/bin/python",
            "-m",
            "uvicorn",
            "web.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8009",
            "--log-level",
            "warning",
        ],
        env={**os.environ, "DATABASE_URL": config.DATABASE_URL},
    )

    # Wait for server to be responsive
    time.sleep(1.5)

    yield "http://127.0.0.1:8009"

    server_process.terminate()
    server_process.wait()


def test_e2e_full_journey(live_server):
    js_errors: list[str] = []
    http_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        page.on("pageerror", lambda err: js_errors.append(str(err)))
        page.on("response", lambda resp: http_errors.append(f"{resp.status} {resp.url}") if resp.status >= 400 else None)

        # 1. Buka Homepage
        page.goto(f"{live_server}/")
        assert "Daftar Produk Affiliate" in page.title() or "Bot Affiliate" in page.title()
        assert page.locator("table").is_visible()

        # 2. Buka dialog Tambah Produk
        page.click("text=+ Tambah Produk")
        page.locator("#add-product-dialog").wait_for(state="visible")

        # 3. Klik tab Input Manual
        page.click("#tab-manual-btn")
        assert page.locator("#tab-manual").is_visible()

        # 4. Isi Form Manual
        page.fill("#name", "Sepatu Sneakers Sport E2E")
        page.fill("#price", "250000")
        page.fill("#sold", "1200")
        page.fill("#rating", "4.9")
        page.fill("#shop_name", "Sneakers Store")
        page.fill("#description", "Sneakers berkualitas tinggi dengan sol empuk.")

        # 5. Submit Form
        page.click("button:has-text('Simpan Produk')")
        page.wait_for_url("**/products/*")

        # 6. Verifikasi Detail Produk
        assert page.locator("h2:has-text('Sepatu Sneakers Sport E2E')").is_visible()
        assert page.locator(".badge-new").first.is_visible()

        # 7. Simpan link affiliate
        page.fill("#affiliate_url", "https://shope.ee/sneakerse2e")
        page.click("button:has-text('Simpan Link')")
        page.wait_for_selector("text=✓ Tersimpan")

        # 8. Cek interaksi Checklist Produksi
        # Klik checkbox 'Diedit (Video Done)'
        page.click("label:has-text('Diedit (Video Done)') input")
        page.wait_for_selector(".badge-video_done")

        # 9. Verifikasi persistensi reload
        page.reload()
        assert page.locator(".badge-video_done").first.is_visible()
        aff_input = page.locator("#affiliate_url")
        assert aff_input.input_value() == "https://shope.ee/sneakerse2e"

        # 10. Navigasi kembali ke daftar produk
        page.click("text=Daftar Produk")
        page.wait_for_url(f"{live_server}/")
        assert page.locator("td:has-text('Sepatu Sneakers Sport E2E')").is_visible()
        assert page.locator("td:has-text('250,000')").is_visible()

        # 11. Buka Halaman Trending Live KaloData & Impor Produk
        page.click("text=Produk Trending")
        page.wait_for_url(f"{live_server}/trending")
        assert page.locator("h2:has-text('Produk TikTok Sedang Booming')").is_visible()
        assert page.locator("text=⚡ KaloData Real-Time API").is_visible()
        assert page.locator("td:has-text('POCO X8 Pro Series Official')").is_visible()

        # Klik tombol '+ Impor Produk' pada item pertama
        page.locator("button:has-text('+ Impor Produk')").first.click()
        page.wait_for_selector("text=berhasil diimpor ke antrean database")

        # Buka produk yang diimpor
        page.click("a:has-text('Buka Produk')")
        page.wait_for_url("**/products/*")
        assert page.locator(".badge-new").first.is_visible()

        # 12. Uji Filter Region & Date Range di KaloData Live
        page.click("text=Produk Trending")
        page.wait_for_url(f"{live_server}/trending")
        assert page.locator("select[name='region']").is_visible()
        assert page.locator("select[name='date_range']").is_visible()

        browser.close()

    assert js_errors == [], f"Ditemukan error JavaScript pada browser: {js_errors}"
    assert http_errors == [], f"Ditemukan error HTTP 4xx/5xx: {http_errors}"
