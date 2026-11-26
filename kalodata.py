from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any
import urllib.request
import urllib.error

from dotenv import load_dotenv

import config
from db import db_session
from images import download_images, to_hd_image_url
import services

load_dotenv()

logger = logging.getLogger(__name__)

BASE_URL = "https://www.kalodata.com/openapi/v1"

# Supported regions for TikTok Shop in Kalodata
SUPPORTED_REGIONS = [
    {"code": "ID", "label": "🇮🇩 Indonesia (IDR)"},
    {"code": "US", "label": "🇺🇸 United States (USD)"},
    {"code": "MY", "label": "🇲🇾 Malaysia (MYR)"},
    {"code": "PH", "label": "🇵🇭 Philippines (PHP)"},
    {"code": "TH", "label": "🇹🇭 Thailand (THB)"},
    {"code": "VN", "label": "🇻🇳 Vietnam (VND)"},
    {"code": "SG", "label": "🇸🇬 Singapore (SGD)"},
    {"code": "GB", "label": "🇬🇧 United Kingdom (GBP)"},
]

DATE_RANGES = [
    {"value": "last7Day", "label": "7 Hari Terakhir (Trending Cepat)"},
    {"value": "last30Day", "label": "30 Hari Terakhir (Stabil & Laris)"},
]


def get_kalodata_api_key() -> str | None:
    env_key = os.getenv("KALODATA_API_KEY")
    if env_key and env_key.strip():
        return env_key.strip()

    cfg_file = Path.home() / ".config" / "kalodata" / "config.toml"
    if cfg_file.exists():
        try:
            import tomllib
            data = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
            k = data.get("api_key")
            if k and str(k).strip():
                return str(k).strip()
        except Exception:
            pass
    return None


def is_kalodata_configured() -> bool:
    return bool(get_kalodata_api_key())


def _get_from_cache(key: str, ttl_seconds: int = 3600, db_path: Path | str | None = None) -> Any | None:
    now = int(time.time())
    try:
        with db_session(db_path) as conn:
            row = conn.execute(
                "SELECT response_json, created_at FROM kalodata_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if row:
                if (now - row["created_at"]) < ttl_seconds:
                    return json.loads(row["response_json"])
    except Exception as e:
        logger.debug("Cache read error: %s", e)
    return None


def _set_cache(key: str, data: Any, db_path: Path | str | None = None) -> None:
    now = int(time.time())
    try:
        with db_session(db_path) as conn:
            conn.execute(
                """
                INSERT INTO kalodata_cache (cache_key, response_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT (cache_key) DO UPDATE
                SET response_json = EXCLUDED.response_json,
                    created_at = EXCLUDED.created_at
                """,
                (key, json.dumps(data), now),
            )
    except Exception as e:
        logger.debug("Cache write error: %s", e)


def get_credit_balance() -> dict[str, Any]:
    """Cek sisa saldo kredit API KaloData."""
    if not is_kalodata_configured():
        return {"configured": False, "total_remain": 0}
    try:
        data = _api_request("/credit/balance", {}, method="GET") or {}
        return {
            "configured": True,
            "total_remain": float(data.get("totalRemain") or 0.0),
            "main_remain": float(data.get("mainRemain") or 0.0),
        }
    except Exception as e:
        logger.warning("Gagal cek saldo kredit KaloData: %s", e)
        return {"configured": True, "total_remain": 0.0, "error": str(e)}


def _api_request(
    endpoint: str,
    payload: dict[str, Any],
    method: str = "POST",
    timeout: float = 25.0,
) -> Any:
    key = get_kalodata_api_key()
    if not key:
        raise ValueError("KaloData API key belum dikonfigurasi.")

    url = BASE_URL.rstrip("/") + "/" + endpoint.lstrip("/")
    headers = {
        "Content-Type": "application/json;charset=UTF-8",
        "secret-key": key,
        "source-type": "SKILL",
        "skill-version": "0.1.0",
    }

    data_bytes = None
    if method == "POST":
        data_bytes = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if not data.get("success"):
                msg = data.get("message") or "Unknown error"
                raise RuntimeError(f"KaloData error: {msg}")
            return data.get("data")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"HTTP {e.code} dari KaloData: {err_body}") from e
    except Exception as e:
        raise RuntimeError(f"Koneksi ke KaloData gagal: {e}") from e


