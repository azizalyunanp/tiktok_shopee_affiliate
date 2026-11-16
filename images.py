from __future__ import annotations

import logging
from pathlib import Path
import httpx
import config

logger = logging.getLogger(__name__)


def download_images(product_id: int, urls: list[str], limit: int = 6) -> list[Path]:
    target_dir = config.IMAGES_DIR / str(product_id)
    target_dir.mkdir(parents=True, exist_ok=True)

    saved_paths: list[Path] = []
    selected_urls = urls[:limit]

    with httpx.Client(timeout=15.0) as client:
        for url in selected_urls:
            next_idx = len(saved_paths) + 1
            file_path = target_dir / f"{next_idx:02d}.jpg"

            if file_path.exists() and file_path.stat().st_size > 0:
                saved_paths.append(file_path)
                continue

            success = False
            for attempt in range(2):  # 1 initial + 1 retry
                try:
                    resp = client.get(url)
                    if resp.status_code == 200 and resp.content:
                        file_path.write_bytes(resp.content)
                        saved_paths.append(file_path)
                        success = True
                        break
                    else:
                        logger.warning("Gagal unduh gambar %s (status %d)", url, resp.status_code)
                except Exception as e:
                    logger.warning("Error saat mengunduh gambar %s (percobaan %d): %s", url, attempt + 1, e)

            if not success:
                logger.error("Gagal mengunduh gambar produk %d dari %s", product_id, url)

    return saved_paths
