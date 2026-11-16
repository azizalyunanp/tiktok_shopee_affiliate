from __future__ import annotations

import logging
import random
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, Response

import config
from db import db_session
from images import download_images
from models import ProductData, ScrapeError
import services

logger = logging.getLogger(__name__)


def parse_shopee_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    path = parsed.path

    # Pattern 1: /product-title-i.<shop_id>.<item_id>
    m1 = re.search(r"-i\.(\d+)\.(\d+)", path)
    if m1:
        return m1.group(1), m1.group(2)

    # Pattern 2: /product/<shop_id>/<item_id>
    m2 = re.search(r"/product/(\d+)/(\d+)", path)
    if m2:
        return m2.group(1), m2.group(2)

    raise ValueError(f"Format URL Shopee tidak dikenali: {url}")


def _normalize_price(raw_price: Any) -> int | None:
    if raw_price is None:
        return None
    try:
        val = int(raw_price)
        # Shopee API often uses micro-currency (e.g. 10000000000 = Rp 100.000)
        if val >= 1_000_000:
            return val // 100_000
        return val
    except (ValueError, TypeError):
        return None


def _extract_from_payload(payload: dict[str, Any]) -> ProductData:
    item = payload.get("data") or payload.get("item") or payload

    name = item.get("name") or item.get("title") or ""
    price = _normalize_price(item.get("price") or item.get("price_min"))
    price_before = _normalize_price(item.get("price_before_discount") or item.get("price_max_before_discount"))
    sold = item.get("historical_sold") or item.get("sold")

    rating_data = item.get("item_rating") or {}
    rating = rating_data.get("rating_star")
    rating_count = None
    if isinstance(rating_data.get("rating_count"), list) and len(rating_data["rating_count"]) > 0:
        rating_count = rating_data["rating_count"][0]

    desc = item.get("description")
    shop_info = item.get("shop_info") or {}
    shop_name = shop_info.get("name") or item.get("shop_name")

    image_hashes = item.get("images") or []
    image_urls: list[str] = []
    for h in image_hashes:
        if isinstance(h, str):
            if h.startswith("http"):
                image_urls.append(h)
            else:
                image_urls.append(f"https://down-id.img.susercontent.com/file/{h}")

    shop_id = str(item.get("shop_id")) if item.get("shop_id") else None
    item_id = str(item.get("item_id")) if item.get("item_id") else None

    return ProductData(
        source="shopee",
        name=name.strip(),
        shop_id=shop_id,
        item_id=item_id,
        price=price,
        price_before=price_before,
        sold=sold,
        rating=float(rating) if rating is not None else None,
        rating_count=rating_count,
        description=desc,
        shop_name=shop_name,
        image_urls=image_urls,
    )


