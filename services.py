from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from db import db_session, get_connection
from models import ProductData, ValidationError

logger = logging.getLogger(__name__)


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
                affiliate_url, tiktok_product_id, tiktok_link_title, status, scraped_at
            )
            VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?)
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
                data.get("tiktok_product_id"),
                data.get("tiktok_link_title"),
                scraped_at,
            ),
        )
        product_id = int(cursor.lastrowid)

        # Initialize checklist entries
        for step in ["clips", "voiceover", "edited", "uploaded"]:
            conn.execute(
                """
                INSERT INTO checklist (product_id, step, done, updated_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT (product_id, step) DO NOTHING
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
    has_voiceover: bool = False,
    db_path: Path | str | None = None,
    client: Any | None = None,
) -> int:
    import generator

    return generator.generate_for_product(
        product_id=product_id,
        style=style,
        duration=duration,
        use_vision=use_vision,
        has_voiceover=has_voiceover,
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
        query += " AND (p.name ILIKE ? OR p.shop_name ILIKE ?)"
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


def check_flow_status() -> dict[str, Any]:
    import flow_runner

    return flow_runner.check_flow_status()


def render_flow(
    product_id: int,
    version: int | None = None,
    model: str = "omni-flash",
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    import flow_runner

    return flow_runner.render_video_plan_flow(
        product_id=product_id,
        version=version,
        model=model,
        db_path=db_path,
    )


def open_folder_in_os(folder_path: Path | str) -> bool:
    """Buka direktori di aplikasi file manager sistem operasi (Linux, macOS, Windows)."""
    import sys
    import subprocess

    p = Path(folder_path).resolve()
    if not p.exists():
        return False

    try:
        if sys.platform.startswith("linux"):
            subprocess.Popen(["xdg-open", str(p)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        elif sys.platform == "win32":
            subprocess.Popen(["explorer", str(p)])
        else:
            return False
        return True
    except Exception as e:
        logger.warning("Gagal membuka folder di file manager: %s", e)
        return False


def tiktok_login(timeout_seconds: int = 600) -> bool:
    """Buka jendela login TikTok interaktif dan simpan sesi."""
    import tiktok_uploader

    return tiktok_uploader.launch_tiktok_login(timeout_seconds=timeout_seconds)


def update_product_tiktok_info(
    product_id: int,
    tiktok_product_id: str | None,
    tiktok_link_title: str | None = None,
    db_path: Path | str | None = None,
) -> None:
    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE products SET tiktok_product_id = ?, tiktok_link_title = ? WHERE id = ?",
            (tiktok_product_id, tiktok_link_title, product_id),
        )


def _find_available_videos(product_id: int, db_path: Path | str | None = None) -> list[tuple[int, Path]]:
    """Kumpulkan semua pasangan (version, final.mp4_path) yang tersedia di disk."""
    prod_video_dir = config.VIDEOS_DIR / str(product_id)
    if not prod_video_dir.exists():
        return []

    results: list[tuple[int, Path]] = []
    for v_dir in prod_video_dir.glob("v*"):
        if not v_dir.is_dir():
            continue
        try:
            v_num = int(v_dir.name[1:])
        except ValueError:
            continue
        final_file = v_dir / "final.mp4"
        if final_file.exists() and final_file.stat().st_size > 0:
            results.append((v_num, final_file))
    results.sort(key=lambda x: x[0])
    return results


def create_schedule_batch(
    product_id: int,
    slot_count: int = 3,
    start_time: str | None = None,
    interval_hours: float = 4.0,
    post_mode: str = "schedule",
    custom_slots: list[dict[str, Any]] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """
    Buat batch jadwal post TikTok untuk satu produk.
    - Ambil video dari versi terbaru yang memiliki final.mp4.
    - Jika slot lebih banyak dari video tersedia, gunakan video terakhir + variasi ffmpeg.
    - Caption di-generate unik per slot.
    """
    from datetime import datetime, timedelta
    import uuid

    prod = get_product(product_id, db_path=db_path)
    if not prod:
        raise ValidationError(f"Produk #{product_id} tidak ditemukan.")

    available = _find_available_videos(product_id, db_path=db_path)
    if not available:
        raise ValidationError(
            f"Belum ada video final.mp4 untuk produk #{product_id}. Silakan render Flow terlebih dahulu."
        )

    tiktok_pid = prod.get("tiktok_product_id")
    if not tiktok_pid:
        raise ValidationError(
            f"Produk '{prod['name']}' belum memiliki TikTok Product ID. Isi terlebih dahulu di halaman produk."
        )

    # Ambil prompt terbaru untuk caption context
    latest_prompt = get_prompt(product_id, db_path=db_path)
    plan = latest_prompt["plan"] if latest_prompt else {}

    # Generate caption variasi
    captions: list[dict[str, Any]] = []
    try:
        import generator
        captions = generator.generate_caption_options(prod, count=max(3, slot_count))
    except Exception as e:
        logger.warning("Gagal generate caption via AI, menggunakan fallback: %s", e)

    if not captions:
        base_caption = plan.get("caption") or f"Rekomendasi {prod['name']} dengan harga spesial!"
        hashtags = plan.get("hashtags") or ["#racuntiktok", "#keranjangkuning", "#affiliate"]
        cap_hook = (plan.get("caption_hook") or plan.get("hook") or "").strip()
        captions = [{"caption_hook": cap_hook, "caption": base_caption, "hashtags": hashtags, "cta": plan.get("cta") or "Cek keranjang kuning sekarang!"}]

    default_title = (prod.get("tiktok_link_title") or prod["name"])[:30]
    batch_id = f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"

    # Hitung waktu slot
    slots_info: list[dict[str, Any]] = []
    now = datetime.now()

    if custom_slots:
        for i, cs in enumerate(custom_slots):
            slots_info.append({
                "slot_no": i + 1,
                "scheduled_time": cs.get("scheduled_time"),
                "caption": cs.get("caption"),
            })
        slot_count = len(slots_info)
    else:
        if start_time:
            base_dt = datetime.fromisoformat(start_time.replace("Z", "+00:00")).replace(tzinfo=None) if "T" in start_time else datetime.strptime(start_time, "%Y-%m-%d %H:%M")
        else:
            # Default: 1 jam dari sekarang, dibulatkan ke 5 menit berikutnya
            base_dt = (now + timedelta(hours=1)).replace(second=0, microsecond=0)
            if base_dt.minute % 5 != 0:
                base_dt += timedelta(minutes=5 - (base_dt.minute % 5))

        for i in range(slot_count):
            slot_dt = base_dt + timedelta(hours=i * interval_hours)
            cap_info = captions[i % len(captions)]
            cap_hook = str(cap_info.get("caption_hook", "")).strip()
            cap_text = cap_info.get("caption", "").strip()
            hashtags = " ".join(cap_info.get("hashtags") or [])
            cta = cap_info.get("cta", "").strip()
            body = f"{cap_hook}\n\n{cap_text}".strip() if cap_hook and not cap_text.lower().startswith(cap_hook.lower()) else cap_text
            full_caption = f"{body}\n\n{cta}\n{hashtags}".strip()
            slots_info.append({
                "slot_no": i + 1,
                "scheduled_time": slot_dt.strftime("%Y-%m-%d %H:%M"),
                "caption": full_caption,
            })

    # Persiapkan file video (variasi ffmpeg jika perlu)
    import tiktok_uploader

    created_rows: list[dict[str, Any]] = []
    with db_session(db_path) as conn:
        for i, slot in enumerate(slots_info):
            # Pilih video: gunakan versi berbeda jika ada, kalau tidak pakai versi terakhir + variasi
            if i < len(available):
                video_ver, src_video = available[i]
                target_video = src_video
            else:
                video_ver, src_video = available[-1]
                var_dir = config.VIDEOS_DIR / str(product_id) / f"v{video_ver}" / "variations"
                target_video = var_dir / f"slot_{slot['slot_no']}.mp4"
                if not target_video.exists():
                    try:
                        tiktok_uploader.create_video_variation(src_video, target_video, slot["slot_no"])
                    except Exception as e:
                        logger.warning("Gagal membuat variasi video slot %d: %s", slot["slot_no"], e)
                        target_video = src_video

            caption = slot["caption"] or captions[0].get("caption", prod["name"])
            cursor = conn.execute(
                """
                INSERT INTO scheduled_posts (
                    product_id, batch_id, slot_no, scheduled_time, caption,
                    video_path, tiktok_product_id, tiktok_link_title,
                    post_mode, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    product_id,
                    batch_id,
                    slot["slot_no"],
                    slot["scheduled_time"],
                    caption,
                    str(target_video),
                    tiktok_pid,
                    default_title,
                    post_mode,
                    _now_iso(),
                ),
            )
            row_id = int(cursor.lastrowid)
            created_rows.append({
                "id": row_id,
                "slot_no": slot["slot_no"],
                "scheduled_time": slot["scheduled_time"],
                "video_path": str(target_video),
                "caption": caption,
            })

    return {
        "batch_id": batch_id,
        "product_id": product_id,
        "product_name": prod["name"],
        "tiktok_product_id": tiktok_pid,
        "slot_count": slot_count,
        "post_mode": post_mode,
        "slots": created_rows,
    }