def format_revenue(val: float | int | None, region: str = "ID") -> str:
    if val is None:
        return "-"
    try:
        v = float(val)
        if region == "ID":
            if v >= 1_000_000_000:
                return f"Rp {v / 1_000_000_000:.1f} M"
            if v >= 1_000_000:
                return f"Rp {v / 1_000_000:.1f} Jt"
            return f"Rp {int(v):,}"
        else:
            if v >= 1_000_000:
                return f"${v / 1_000_000:.1f}M"
            if v >= 1_000:
                return f"${v / 1_000:.1f}K"
            return f"${v:.2f}"
    except (ValueError, TypeError):
        return str(val)


def fetch_trending_products(
    region: str = "ID",
    date_range: str = "last7Day",
    category_id: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    limit: int = 15,
    sort: str = "revenue",
    asc: bool = False,
    refresh: bool = False,
) -> tuple[list[dict[str, Any]], int, str | None]:
    if not is_kalodata_configured():
        return [], 0, "KaloData API key belum dikonfigurasi. Buat file ~/.config/kalodata/config.toml atau set KALODATA_API_KEY."

    cache_key = f"rank:{region}:{date_range}:{category_id or ''}:{keyword or ''}:{page}:{limit}:{sort}:{asc}"
    if not refresh:
        cached = _get_from_cache(cache_key, ttl_seconds=3600)
        if cached:
            return cached.get("items", []), cached.get("total_count", 0), None

    region = region.upper()
    lang = "id-ID" if region == "ID" else "en-US"
    curr = "IDR" if region == "ID" else "USD"

    payload: dict[str, Any] = {
        "region": region,
        "language": lang,
        "currency": curr,
        "date_range": date_range,
        "page_number": max(1, page),
        "page_size": max(5, min(limit, 50)),
        "sort_field": {"field": sort, "type": "ASC" if asc else "DESC"},
        "need_image": 1,
    }

    if category_id and category_id.lower() != "all":
        payload["category_ids"] = [category_id]
    if keyword and keyword.strip():
        payload["keyword"] = keyword.strip()

    error_msg: str | None = None
    data = None
    try:
        data = _api_request("/tiktok/product/rank", payload)
    except Exception as e:
        err_str = str(e)
        logger.warning("Gagal fetch ranking dari KaloData: %s", err_str)
        if "Insufficient credit balance" in err_str:
            error_msg = "Saldo kredit KaloData tidak mencukupi (diperlukan min 0.20 kredit untuk ranking). Silakan recharge saldo akun Anda di Kalodata."
        else:
            error_msg = f"Gagal mengambil data dari KaloData API: {err_str}"

        # Coba cek apakah ada cache kadaluarsa yang bisa ditampilkan
        stale_cache = _get_from_cache(cache_key, ttl_seconds=86400 * 7)
        if stale_cache:
            return stale_cache.get("items", []), stale_cache.get("total_count", 0), f"{error_msg} (Menampilkan data cache terakhir)"
        return [], 0, error_msg

    raw_list = data if isinstance(data, list) else (data.get("data") if isinstance(data, dict) else [])
    if not raw_list:
        return [], 0, None

    total_count = 100  # Kalodata rank provides top items up to 100

    items: list[dict[str, Any]] = []
    start_rank = (max(1, page) - 1) * limit
    for idx, it in enumerate(raw_list, start=start_rank + 1):
        pid = str(it.get("product_id") or "")
        name = it.get("product_name") or ""
        rev = it.get("revenue")
        sales = it.get("sales_volumn") or 0
        price = it.get("unit_price") or it.get("min_price") or 0
        img = it.get("master_image_url") or ""
        if img:
            img = to_hd_image_url(img)

        rev_formatted = format_revenue(rev, region=region)
        trend_score = f"{rev_formatted} ({date_range.replace('last', '').lower()})"

        items.append({
            "rank": idx,
            "item_id": pid,
            "product_id": pid,
            "name": name,
            "price": int(float(price)) if price else 0,
            "sold": int(sales),
            "revenue": rev,
            "revenue_formatted": rev_formatted,
            "trend_score": trend_score,
            "shop_name": it.get("shop_name") or "TikTok Shop",
            "category": str(it.get("pri_cate_id") or "Trending"),
            "image_urls": [img] if img else [],
            "source": "kalodata",
            "url": f"https://shop.tiktok.com/view/product/{pid}",
        })

    # Simpan ke cache lokal
    _set_cache(cache_key, {"items": items, "total_count": total_count})

    return items, total_count, None


