from __future__ import annotations

import logging
from pathlib import Path
import re
import httpx
import config

logger = logging.getLogger(__name__)


def to_hd_image_url(url: str) -> str:
    """Tingkatkan resolusi gambar TikTok CDN atau Shopee CDN ke resolusi penuh (HD)."""
    if not url:
        return url

    # Shopee CDN: hilangkan suffix thumbnail (_tn / _crop)
    if "susercontent.com" in url:
        base = url.split("@")[0]
        # Hanya bersihkan jika ada suffix thumbnail _tn atau _crop di ujung
        if re.search(r"_(tn|crop|m)$", base):
            return re.sub(r"_(tn|crop|m)$", "", base)
        return url

    # TikTok / ByteDance CDN: naikkan ke template origin-jpeg resolusi penuh (tanpa resize downscale 260x260)
    if "ibyteimg.com" in url or "byteoversea.com" in url:
        base = url.split("~")[0].split("?")[0]
        return f"{base}~tplv-aphluv4xwc-origin-jpeg.jpeg"

    return url


def download_images(product_id: int, urls: list[str], limit: int = 6) -> list[Path]:
    target_dir = config.IMAGES_DIR / str(product_id)
    target_dir.mkdir(parents=True, exist_ok=True)

    saved_paths: list[Path] = []
    selected_urls = urls[:limit]

    with httpx.Client(timeout=20.0) as client:
        for url in selected_urls:
            next_idx = len(saved_paths) + 1
            file_path = target_dir / f"{next_idx:02d}.jpg"

            if file_path.exists() and file_path.stat().st_size > 0:
                saved_paths.append(file_path)
                continue

            # Prioritaskan unduh varian resolusi HD terlebih dahulu
            hd_url = to_hd_image_url(url)
            candidate_urls = [hd_url] if hd_url != url else [url]
            if url not in candidate_urls:
                candidate_urls.append(url)

            success = False
            for cand in candidate_urls:
                if success:
                    break
                for attempt in range(2):
                    try:
                        resp = client.get(
                            cand,
                            headers={
                                "User-Agent": (
                                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                                    "Chrome/124.0.0.0 Safari/537.36"
                                )
                            },
                        )
                        if resp.status_code == 200 and resp.content:
                            file_path.write_bytes(resp.content)
                            saved_paths.append(file_path)
                            success = True
                            break
                    except Exception as e:
                        logger.warning("Error saat mengunduh gambar %s (percobaan %d): %s", cand, attempt + 1, e)

            if not success:
                logger.error("Gagal mengunduh gambar produk %d dari %s", product_id, url)

    return saved_paths