def list_scheduled_posts(
    product_id: int | None = None,
    status: str | None = None,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT sp.*, p.name AS product_name, p.url AS product_url
        FROM scheduled_posts sp
        JOIN products p ON p.id = sp.product_id
        WHERE 1=1
    """
    params: list[Any] = []
    if product_id is not None:
        query += " AND sp.product_id = ?"
        params.append(product_id)
    if status:
        query += " AND sp.status = ?"
        params.append(status)
    query += " ORDER BY sp.scheduled_time ASC, sp.id ASC"

    with db_session(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def get_scheduled_post(post_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        row = conn.execute(
            """
            SELECT sp.*, p.name AS product_name, p.url AS product_url
            FROM scheduled_posts sp
            JOIN products p ON p.id = sp.product_id
            WHERE sp.id = ?
            """,
            (post_id,),
        ).fetchone()
        return dict(row) if row else None


def execute_scheduled_post(post_id: int, db_path: Path | str | None = None) -> dict[str, Any]:
    """Eksekusi upload satu scheduled post ke TikTok Studio."""
    import tiktok_uploader

    post = get_scheduled_post(post_id, db_path=db_path)
    if not post:
        raise ValidationError(f"Scheduled post #{post_id} tidak ditemukan.")

    if post["status"] in ("scheduled", "posted", "draft"):
        return {"status": post["status"], "message": "Task sudah dieksekusi sebelumnya."}

    now_iso = _now_iso()
    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE scheduled_posts SET status = 'posting' WHERE id = ?",
            (post_id,),
        )

    try:
        res = tiktok_uploader.upload_to_tiktok_studio(
            video_path=post["video_path"],
            caption=post["caption"],
            tiktok_product_id=post.get("tiktok_product_id"),
            tiktok_link_title=post.get("tiktok_link_title"),
            post_mode=post.get("post_mode", "schedule"),
            scheduled_time=post.get("scheduled_time"),
        )

        final_status = res.get("status", "scheduled")
        with db_session(db_path) as conn:
            conn.execute(
                """
                UPDATE scheduled_posts
                SET status = ?, result_message = ?, executed_at = ?
                WHERE id = ?
                """,
                (final_status, res.get("message"), _now_iso(), post_id),
            )
        return res
    except Exception as e:
        err_msg = str(e)
        with db_session(db_path) as conn:
            conn.execute(
                """
                UPDATE scheduled_posts
                SET status = 'failed', result_message = ?, executed_at = ?
                WHERE id = ?
                """,
                (err_msg, _now_iso(), post_id),
            )
        raise