def scrape_product(url: str, headless: bool = True) -> ProductData:
    try:
        shop_id, item_id = parse_shopee_url(url)
    except ValueError as e:
        raise ScrapeError(str(e))

    captured_payloads: list[dict[str, Any]] = []

    with sync_playwright() as p:
        browser_context = p.chromium.launch_persistent_context(
            user_data_dir=str(config.BROWSER_PROFILE_DIR),
            headless=headless,
            locale="id-ID",
            timezone_id="Asia/Jakarta",
            viewport={"width": 1280, "height": 800},
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = browser_context.new_page()

        def handle_response(response: Response):
            try:
                content_type = response.headers.get("content-type", "")
                if "application/json" in content_type and ("/api/v4/" in response.url or "/api/v2/" in response.url):
                    data = response.json()
                    if isinstance(data, dict):
                        captured_payloads.append(data)
            except Exception:
                pass

        page.on("response", handle_response)

        try:
            logger.info("Membuka halaman Shopee: %s", url)
            page.goto(url, wait_until="networkidle", timeout=25000)
            page.wait_for_timeout(2000)
        except Exception as e:
            logger.warning("Batas waktu navigasi tercapai atau error: %s", e)

        # Check for captcha or login prompt
        curr_url = page.url.lower()
        if "login" in curr_url or "verify" in curr_url:
            browser_context.close()
            raise ScrapeError("Halaman Shopee meminta verifikasi login/captcha. Gunakan mode manual 'add-manual'.")

        product_data: ProductData | None = None

        # 1. Coba ekstrak dari captured API payloads
        for payload in captured_payloads:
            try:
                candidate = _extract_from_payload(payload)
                if candidate.name:
                    product_data = candidate
                    break
            except Exception:
                pass

        # 2. Fallback meta tag og:title, og:image, og:description
        if not product_data or not product_data.name:
            og_title = page.evaluate("() => document.querySelector('meta[property=\"og:title\"]')?.content") or ""
            og_desc = page.evaluate("() => document.querySelector('meta[property=\"og:description\"]')?.content") or ""
            og_image = page.evaluate("() => document.querySelector('meta[property=\"og:image\"]')?.content") or ""

            if og_title:
                product_data = ProductData(
                    source="shopee",
                    name=og_title.strip(),
                    shop_id=shop_id,
                    item_id=item_id,
                    description=og_desc.strip() if og_desc else None,
                    image_urls=[og_image] if og_image else [],
                )

        browser_context.close()

    if not product_data or not product_data.name:
        raise ScrapeError(
            "Tidak dapat mengekstrak data dari halaman Shopee. Gunakan perintah 'add-manual' untuk memasukkan produk."
        )

    product_data.shop_id = shop_id
    product_data.item_id = item_id
    product_data.url = url

    # Delay sopan sebelum request berikutnya
    delay = random.uniform(config.SCRAPE_DELAY_MIN, config.SCRAPE_DELAY_MAX)
    time.sleep(delay)

    return product_data


def scrape_and_save(
    url: str,
    refresh: bool = False,
    headless: bool = True,
    db_path: Path | str | None = None,
) -> int:
    import tiktok

    if tiktok.is_tiktok_url(url):
        item_id = tiktok.parse_tiktok_url(url)
        with db_session(db_path) as conn:
            existing = conn.execute(
                "SELECT id FROM products WHERE shop_id = 'tiktok' AND item_id = ?",
                (item_id,),
            ).fetchone()
            if existing and not refresh:
                logger.info("Produk TikTok sudah ada di database: ID %d", existing["id"])
                return int(existing["id"])

        prod_data = tiktok.scrape_tiktok_product(url, headless=headless)
        shop_id = "tiktok"
    else:
        shop_id, item_id = parse_shopee_url(url)
        with db_session(db_path) as conn:
            existing = conn.execute(
                "SELECT id FROM products WHERE shop_id = ? AND item_id = ?",
                (shop_id, item_id),
            ).fetchone()
            if existing and not refresh:
                logger.info("Produk sudah ada di database: ID %d", existing["id"])
                return int(existing["id"])

        prod_data = scrape_product(url, headless=headless)

    scraped_at = services._now_iso()
    with db_session(db_path) as conn:
        if existing and refresh:
            conn.execute(
                """
                UPDATE products SET
                    name = ?, price = ?, price_before = ?, sold = ?,
                    rating = ?, rating_count = ?, description = ?,
                    shop_name = ?, scraped_at = ?
                WHERE id = ?
                """,
                (
                    prod_data.name,
                    prod_data.price,
                    prod_data.price_before,
                    prod_data.sold,
                    prod_data.rating,
                    prod_data.rating_count,
                    prod_data.description,
                    prod_data.shop_name,
                    scraped_at,
                    existing["id"],
                ),
            )
            product_id = int(existing["id"])
        else:
            cursor = conn.execute(
                """
                INSERT INTO products (
                    source, shop_id, item_id, url, name, price, price_before,
                    sold, rating, rating_count, description, shop_name,
                    affiliate_url, status, scraped_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?)
                """,
                (
                    prod_data.source,
                    shop_id,
                    item_id,
                    url,
                    prod_data.name,
                    prod_data.price,
                    prod_data.price_before,
                    prod_data.sold,
                    prod_data.rating,
                    prod_data.rating_count,
                    prod_data.description,
                    prod_data.shop_name,
                    url if prod_data.source == "tiktok" else None,
                    scraped_at,
                ),
            )
            product_id = int(cursor.lastrowid)

        # Initialize checklist
        for step in ["clips", "voiceover", "edited", "uploaded"]:
            conn.execute(
                """
                INSERT OR IGNORE INTO checklist (product_id, step, done, updated_at)
                VALUES (?, ?, 0, ?)
                """,
                (product_id, step, scraped_at),
            )

    # Unduh gambar jika ada URL gambar
    if prod_data.image_urls:
        saved_paths = download_images(product_id, prod_data.image_urls, limit=config.MAX_IMAGES)
        with db_session(db_path) as conn:
            for idx, pth in enumerate(saved_paths, start=1):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO images (product_id, position, remote_url, local_path)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        product_id,
                        idx,
                        prod_data.image_urls[idx - 1] if idx - 1 < len(prod_data.image_urls) else None,
                        str(pth),
                    ),
                )

    return product_id
