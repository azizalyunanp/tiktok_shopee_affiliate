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

    # Ekstrak foto varian (warna/tipe) dari tier_variations
    tier_variations = item.get("tier_variations") or []
    variant_lines: list[str] = []
    for tv in tier_variations:
        v_name = tv.get("name") or "Varian"
        v_options = tv.get("options") or []
        v_images = tv.get("images") or []
        if v_options:
            variant_lines.append(f"Varian {v_name.capitalize()}: {', '.join(v_options)}")
        for opt_img in v_images:
            if opt_img:
                opt_url = opt_img if str(opt_img).startswith("http") else f"https://down-id.img.susercontent.com/file/{opt_img}"
                if opt_url not in image_urls:
                    image_urls.append(opt_url)

    if variant_lines:
        variant_summary = "\n".join(variant_lines)
        if desc:
            desc = f"{desc}\n\n--- [VARIAN PRODUK] ---\n{variant_summary}"
        else:
            desc = f"--- [VARIAN PRODUK] ---\n{variant_summary}"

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


def _extract_from_html(html: str, shop_id: str, item_id: str) -> ProductData | None:
    """Ekstrak data produk dari server-side rendered (SSR) HTML Shopee."""
    import json
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.DOTALL)
    for s in scripts:
        s_clean = s.strip()
        if "initialState" in s_clean and "DOMAIN_PDP" in s_clean:
            try:
                data = json.loads(s_clean)
                cached_map = (
                    data.get("initialState", {})
                    .get("DOMAIN_PDP", {})
                    .get("data", {})
                    .get("PDP_BFF_DATA", {})
                    .get("cachedMap", {})
                )
                for key, val in cached_map.items():
                    if isinstance(val, dict) and "item" in val:
                        item = val["item"]
                        name = item.get("name") or item.get("title")
                        if not name:
                            continue
                        desc = item.get("description")
                        images = item.get("images") or []
                        image_urls = [
                            f"https://down-id.img.susercontent.com/file/{img}"
                            if not img.startswith("http")
                            else img
                            for img in images
                            if img
                        ]

                        # Ekstrak foto dan nama varian (warna, model, ukuran)
                        tier_variations = item.get("tier_variations") or []
                        variant_lines: list[str] = []
                        for tv in tier_variations:
                            v_name = tv.get("name") or "Varian"
                            v_options = tv.get("options") or []
                            v_images = tv.get("images") or []
                            if v_options:
                                variant_lines.append(f"Varian {v_name.capitalize()}: {', '.join(v_options)}")
                            for opt_img in v_images:
                                if opt_img:
                                    opt_url = (
                                        opt_img
                                        if str(opt_img).startswith("http")
                                        else f"https://down-id.img.susercontent.com/file/{opt_img}"
                                    )
                                    if opt_url not in image_urls:
                                        image_urls.append(opt_url)

                        if variant_lines:
                            variant_summary = "\n".join(variant_lines)
                            if desc:
                                desc = f"{desc}\n\n--- [VARIAN PRODUK] ---\n{variant_summary}"
                            else:
                                desc = f"--- [VARIAN PRODUK] ---\n{variant_summary}"

                        raw_price = item.get("price") or item.get("price_min")
                        price = _normalize_price(raw_price) if raw_price else None
                        raw_price_before = item.get("price_before_discount")
                        price_before = _normalize_price(raw_price_before) if raw_price_before else None
                        sold = item.get("historical_sold") or item.get("sold")
                        rating_star = item.get("item_rating", {}).get("rating_star")
                        rating = float(rating_star) if rating_star is not None else None
                        rating_count_raw = item.get("item_rating", {}).get("rating_count")
                        rating_count = None
                        if isinstance(rating_count_raw, list) and rating_count_raw:
                            rating_count = int(rating_count_raw[0])
                        elif isinstance(rating_count_raw, (int, float)):
                            rating_count = int(rating_count_raw)

                        shop_name = item.get("shop_name") or item.get("shop_location")
                        return ProductData(
                            source="shopee",
                            name=name.strip(),
                            shop_id=shop_id,
                            item_id=item_id,
                            price=price,
                            price_before=price_before,
                            sold=sold,
                            rating=rating,
                            rating_count=rating_count,
                            description=desc.strip() if desc else None,
                            shop_name=shop_name,
                            image_urls=image_urls,
                        )
            except Exception:
                pass
    return None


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
        page.add_init_script("Object.defineProperty(navigator, 'webdriver', { get: () => undefined });")
        # Cegah client-side redirect ke verify traffic error saat headless
        page.route("**/verify/traffic/error*", lambda route: route.abort())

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

        html_content = ""
        try:
            logger.info("Membuka halaman Shopee: %s", url)
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(1500)
            html_content = page.content()
        except Exception as e:
            logger.warning("Batas waktu navigasi tercapai atau error: %s", e)
            try:
                html_content = page.content()
            except Exception:
                pass

        product_data: ProductData | None = None

        # 1. Coba ekstrak dari SSR HTML (tercepat & paling andal)
        if html_content:
            product_data = _extract_from_html(html_content, shop_id, item_id)

        # 2. Coba ekstrak dari captured API payloads
        if not product_data or not product_data.name:
            for payload in captured_payloads:
                try:
                    candidate = _extract_from_payload(payload)
                    if candidate.name:
                        product_data = candidate
                        break
                except Exception:
                    pass

        # 3. Fallback meta tag og:title, og:image, og:description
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

        # Check for captcha or login prompt HANYA jika tidak ada data yang berhasil diekstrak
        curr_url = page.url.lower()
        if (not product_data or not product_data.name) and ("login" in curr_url or "verify" in curr_url):
            browser_context.close()
            raise ScrapeError("Halaman Shopee meminta verifikasi login/captcha. Gunakan mode manual 'add-manual'.")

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
                INSERT INTO checklist (product_id, step, done, updated_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT (product_id, step) DO NOTHING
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
                    INSERT INTO images (product_id, position, remote_url, local_path)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT (product_id, position) DO UPDATE
                    SET remote_url = EXCLUDED.remote_url,
                        local_path = EXCLUDED.local_path
                    """,
                    (
                        product_id,
                        idx,
                        prod_data.image_urls[idx - 1] if idx - 1 < len(prod_data.image_urls) else None,
                        str(pth),
                    ),
                )

    return product_id