def fetch_product_details_and_insights(product_id: str, region: str = "ID") -> dict[str, Any]:
    """Mengambil galeri HD, ulasan pembeli (pain points/positives), dan video viral teratas."""
    results: dict[str, Any] = {
        "product_id": product_id,
        "region": region,
        "images": [],
        "pain_points": [],
        "positive_points": [],
        "summary": None,
        "viral_videos": [],
        "detail": {},
    }

    # 1. Galeri Gambar HD
    try:
        img_data = _api_request("/tiktok/product/images", {"product_id": product_id})
        raw_imgs = (img_data or {}).get("images") or []
        results["images"] = raw_imgs
    except Exception as e:
        logger.warning("Gagal ambil images dari Kalodata untuk %s: %s", product_id, e)

    # 2. Ulasan & Review Insight
    try:
        cmt_data = _api_request(
            "/tiktok/product/comment/insight",
            {"product_id": product_id, "country_code": region.lower()},
            timeout=30.0,
        )
        if cmt_data:
            results["pain_points"] = [p.get("view_point") for p in (cmt_data.get("pain_points") or []) if p.get("view_point")]
            results["positive_points"] = [p.get("view_point") for p in (cmt_data.get("positive_points") or []) if p.get("view_point")]
            results["summary"] = (cmt_data.get("comment_summary") or {}).get("summary")
    except Exception as e:
        logger.warning("Gagal ambil ulasan dari Kalodata untuk %s: %s", product_id, e)

    # 3. Video Afiliasi Viral Teratas
    try:
        vid_data = _api_request(
            "/tiktok/video/rank",
            {
                "region": region,
                "date_range": "last30Day",
                "product_id": product_id,
                "page_number": 1,
                "page_size": 3,
                "sort_field": {"field": "revenue", "type": "DESC"},
            },
        )
        raw_vids = vid_data if isinstance(vid_data, list) else (vid_data.get("data") if isinstance(vid_data, dict) else [])
        for v in (raw_vids or [])[:3]:
            results["viral_videos"].append({
                "video_id": v.get("video_id"),
                "title": v.get("video_title"),
                "views": v.get("views"),
                "revenue": v.get("revenue"),
            })
    except Exception as e:
        logger.warning("Gagal ambil video dari Kalodata untuk %s: %s", product_id, e)

    # 4. Detail dasar produk
    try:
        det_data = _api_request(
            "/tiktok/product/detail",
            {
                "product_id": product_id,
                "region": region,
                "language": "id-ID" if region == "ID" else "en-US",
                "currency": "IDR" if region == "ID" else "USD",
                "date_range": "last7Day",
                "need_extra": True,
            },
        )
        results["detail"] = det_data or {}
    except Exception as e:
        logger.warning("Gagal ambil detail produk dari Kalodata untuk %s: %s", product_id, e)

    return results


