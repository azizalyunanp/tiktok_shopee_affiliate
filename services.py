from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from db import db_session, get_connection
from models import ProductData, ValidationError


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ingest_url(url: str, refresh: bool = False, db_path: Path | str | None = None) -> int:
    import scraper

    return scraper.scrape_and_save(url, refresh=refresh, db_path=db_path)


def add_manual_product(
    data: dict[str, Any],
    image_paths: list[Path | str] | None = None,
    db_path: Path | str | None = None,
) -> int:
    name = str(data.get("name", "")).strip()
    if not name:
        raise ValidationError("Nama produk wajib diisi.")

    scraped_at = _now_iso()
    with db_session(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO products (
                source, shop_id, item_id, url, name, price, price_before,
                sold, rating, rating_count, description, shop_name,
                affiliate_url, status, scraped_at
            )
            VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?)
            """,
            (
                "manual",
                data.get("url"),
                name,
                data.get("price"),
                data.get("price_before"),
                data.get("sold"),
                data.get("rating"),
                data.get("rating_count"),
                data.get("description"),
                data.get("shop_name"),
                data.get("affiliate_url"),
                scraped_at,
            ),
        )
        product_id = int(cursor.lastrowid)

        # Initialize checklist entries
        for step in ["clips", "voiceover", "edited", "uploaded"]:
            conn.execute(
                """
                INSERT OR IGNORE INTO checklist (product_id, step, done, updated_at)
                VALUES (?, ?, 0, ?)
                """,
                (product_id, step, scraped_at),
            )

        if image_paths:
            prod_img_dir = config.IMAGES_DIR / str(product_id)
            prod_img_dir.mkdir(parents=True, exist_ok=True)
            for idx, img_path_str in enumerate(image_paths[: config.MAX_IMAGES], start=1):
                src = Path(img_path_str)
                if src.exists() and src.is_file():
                    ext = src.suffix.lower() if src.suffix else ".jpg"
                    target_name = f"{idx:02d}{ext}"
                    dest = prod_img_dir / target_name
                    shutil.copy2(src, dest)
                    conn.execute(
                        """
                        INSERT INTO images (product_id, position, remote_url, local_path)
                        VALUES (?, ?, NULL, ?)
                        """,
                        (product_id, idx, str(dest)),
                    )

    return product_id


def generate_prompt(
    product_id: int,
    style: str = "santai",
    duration: int = 24,
    use_vision: bool = False,
    db_path: Path | str | None = None,
    client: Any | None = None,
) -> int:
    import generator

    return generator.generate_for_product(
        product_id=product_id,
        style=style,
        duration=duration,
        use_vision=use_vision,
        db_path=db_path,
        client=client,
    )


def generate_captions_for_product(
    product_id: int, count: int = 3, db_path: Path | str | None = None
) -> list[dict[str, Any]]:
    import generator

    prod = get_product(product_id, db_path=db_path)
    if not prod:
        raise ValidationError(f"Produk #{product_id} tidak ditemukan.")
    return generator.generate_caption_options(prod, count=count)


def list_products(
    status: str | None = None,
    q: str | None = None,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT p.*,
               (SELECT COUNT(*) FROM video_prompts vp WHERE vp.product_id = p.id) as prompt_count,
               (SELECT MAX(version) FROM video_prompts vp WHERE vp.product_id = p.id) as latest_version,
               (SELECT local_path FROM images img WHERE img.product_id = p.id ORDER BY position ASC LIMIT 1) as thumbnail
        FROM products p
        WHERE 1=1
    """
    params: list[Any] = []
    if status:
        query += " AND p.status = ?"
        params.append(status)
    if q:
        query += " AND (p.name LIKE ? OR p.shop_name LIKE ?)"
        params.extend([f"%{q}%", f"%{q}%"])

    query += " ORDER BY p.id DESC"

    with db_session(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def get_product(product_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        prod_row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not prod_row:
            return None
        prod = dict(prod_row)

        images = conn.execute(
            "SELECT * FROM images WHERE product_id = ? ORDER BY position ASC", (product_id,)
        ).fetchall()
        prod["images"] = [dict(r) for r in images]

        prompts = conn.execute(
            "SELECT id, version, style, duration, model, created_at FROM video_prompts WHERE product_id = ? ORDER BY version DESC",
            (product_id,),
        ).fetchall()
        prod["prompts"] = [dict(r) for r in prompts]

        checklist_rows = conn.execute(
            "SELECT step, done, updated_at FROM checklist WHERE product_id = ?", (product_id,)
        ).fetchall()
        prod["checklist"] = {r["step"]: bool(r["done"]) for r in checklist_rows}

        return prod


def set_status(product_id: int, status: str, db_path: Path | str | None = None) -> None:
    valid_statuses = {"new", "prompted", "video_done", "posted"}
    if status not in valid_statuses:
        raise ValidationError(f"Status tidak valid: {status}. Pilihan: {', '.join(sorted(valid_statuses))}")
    with db_session(db_path) as conn:
        conn.execute("UPDATE products SET status = ? WHERE id = ?", (status, product_id))


def set_affiliate(product_id: int, url: str, db_path: Path | str | None = None) -> None:
    with db_session(db_path) as conn:
        conn.execute("UPDATE products SET affiliate_url = ? WHERE id = ?", (url.strip(), product_id))


def toggle_checklist(
    product_id: int, step: str, done: bool, db_path: Path | str | None = None
) -> dict[str, Any]:
    valid_steps = {"clips", "voiceover", "edited", "uploaded"}
    if step not in valid_steps:
        raise ValidationError(f"Langkah checklist tidak valid: {step}")

    now = _now_iso()
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO checklist (product_id, step, done, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(product_id, step) DO UPDATE SET done = excluded.done, updated_at = excluded.updated_at
            """,
            (product_id, step, 1 if done else 0, now),
        )

        # Cek state semua checklist
        rows = conn.execute(
            "SELECT step, done FROM checklist WHERE product_id = ?", (product_id,)
        ).fetchall()
        steps_map = {r["step"]: bool(r["done"]) for r in rows}

        # Cek apakah pernah generate prompt
        has_prompts = conn.execute(
            "SELECT COUNT(*) as c FROM video_prompts WHERE product_id = ?", (product_id,)
        ).fetchone()["c"] > 0

        current_prod = conn.execute("SELECT status FROM products WHERE id = ?", (product_id,)).fetchone()
        current_status = current_prod["status"] if current_prod else "new"

        # Aturan sinkronisasi checklist -> status:
        # - uploaded dicentang: posted
        # - uploaded tidak dicentang tapi edited dicentang: video_done
        # - uploaded & edited tidak dicentang: prompted (jika ada prompt) atau new
        if steps_map.get("uploaded"):
            new_status = "posted"
        elif steps_map.get("edited"):
            new_status = "video_done"
        else:
            new_status = "prompted" if (has_prompts or current_status == "prompted") else "new"

        conn.execute("UPDATE products SET status = ? WHERE id = ?", (new_status, product_id))

        return {
            "product_id": product_id,
            "checklist": steps_map,
            "status": new_status,
        }


def get_prompt(
    product_id: int, version: int | None = None, db_path: Path | str | None = None
) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        if version is not None:
            row = conn.execute(
                "SELECT * FROM video_prompts WHERE product_id = ? AND version = ?",
                (product_id, version),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM video_prompts WHERE product_id = ? ORDER BY version DESC LIMIT 1",
                (product_id,),
            ).fetchone()

        if not row:
            return None
        result = dict(row)
        result["plan"] = json.loads(result["plan_json"])
        return result


def export_prompt(
    product_id: int, version: int | None = None, db_path: Path | str | None = None
) -> Path:
    prompt_record = get_prompt(product_id, version, db_path=db_path)
    if not prompt_record:
        raise ValidationError(f"Prompt tidak ditemukan untuk produk {product_id}")

    config.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    v = prompt_record["version"]
    file_path = config.EXPORTS_DIR / f"{product_id}_v{v}.json"
    file_path.write_text(
        json.dumps(prompt_record["plan"], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return file_path


def export_all(db_path: Path | str | None = None) -> Path:
    config.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    with db_session(db_path) as conn:
        # Ambil versi prompt terbaru untuk setiap produk
        query = """
            SELECT vp.*, p.name as product_name
            FROM video_prompts vp
            JOIN products p ON p.id = vp.product_id
            WHERE vp.version = (
                SELECT MAX(version) FROM video_prompts WHERE product_id = vp.product_id
            )
            ORDER BY vp.product_id ASC
        """
        rows = conn.execute(query).fetchall()
        all_data = []
        for r in rows:
            data = dict(r)
            data["plan"] = json.loads(data["plan_json"])
            all_data.append(data)

        export_file = config.EXPORTS_DIR / "all_prompts.json"
        export_file.write_text(
            json.dumps(all_data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return export_file