def import_kalodata_product(
    item_or_id: dict[str, Any] | str,
    affiliate_url: str | None = None,
    region: str = "ID",
    db_path: Path | str | None = None,
) -> int:
    """Mengimpor produk dari data Kalodata ke database lokal lengkap dengan foto & AI insight."""
    if isinstance(item_or_id, str):
        product_id_str = item_or_id.strip()
        item: dict[str, Any] = {"item_id": product_id_str}
        # Ambil info dasar dari rank list jika ada
        try:
            rank_items, _, _ = fetch_trending_products(region=region, limit=50)
            for rk in rank_items:
                if str(rk.get("item_id")) == product_id_str:
                    item.update(rk)
                    break
        except Exception:
            pass
    else:
        item = dict(item_or_id)
        product_id_str = str(item.get("item_id") or item.get("product_id") or "")

    if not product_id_str:
        raise ValueError("product_id / item_id wajib ada untuk impor Kalodata.")

    # Ambil full insights dari Kalodata
    insights = fetch_product_details_and_insights(product_id_str, region=region)

    name = item.get("name") or insights["detail"].get("product_name") or f"Produk TikTok #{product_id_str}"
    price = item.get("price") or insights["detail"].get("min_price") or insights["detail"].get("unit_price") or 0
    if price:
        price = int(float(price))
    sold = item.get("sold") or insights["detail"].get("sales_volumn") or 0
    if sold:
        sold = int(sold)
    shop_name = item.get("shop_name") or insights["detail"].get("shop_name") or "TikTok Shop"

    # Susun deskripsi kaya dengan Insight Pembeli KaloData
    desc_parts: list[str] = []
    if item.get("description"):
        desc_parts.append(item["description"])
    elif insights["detail"].get("product_description"):
        desc_parts.append(str(insights["detail"]["product_description"]))

    desc_parts.append("\n\n--- [DATA & INSIGHT PEMBELI KALODATA] ---")
    if insights.get("summary"):
        desc_parts.append(f"Rangkuman Ulasan Pembeli:\n{insights['summary']}")
    if insights.get("positive_points"):
        desc_parts.append("Poin Positif / Nilai Jual Utama:\n- " + "\n- ".join(insights["positive_points"][:5]))
    if insights.get("pain_points"):
        desc_parts.append("Pain Points / Objeksi Pembeli (Atasi ini di video!):\n- " + "\n- ".join(insights["pain_points"][:5]))
    if insights.get("viral_videos"):
        desc_parts.append("Pola Judul / Hook Video Viral Kompetitor:\n" + "\n".join(
            f"- \"{v.get('title')}\" ({int(v.get('views') or 0):,} views)" for v in insights["viral_videos"] if v.get("title")
        ))

    full_description = "\n\n".join(desc_parts)

    # Kumpulkan gambar: galeri dari Kalodata diutamakan, fallback ke item image_urls
    image_urls = insights.get("images") or item.get("image_urls") or []
    if not image_urls and insights["detail"].get("master_image_url"):
        image_urls = [insights["detail"]["master_image_url"]]

    # Simpan ke database
    scraped_at = services._now_iso()
    product_url = item.get("url") or f"https://shop.tiktok.com/view/product/{product_id_str}"
    aff_url = affiliate_url or item.get("affiliate_url") or product_url

    with db_session(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM products WHERE shop_id = 'tiktok' AND item_id = ?",
            (product_id_str,),
        ).fetchone()

        if existing:
            product_id = int(existing["id"])
            conn.execute(
                """
                UPDATE products SET
                    name = ?, price = ?, sold = ?, description = ?,
                    shop_name = ?, affiliate_url = ?, scraped_at = ?
                WHERE id = ?
                """,
                (name, price, sold, full_description, shop_name, aff_url, scraped_at, product_id),
            )
        else:
            cursor = conn.execute(
                """
                INSERT INTO products (
                    source, shop_id, item_id, url, name, price, price_before,
                    sold, rating, description, shop_name, affiliate_url,
                    status, scraped_at
                )
                VALUES ('tiktok', 'tiktok', ?, ?, ?, ?, NULL, ?, 4.9, ?, ?, ?, 'new', ?)
                """,
                (product_id_str, product_url, name, price, sold, full_description, shop_name, aff_url, scraped_at),
            )
            product_id = int(cursor.lastrowid)

        # Inisialisasi checklist
        for step in ["clips", "voiceover", "edited", "uploaded"]:
            conn.execute(
                """
                INSERT INTO checklist (product_id, step, done, updated_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT (product_id, step) DO NOTHING
                """,
                (product_id, step, scraped_at),
            )

    # Download gambar secara lokal
    if image_urls:
        download_images(product_id, image_urls, limit=config.MAX_IMAGES)
        # Update record images di DB
        img_dir = config.IMAGES_DIR / str(product_id)
        local_files = sorted(img_dir.glob("*.jpg"))
        with db_session(db_path) as conn:
            for idx, f in enumerate(local_files, start=1):
                remote = image_urls[idx - 1] if idx - 1 < len(image_urls) else None
                conn.execute(
                    """
                    INSERT INTO images (product_id, position, remote_url, local_path)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT (product_id, position) DO UPDATE
                    SET remote_url = EXCLUDED.remote_url,
                        local_path = EXCLUDED.local_path
                    """,
                    (product_id, idx, remote, str(f)),
                )

    return product_id
