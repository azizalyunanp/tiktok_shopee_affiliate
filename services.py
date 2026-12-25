from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timedelta, timezone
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
    force: bool = False,
) -> dict[str, Any]:
    import flow_runner

    return flow_runner.render_video_plan_flow(
        product_id=product_id,
        version=version,
        model=model,
        db_path=db_path,
        force=force,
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

    tiktok_pid = (prod.get("tiktok_product_id") or "").strip() or None

    # Ambil semua prompt per versi agar caption/hook bisa sinkron dengan video v1/v2/v3
    prompts_by_ver: dict[int, dict[str, Any]] = {}
    with db_session(db_path) as conn:
        vp_rows = conn.execute(
            "SELECT version, plan_json FROM video_prompts WHERE product_id = ? ORDER BY version DESC",
            (product_id,),
        ).fetchall()
        used_rows = conn.execute(
            """
            SELECT video_path FROM scheduled_posts
            WHERE product_id = ? AND status IN ('scheduled', 'uploading', 'uploaded_scheduled', 'posted', 'draft')
            """,
            (product_id,),
        ).fetchall()

    for vr in vp_rows:
        try:
            prompts_by_ver[int(vr["version"])] = json.loads(vr["plan_json"])
        except Exception:
            continue

    used_paths = {str(r["video_path"]) for r in used_rows if r["video_path"]}
    unused_videos = [(v, p) for v, p in available if str(p) not in used_paths]
    used_videos = [(v, p) for v, p in available if str(p) in used_paths]
    ordered_available = unused_videos + used_videos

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

    default_title = (prod.get("tiktok_link_title") or "Klik keranjang kuning").strip()[:30] or "Klik keranjang kuning"
    batch_id = f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"

    # Hitung waktu slot
    slots_info: list[dict[str, Any]] = []
    now = datetime.now()

    def _format_caption(slot_idx: int) -> str:
        cap_info = captions[slot_idx % len(captions)]
        cap_hook = str(cap_info.get("caption_hook", "")).strip()
        cap_text = cap_info.get("caption", "").strip()
        hashtags = " ".join(cap_info.get("hashtags") or [])
        cta = cap_info.get("cta", "").strip()
        body = f"{cap_hook}\n\n{cap_text}".strip() if cap_hook and not cap_text.lower().startswith(cap_hook.lower()) else cap_text
        return f"{body}\n\n{cta}\n{hashtags}".strip()

    def _format_plan_caption(plan_dict: dict[str, Any]) -> str | None:
        if not isinstance(plan_dict, dict):
            return None
        cap_text = str(plan_dict.get("caption") or "").strip()
        cap_hook = str(plan_dict.get("caption_hook") or plan_dict.get("hook") or "").strip()
        if not cap_text and not cap_hook:
            return None
        hashtags = " ".join(str(h).strip() for h in (plan_dict.get("hashtags") or []) if str(h).strip())
        cta = str(plan_dict.get("cta") or "").strip()
        body = (
            f"{cap_hook}\n\n{cap_text}".strip()
            if cap_hook and not cap_text.lower().startswith(cap_hook.lower())
            else (cap_text or cap_hook)
        )
        return "\n\n".join(part for part in (body, cta, hashtags) if part).strip()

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
            slots_info.append({
                "slot_no": i + 1,
                "scheduled_time": slot_dt.strftime("%Y-%m-%d %H:%M"),
                "caption": None,
            })

    # Persiapkan file video (prioritas versi yang belum pernah tayang + variasi ffmpeg jika perlu)
    import tiktok_uploader

    created_rows: list[dict[str, Any]] = []
    with db_session(db_path) as conn:
        for i, slot in enumerate(slots_info):
            if i < len(ordered_available):
                video_ver, src_video = ordered_available[i]
                target_video = src_video
            else:
                video_ver, src_video = ordered_available[i % len(ordered_available)]
                var_dir = config.VIDEOS_DIR / str(product_id) / f"v{video_ver}" / "variations"
                target_video = var_dir / f"slot_{slot['slot_no']}.mp4"
                if not target_video.exists():
                    try:
                        tiktok_uploader.create_video_variation(src_video, target_video, slot["slot_no"])
                    except Exception as e:
                        logger.warning("Gagal membuat variasi video slot %d: %s", slot["slot_no"], e)
                        target_video = src_video

            caption = slot["caption"]
            if not caption:
                ver_caption = _format_plan_caption(prompts_by_ver.get(video_ver, {})) if i < len(ordered_available) else None
                caption = ver_caption or _format_caption(i) or captions[0].get("caption", prod["name"])
            cursor = conn.execute(
                """
                INSERT INTO scheduled_posts (
                    product_id, batch_id, slot_no, scheduled_time, caption,
                    video_path, tiktok_product_id, tiktok_link_title,
                    post_mode, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?)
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
        SELECT sp.*, p.name AS product_name, p.url AS product_url,
               (SELECT local_path FROM images img WHERE img.product_id = p.id ORDER BY position ASC LIMIT 1) AS thumbnail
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
        items = [dict(r) for r in rows]

    vid_cache: dict[int, list[dict[str, str]]] = {}
    for item in items:
        pid = int(item["product_id"])
        if pid not in vid_cache:
            vid_cache[pid] = [
                {"label": f"v{v}/final.mp4", "path": str(p)}
                for v, p in _find_available_videos(pid, db_path=db_path)
            ]
        item["available_videos"] = vid_cache[pid]
    return items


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
        if not row:
            return None
        post = dict(row)
    post["available_videos"] = [
        {"label": f"v{v}/final.mp4", "path": str(p)}
        for v, p in _find_available_videos(int(post["product_id"]), db_path=db_path)
    ]
    return post


def execute_scheduled_post(post_id: int, db_path: Path | str | None = None) -> dict[str, Any]:
    """Eksekusi upload satu scheduled post ke TikTok Studio."""
    import tiktok_uploader

    post = get_scheduled_post(post_id, db_path=db_path)
    if not post:
        raise ValidationError(f"Scheduled post #{post_id} tidak ditemukan.")

    if post["status"] in ("uploaded_scheduled", "posted", "draft"):
        return {"status": post["status"], "message": "Task sudah dieksekusi sebelumnya."}

    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE scheduled_posts SET status = 'uploading' WHERE id = ?",
            (post_id,),
        )

    try:
        res = tiktok_uploader.upload_to_tiktok_studio(
            video_path=post["video_path"],
            caption=post["caption"],
            tiktok_product_id=post.get("tiktok_product_id"),
            tiktok_link_title=(post.get("tiktok_link_title") or "").strip() or "Klik keranjang kuning",
            product_name=post.get("product_name"),
            post_mode=post.get("post_mode", "schedule"),
            scheduled_time=post.get("scheduled_time"),
            ai_label=config.TIKTOK_AI_LABEL,
        )

        final_status = res.get("status", "uploaded_scheduled")
        if final_status == "scheduled":
            final_status = "uploaded_scheduled"
        ai_applied = bool(res.get("ai_label_ok", False))
        with db_session(db_path) as conn:
            conn.execute(
                """
                UPDATE scheduled_posts
                SET status = ?, ai_label_applied = ?, result_message = ?, executed_at = ?
                WHERE id = ?
                """,
                (final_status, ai_applied, res.get("message"), _now_iso(), post_id),
            )
        return res
    except Exception as e:
        err_msg = str(e)
        with db_session(db_path) as conn:
            conn.execute(
                """
                UPDATE scheduled_posts
                SET status = 'failed',
                    retry_count = COALESCE(retry_count, 0) + 1,
                    result_message = ?,
                    executed_at = ?
                WHERE id = ?
                """,
                (err_msg, _now_iso(), post_id),
            )
        raise


def list_products_for_mass_schedule(db_path: Path | str | None = None) -> list[dict[str, Any]]:
    """Daftar produk beserta status kesiapan untuk penjadwalan massal (final.mp4 + tiktok_product_id)."""
    products = list_products(db_path=db_path)
    out: list[dict[str, Any]] = []
    for p in products:
        videos = _find_available_videos(p["id"], db_path=db_path)
        has_video = len(videos) > 0
        has_tiktok_id = bool((p.get("tiktok_product_id") or "").strip())
        ready = has_video
        out.append({
            "id": p["id"],
            "name": p["name"],
            "price": p.get("price"),
            "sold": p.get("sold"),
            "tiktok_product_id": p.get("tiktok_product_id"),
            "tiktok_link_title": p.get("tiktok_link_title"),
            "thumbnail": p.get("thumbnail"),
            "video_count": len(videos),
            "has_video": has_video,
            "has_tiktok_id": has_tiktok_id,
            "ready": ready,
            "reason": "Siap dijadwalkan" if ready else "Belum ada final.mp4",
        })
    return out


def recommend_mass_schedule(
    product_ids: list[int],
    start_date: str,
    slots_per_product: int = 2,
    min_gap_minutes: int = 60,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Minta AI merekomendasikan jam tayang terbaik per produk dengan menghindari slot eksisting."""
    if not product_ids:
        raise ValidationError("Pilih minimal 1 produk untuk dicek rekomendasi jam AI.")

    selected: list[dict[str, Any]] = []
    for pid in product_ids:
        prod = get_product(pid, db_path=db_path)
        if prod:
            selected.append(prod)
    if not selected:
        raise ValidationError("Produk yang dipilih tidak ditemukan.")

    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT scheduled_time FROM scheduled_posts WHERE status IN ('scheduled', 'uploading', 'uploaded_scheduled') AND scheduled_time IS NOT NULL"
        ).fetchall()
    existing_times = [r["scheduled_time"] for r in rows if r["scheduled_time"]]

    import generator

    return generator.recommend_schedule_slots(
        products=selected,
        start_date=start_date,
        slots_per_product=max(1, min(6, slots_per_product)),
        min_gap_minutes=max(15, min_gap_minutes),
        existing_times=existing_times,
    )


def create_mass_schedule(
    items: list[dict[str, Any]],
    post_mode: str = "schedule",
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Buat batch jadwal TikTok Studio untuk banyak produk sekaligus."""
    if not items:
        raise ValidationError("Pilih minimal 1 produk untuk dijadwalkan.")

    batches: list[dict[str, Any]] = []
    total_slots = 0
    for item in items:
        pid = int(item["product_id"])
        times = [t.strip() for t in item.get("times", []) if t and t.strip()]
        if not times:
            continue
        custom_slots = [{"scheduled_time": t} for t in times]
        res = create_schedule_batch(
            product_id=pid,
            slot_count=len(custom_slots),
            post_mode=post_mode,
            custom_slots=custom_slots,
            db_path=db_path,
        )
        batches.append(res)
        total_slots += res["slot_count"]

    if total_slots == 0:
        raise ValidationError("Tidak ada slot waktu valid yang dikirim untuk dijadwalkan.")

    return {
        "product_count": len(batches),
        "total_slots": total_slots,
        "batches": batches,
    }


def create_rolling_schedule(
    product_ids: list[int],
    slots_per_product: int = 2,
    start_time: str | None = None,
    interval_hours: float = 4.0,
    post_mode: str = "schedule",
    auto_match_videos: bool = False,
    per_product_slots: dict[int, int] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Buat jadwal rolling (A -> B -> C -> A) agar produk berbeda tayang bergantian."""
    if not product_ids:
        raise ValidationError("Pilih minimal 1 produk untuk dijadwalkan rolling.")
    if interval_hours <= 0:
        raise ValidationError("Jeda antar-post rolling harus lebih dari 0 jam.")

    slots_each = max(1, min(6, int(slots_per_product))) if not auto_match_videos else 1
    unique_pids = list(dict.fromkeys(int(pid) for pid in product_ids))

    target_counts: dict[int, int] = {}
    for pid in unique_pids:
        if per_product_slots and pid in per_product_slots:
            target_counts[pid] = max(1, min(12, int(per_product_slots[pid])))
        elif auto_match_videos:
            vids = _find_available_videos(pid, db_path=db_path)
            target_counts[pid] = max(1, min(12, len(vids)))
        else:
            target_counts[pid] = slots_each

    now = datetime.now()
    if start_time and start_time.strip():
        raw = start_time.strip().replace("T", " ")
        try:
            cursor_dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
        except ValueError as e:
            raise ValidationError("Format waktu mulai rolling harus YYYY-MM-DD HH:MM.") from e
    else:
        cursor_dt = (now + timedelta(hours=1)).replace(second=0, microsecond=0)
        if cursor_dt.minute % 5 != 0:
            cursor_dt += timedelta(minutes=5 - (cursor_dt.minute % 5))

    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT scheduled_time FROM scheduled_posts WHERE status IN ('scheduled', 'uploading', 'uploaded_scheduled') AND scheduled_time IS NOT NULL"
        ).fetchall()
    occupied = {str(r["scheduled_time"]).strip() for r in rows if r["scheduled_time"]}

    per_product_times: dict[int, list[str]] = {pid: [] for pid in unique_pids}
    step = timedelta(hours=float(interval_hours))
    max_rounds = max(target_counts.values())
    for _round in range(max_rounds):
        for pid in unique_pids:
            if len(per_product_times[pid]) >= target_counts[pid]:
                continue
            while cursor_dt.strftime("%Y-%m-%d %H:%M") in occupied:
                cursor_dt += step
            slot_str = cursor_dt.strftime("%Y-%m-%d %H:%M")
            occupied.add(slot_str)
            per_product_times[pid].append(slot_str)
            cursor_dt += step

    items = [{"product_id": pid, "times": times} for pid, times in per_product_times.items() if times]
    return create_mass_schedule(items=items, post_mode=post_mode, db_path=db_path)


def auto_prepare_and_schedule(
    product_ids: list[int],
    slots_per_product: int = 2,
    style: str = "storytelling",
    duration: int = 24,
    has_voiceover: bool = True,
    flow_model: str = "omni-flash",
    schedule_mode: str = "rolling",
    start_time: str | None = None,
    interval_hours: float = 4.0,
    post_mode: str = "schedule",
    auto_match_videos: bool = False,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """
    Pipeline otomatis dari draft produk di halaman Schedule:
    - Untuk setiap produk, cek jumlah final.mp4 yang sudah ada.
    - Buat kekurangannya saja: render prompt yang belum jadi video, lalu generate+render prompt baru bila masih kurang.
    - Jika satu produk gagal, catat error dan lanjut ke produk berikutnya.
    - Produk yang siap langsung dijadwalkan ke scheduled_posts.
    """
    if not product_ids:
        raise ValidationError("Pilih minimal 1 produk untuk diproses.")

    unique_pids = list(dict.fromkeys(int(pid) for pid in product_ids))
    ready_pids: list[int] = []
    failed_products: list[dict[str, Any]] = []
    generated_prompts = 0
    rendered_videos = 0

    for pid in unique_pids:
        try:
            prod = get_product(pid, db_path=db_path)
            if not prod:
                raise ValidationError(f"Produk #{pid} tidak ditemukan.")

            existing = _find_available_videos(pid, db_path=db_path)
            existing_vers = {v for v, _ in existing}
            target_videos = (
                max(1, len(existing))
                if auto_match_videos
                else max(1, min(6, int(slots_per_product)))
            )
            need = max(0, target_videos - len(existing))

            if need > 0:
                with db_session(db_path) as conn:
                    vp_rows = conn.execute(
                        "SELECT version FROM video_prompts WHERE product_id = ? ORDER BY version ASC",
                        (pid,),
                    ).fetchall()
                unrendered_vers = [int(r["version"]) for r in vp_rows if int(r["version"]) not in existing_vers]

                for ver in unrendered_vers:
                    if need <= 0:
                        break
                    render_flow(pid, version=ver, model=flow_model, db_path=db_path)
                    rendered_videos += 1
                    need -= 1

                while need > 0:
                    new_ver = generate_prompt(
                        pid,
                        style=style,
                        duration=duration,
                        use_vision=True,
                        has_voiceover=has_voiceover,
                        db_path=db_path,
                    )
                    generated_prompts += 1
                    render_flow(pid, version=new_ver, model=flow_model, db_path=db_path)
                    rendered_videos += 1
                    need -= 1

            ready_pids.append(pid)
        except Exception as e:
            logger.warning("Auto-pipeline gagal untuk produk #%d: %s", pid, e)
            failed_products.append({"product_id": pid, "error": str(e)[:200]})

    total_slots = 0
    if ready_pids:
        if schedule_mode == "mass":
            batches_created = 0
            for pid in ready_pids:
                vids = _find_available_videos(pid, db_path=db_path)
                slot_n = max(1, len(vids)) if auto_match_videos else max(1, min(6, int(slots_per_product)))
                res = create_schedule_batch(
                    product_id=pid,
                    slot_count=slot_n,
                    start_time=start_time,
                    interval_hours=interval_hours,
                    post_mode=post_mode,
                    db_path=db_path,
                )
                total_slots += res["slot_count"]
                batches_created += 1
        else:
            res = create_rolling_schedule(
                product_ids=ready_pids,
                slots_per_product=slots_per_product,
                start_time=start_time,
                interval_hours=interval_hours,
                post_mode=post_mode,
                auto_match_videos=auto_match_videos,
                db_path=db_path,
            )
            total_slots = res["total_slots"]

    return {
        "total_products": len(unique_pids),
        "succeeded_products": len(ready_pids),
        "failed_products": failed_products,
        "generated_prompts": generated_prompts,
        "rendered_videos": rendered_videos,
        "total_slots": total_slots,
    }


def recover_stale_posting_schedules(db_path: Path | str | None = None) -> int:
    """Pulihkan jadwal yang macet di status 'uploading' kembali ke 'scheduled'."""
    with db_session(db_path) as conn:
        cursor = conn.execute(
            """
            UPDATE scheduled_posts
            SET status = 'scheduled',
                result_message = 'Dipulihkan dari status uploading macet'
            WHERE status = 'uploading'
            """
        )
        return int(cursor.rowcount or 0)


def update_scheduled_post(
    post_id: int,
    scheduled_time: str | None = None,
    caption: str | None = None,
    video_path: str | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Edit jam tayang, caption, atau file video pada jadwal berstatus scheduled/failed."""
    post = get_scheduled_post(post_id, db_path=db_path)
    if not post:
        raise ValidationError(f"Jadwal #{post_id} tidak ditemukan.")
    if post["status"] not in ("scheduled", "failed"):
        raise ValidationError(
            f"Jadwal #{post_id} berstatus '{post['status']}' dan tidak bisa diedit."
        )

    updates: dict[str, Any] = {}
    if scheduled_time is not None:
        raw = scheduled_time.strip().replace("T", " ")
        try:
            dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
        except ValueError as e:
            raise ValidationError("Format waktu jadwal harus YYYY-MM-DD HH:MM.") from e
        updates["scheduled_time"] = dt.strftime("%Y-%m-%d %H:%M")

    if caption is not None:
        clean_cap = caption.strip()
        if not clean_cap:
            raise ValidationError("Caption tidak boleh kosong.")
        updates["caption"] = clean_cap

    if video_path is not None and video_path.strip():
        cand = Path(video_path.strip())
        if not cand.exists() or not cand.is_file() or cand.stat().st_size == 0:
            raise ValidationError(f"File video tidak ditemukan atau kosong: {video_path}")
        updates["video_path"] = str(cand)

    if not updates:
        return post

    set_clause = ", ".join(f"{k} = ?" for k in updates)
    params = list(updates.values()) + [post_id]
    with db_session(db_path) as conn:
        conn.execute(f"UPDATE scheduled_posts SET {set_clause} WHERE id = ?", params)
    return get_scheduled_post(post_id, db_path=db_path) or post


def _execute_schedules_by_status(
    target_status: str, db_path: Path | str | None = None
) -> dict[str, Any]:
    """Jalankan semua antrean dengan status tertentu secara berurutan ke TikTok Studio."""
    import random
    import time

    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT id FROM scheduled_posts WHERE status = ? ORDER BY scheduled_time ASC, id ASC",
            (target_status,),
        ).fetchall()

    post_ids = [int(r["id"]) for r in rows]
    succeeded = 0
    failed = 0
    delay_min = max(0.0, float(getattr(config, "TIKTOK_UPLOAD_DELAY_MIN", 15.0)))
    delay_max = max(delay_min, float(getattr(config, "TIKTOK_UPLOAD_DELAY_MAX", 45.0)))

    for idx, pid in enumerate(post_ids):
        try:
            execute_scheduled_post(pid, db_path=db_path)
            succeeded += 1
        except Exception as e:
            logger.warning("Gagal eksekusi scheduled post #%d: %s", pid, e)
            failed += 1
        if idx < len(post_ids) - 1 and delay_max > 0:
            time.sleep(random.uniform(delay_min, delay_max))

    return {"total": len(post_ids), "succeeded": succeeded, "failed": failed}


def execute_all_pending_schedules(db_path: Path | str | None = None) -> dict[str, Any]:
    """Jalankan semua antrean berstatus scheduled secara berurutan ke TikTok Studio."""
    return _execute_schedules_by_status("scheduled", db_path=db_path)


def execute_all_failed_schedules(db_path: Path | str | None = None) -> dict[str, Any]:
    """Jalankan ulang semua antrean berstatus failed secara berurutan ke TikTok Studio."""
    return _execute_schedules_by_status("failed", db_path=db_path)


def reschedule_post(
    post_id: int, new_scheduled_time: str, db_path: Path | str | None = None
) -> dict[str, Any]:
    """Ubah waktu tayang jadwal dan reset status menjadi scheduled agar bisa dijalankan ulang."""
    raw = (new_scheduled_time or "").strip().replace("T", " ")
    if len(raw) == 16:
        pass
    try:
        dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
    except ValueError as e:
        raise ValidationError("Format waktu reschedule harus YYYY-MM-DD HH:MM.") from e

    formatted = dt.strftime("%Y-%m-%d %H:%M")
    with db_session(db_path) as conn:
        row = conn.execute("SELECT id FROM scheduled_posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            raise ValidationError(f"Jadwal #{post_id} tidak ditemukan.")
        conn.execute(
            """
            UPDATE scheduled_posts
            SET scheduled_time = ?, status = 'scheduled', result_message = NULL, executed_at = NULL
            WHERE id = ?
            """,
            (formatted, post_id),
        )
    updated = get_scheduled_post(post_id, db_path=db_path)
    assert updated is not None
    return updated


def reschedule_failed_posts(
    start_time: str | None = None,
    interval_minutes: int = 60,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Jadwalkan ulang semua antrean berstatus failed menjadi scheduled dengan jeda berurutan."""
    if interval_minutes < 1:
        raise ValidationError("Jeda reschedule minimal 1 menit.")

    if start_time and start_time.strip():
        raw = start_time.strip().replace("T", " ")
        try:
            base_dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
        except ValueError as e:
            raise ValidationError("Format waktu mulai harus YYYY-MM-DD HH:MM.") from e
    else:
        base_dt = (datetime.now() + timedelta(hours=1)).replace(second=0, microsecond=0)
        if base_dt.minute % 5 != 0:
            base_dt += timedelta(minutes=5 - (base_dt.minute % 5))

    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT id FROM scheduled_posts WHERE status = 'failed' ORDER BY scheduled_time ASC, id ASC"
        ).fetchall()
        post_ids = [int(r["id"]) for r in rows]
        if not post_ids:
            return {"count": 0, "post_ids": []}

        for idx, pid in enumerate(post_ids):
            slot_dt = base_dt + timedelta(minutes=idx * interval_minutes)
            conn.execute(
                """
                UPDATE scheduled_posts
                SET scheduled_time = ?, status = 'scheduled', result_message = NULL, executed_at = NULL
                WHERE id = ? AND status = 'failed'
                """,
                (slot_dt.strftime("%Y-%m-%d %H:%M"), pid),
            )

    return {"count": len(post_ids), "post_ids": post_ids}


def _match_tiktok_post(local_post: dict[str, Any], remote_posts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Cocokkan post lokal dengan daftar video di TikTok Studio berdasarkan video_id atau caption."""
    local_vid = str(local_post.get("tiktok_video_id") or "").strip()
    if local_vid:
        for rp in remote_posts:
            if str(rp.get("tiktok_video_id") or "").strip() == local_vid:
                return rp

    local_cap = " ".join(str(local_post.get("caption") or "").lower().split())
    if not local_cap:
        return None
    snippet = local_cap[:45]
    for rp in remote_posts:
        rcap = " ".join(str(rp.get("caption") or "").lower().split())
        if not rcap:
            continue
        if snippet in rcap or rcap[:45] in local_cap:
            return rp
    return None


def verify_published_posts(db_path: Path | str | None = None) -> dict[str, Any]:
    """
    Verifikasi status tayang di TikTok Studio untuk post berstatus 'uploaded_scheduled'
    yang jadwalnya sudah lewat, serta cek ulang post 'failed' (retry maks 1x bila belum tayang).
    """
    from zoneinfo import ZoneInfo
    import tiktok_uploader

    now_wib = datetime.now(ZoneInfo("Asia/Jakarta")).replace(tzinfo=None)
    with db_session(db_path) as conn:
        candidates = conn.execute(
            """
            SELECT * FROM scheduled_posts
            WHERE status IN ('uploaded_scheduled', 'failed')
            ORDER BY scheduled_time ASC, id ASC
            """
        ).fetchall()

    if not candidates:
        return {"checked": 0, "verified_posted": 0, "marked_failed": 0, "retried": 0}

    remote_posts = tiktok_uploader.fetch_tiktok_studio_posts()
    verified_posted = 0
    marked_failed = 0
    retried = 0
    checked = 0

    for row in candidates:
        post = dict(row)
        pid = int(post["id"])
        st = post["status"]
        sched_raw = str(post.get("scheduled_time") or "").strip().replace("T", " ")
        sched_dt: datetime | None = None
        if sched_raw:
            try:
                sched_dt = datetime.strptime(sched_raw[:16], "%Y-%m-%d %H:%M")
            except ValueError:
                sched_dt = None

        if st == "uploaded_scheduled" and sched_dt and sched_dt > now_wib and post.get("post_mode") == "schedule":
            continue

        checked += 1
        matched = _match_tiktok_post(post, remote_posts)
        if matched and matched.get("status") == "posted":
            now_iso = _now_iso()
            vid_id = matched.get("tiktok_video_id") or post.get("tiktok_video_id")
            with db_session(db_path) as conn:
                conn.execute(
                    """
                    UPDATE scheduled_posts
                    SET status = 'posted',
                        tiktok_video_id = ?,
                        posted_at = COALESCE(posted_at, ?),
                        result_message = 'Tayang terverifikasi di TikTok Studio'
                    WHERE id = ?
                    """,
                    (vid_id, now_iso, pid),
                )
                if matched.get("views") is not None:
                    conn.execute(
                        "INSERT INTO post_metrics (post_id, views, fetched_at) VALUES (?, ?, ?)",
                        (pid, int(matched["views"]), now_iso),
                    )
            verified_posted += 1
        elif st == "uploaded_scheduled" and sched_dt and (now_wib - sched_dt) > timedelta(minutes=60) and not matched:
            with db_session(db_path) as conn:
                conn.execute(
                    """
                    UPDATE scheduled_posts
                    SET status = 'failed',
                        result_message = 'Tidak ditemukan di TikTok Studio setelah jadwal lewat'
                    WHERE id = ?
                    """,
                    (pid,),
                )
            marked_failed += 1
        elif st == "failed" and int(post.get("retry_count") or 0) < 1 and not matched:
            login_info = tiktok_uploader.check_tiktok_login_status()
            if login_info.get("logged_in"):
                try:
                    execute_scheduled_post(pid, db_path=db_path)
                    retried += 1
                except Exception as e:
                    logger.warning("Auto-retry post #%d gagal: %s", pid, e)

    return {
        "checked": checked,
        "verified_posted": verified_posted,
        "marked_failed": marked_failed,
        "retried": retried,
    }


def sync_tiktok_views(db_path: Path | str | None = None) -> dict[str, Any]:
    """Sinkronkan angka views terbaru dari TikTok Studio untuk semua post berstatus 'posted'."""
    import tiktok_uploader

    with db_session(db_path) as conn:
        posted_rows = conn.execute(
            """
            SELECT * FROM scheduled_posts
            WHERE status = 'posted'
            ORDER BY scheduled_time DESC, id DESC
            LIMIT 50
            """
        ).fetchall()

    if not posted_rows:
        return {"checked": 0, "synced": 0}

    remote_posts = tiktok_uploader.fetch_tiktok_studio_posts(limit=50)
    now_iso = _now_iso()
    synced = 0

    for row in posted_rows:
        post = dict(row)
        matched = _match_tiktok_post(post, remote_posts)
        if not matched or matched.get("views") is None:
            continue
        vid_id = matched.get("tiktok_video_id") or post.get("tiktok_video_id")
        with db_session(db_path) as conn:
            if vid_id and not post.get("tiktok_video_id"):
                conn.execute(
                    "UPDATE scheduled_posts SET tiktok_video_id = ? WHERE id = ?",
                    (vid_id, post["id"]),
                )
            conn.execute(
                "INSERT INTO post_metrics (post_id, views, fetched_at) VALUES (?, ?, ?)",
                (int(post["id"]), int(matched["views"]), now_iso),
            )
        synced += 1

    return {"checked": len(posted_rows), "synced": synced}


def verify_and_sync_all(db_path: Path | str | None = None) -> dict[str, Any]:
    """Jalankan verifikasi status tayang lalu sinkronkan views terbaru."""
    v_res = verify_published_posts(db_path=db_path)
    s_res = sync_tiktok_views(db_path=db_path)
    return {
        "checked": v_res["checked"],
        "verified_posted": v_res["verified_posted"],
        "marked_failed": v_res["marked_failed"],
        "retried": v_res["retried"],
        "views_synced": s_res["synced"],
    }


def get_dashboard_summary(db_path: Path | str | None = None) -> dict[str, Any]:
    """Ringkasan metrik Dashboard hari ini (zona waktu Asia/Jakarta) + daftar perlu tindakan."""
    from zoneinfo import ZoneInfo

    wib = ZoneInfo("Asia/Jakarta")
    now_wib = datetime.now(wib)
    today_str = now_wib.strftime("%Y-%m-%d")

    days_id = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
    months_id = [
        "", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
        "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
    ]
    today_label = f"{days_id[now_wib.weekday()]}, {now_wib.day} {months_id[now_wib.month]} {now_wib.year}"

    with db_session(db_path) as conn:
        today_rows = conn.execute(
            """
            SELECT sp.*, p.name AS product_name,
                   (SELECT pm.views FROM post_metrics pm WHERE pm.post_id = sp.id ORDER BY pm.fetched_at DESC, pm.id DESC LIMIT 1) AS latest_views
            FROM scheduled_posts sp
            JOIN products p ON p.id = sp.product_id
            WHERE sp.scheduled_time LIKE ?
              AND sp.status != 'cancelled'
            ORDER BY sp.scheduled_time ASC, sp.id ASC
            """,
            (f"{today_str}%",),
        ).fetchall()

        ai_missing_rows = conn.execute(
            """
            SELECT sp.id, sp.product_id, sp.scheduled_time, p.name AS product_name
            FROM scheduled_posts sp
            JOIN products p ON p.id = sp.product_id
            WHERE sp.ai_label_applied IS FALSE
              AND sp.status IN ('uploaded_scheduled', 'posted', 'draft')
            ORDER BY sp.id DESC
            LIMIT 10
            """
        ).fetchall()

        failed_rows = conn.execute(
            """
            SELECT sp.id, sp.product_id, sp.scheduled_time, sp.result_message, p.name AS product_name
            FROM scheduled_posts sp
            JOIN products p ON p.id = sp.product_id
            WHERE sp.status = 'failed'
            ORDER BY sp.scheduled_time DESC, sp.id DESC
            LIMIT 10
            """
        ).fetchall()

        sync_row = conn.execute(
            """
            SELECT status, message, finished_at
            FROM jobs
            WHERE kind IN ('tiktok-verify', 'tiktok-sync-views')
              AND finished_at IS NOT NULL
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

        seven_days_ago = (now_wib - timedelta(days=6)).strftime("%Y-%m-%d")
        chart_rows = conn.execute(
            """
            SELECT substr(sp.scheduled_time, 1, 10) AS post_date,
                   (SELECT pm.views FROM post_metrics pm WHERE pm.post_id = sp.id ORDER BY pm.fetched_at DESC, pm.id DESC LIMIT 1) AS latest_views
            FROM scheduled_posts sp
            WHERE sp.status = 'posted'
              AND substr(sp.scheduled_time, 1, 10) >= ?
            """,
            (seven_days_ago,),
        ).fetchall()

    views_by_day: dict[str, int] = {}
    synced_days: set[str] = set()
    for cr in chart_rows:
        d_str = str(cr["post_date"] or "")
        lv = cr.get("latest_views")
        if d_str and lv is not None:
            synced_days.add(d_str)
            views_by_day[d_str] = views_by_day.get(d_str, 0) + int(lv)

    chart_days: list[dict[str, Any]] = []
    for offset in range(6, -1, -1):
        d = (now_wib - timedelta(days=offset)).date()
        d_str = d.strftime("%Y-%m-%d")
        is_today = offset == 0
        v_val = views_by_day.get(d_str) if d_str in synced_days else None
        chart_days.append(
            {
                "date": d_str,
                "label": "Hari ini" if is_today else d.strftime("%d/%m"),
                "views": v_val,
                "is_today": is_today,
            }
        )
    max_chart_views = max((c["views"] or 0 for c in chart_days), default=0)
    for c in chart_days:
        c["bar_pct"] = int(((c["views"] or 0) / max_chart_views) * 100) if max_chart_views > 0 else 0

    today_posts: list[dict[str, Any]] = []
    today_posted = 0
    today_failed = 0
    views_sum = 0
    has_any_views = False

    for r in today_rows:
        d = dict(r)
        st = d["status"]
        if st == "posted":
            today_posted += 1
        elif st == "failed":
            today_failed += 1
        v = d.get("latest_views")
        if st == "posted" and v is not None:
            views_sum += int(v)
            has_any_views = True
        sched_raw = str(d.get("scheduled_time") or "")
        time_hhmm = sched_raw[11:16] if len(sched_raw) >= 16 else sched_raw
        today_posts.append(
            {
                "id": d["id"],
                "product_id": d["product_id"],
                "product_name": d["product_name"],
                "time_hhmm": time_hhmm,
                "status": st,
                "views": int(v) if v is not None else None,
                "ai_label_applied": d.get("ai_label_applied"),
            }
        )

    issues: list[dict[str, Any]] = []
    for fr in failed_rows:
        issues.append(
            {
                "kind": "failed",
                "post_id": fr["id"],
                "product_name": fr["product_name"],
                "detail": fr["result_message"] or "Upload/tayang gagal",
            }
        )
    for ar in ai_missing_rows:
        issues.append(
            {
                "kind": "ai_label",
                "post_id": ar["id"],
                "product_name": ar["product_name"],
                "detail": "Label konten AI belum aktif pada post ini",
            }
        )

    last_sync_at: str | None = None
    sync_failed = False
    if sync_row:
        sync_failed = sync_row["status"] == "failed"
        try:
            dt_sync = datetime.fromisoformat(str(sync_row["finished_at"]).replace("Z", "+00:00"))
            last_sync_at = dt_sync.astimezone(wib).strftime("%d/%m %H:%M WIB")
        except Exception:
            last_sync_at = str(sync_row["finished_at"])

    return {
        "today_str": today_str,
        "today_label": today_label,
        "today_total": len(today_posts),
        "today_posted": today_posted,
        "today_failed": today_failed,
        "today_views": views_sum if has_any_views else None,
        "today_posts": today_posts,
        "chart_days": chart_days,
        "issues": issues,
        "last_sync_at": last_sync_at,
        "sync_failed": sync_failed,
    }


CANDIDATE_HOURS_WIB = ["12:00", "18:00", "19:30", "21:00"]


def list_ready_videos_for_scheduler(db_path: Path | str | None = None) -> dict[str, Any]:
    """Daftar semua video final.mp4 siap jadwal (per versi) dan daftar produk tanpa video."""
    products = list_products(db_path=db_path)
    with db_session(db_path) as conn:
        used_rows = conn.execute(
            """
            SELECT video_path FROM scheduled_posts
            WHERE status IN ('scheduled', 'uploading', 'uploaded_scheduled', 'posted', 'draft')
              AND video_path IS NOT NULL
            """
        ).fetchall()
    used_paths = {str(r["video_path"]) for r in used_rows}

    ready_videos: list[dict[str, Any]] = []
    products_without_video: list[dict[str, Any]] = []

    for p in products:
        pid = int(p["id"])
        vids = _find_available_videos(pid, db_path=db_path)
        if not vids:
            products_without_video.append({"product_id": pid, "product_name": p["name"]})
            continue
        for ver, vpath in vids:
            already_used = str(vpath) in used_paths
            ready_videos.append(
                {
                    "key": f"{pid}:{ver}",
                    "product_id": pid,
                    "product_name": p["name"],
                    "version": ver,
                    "video_path": str(vpath),
                    "label": f"{p['name']} · v{ver}",
                    "tiktok_product_id": p.get("tiktok_product_id"),
                    "tiktok_link_title": p.get("tiktok_link_title"),
                    "already_used": already_used,
                    "auto_checked": not already_used,
                }
            )

    return {
        "ready_videos": ready_videos,
        "products_without_video": products_without_video,
    }


def _interleave_videos_by_product(videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Urutkan video selang-seling antar produk (A, B, A, B)."""
    buckets: dict[int, list[dict[str, Any]]] = {}
    order: list[int] = []
    for v in videos:
        pid = int(v["product_id"])
        if pid not in buckets:
            buckets[pid] = []
            order.append(pid)
        buckets[pid].append(v)

    result: list[dict[str, Any]] = []
    while any(buckets[pid] for pid in order):
        for pid in order:
            if buckets[pid]:
                result.append(buckets[pid].pop(0))
    return result


def _parse_existing_schedule_dts(db_path: Path | str | None = None) -> list[datetime]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT scheduled_time FROM scheduled_posts
            WHERE status IN ('scheduled', 'uploading', 'uploaded_scheduled')
              AND scheduled_time IS NOT NULL
            """
        ).fetchall()
    out: list[datetime] = []
    for r in rows:
        raw = str(r["scheduled_time"]).strip().replace("T", " ")
        try:
            out.append(datetime.strptime(raw[:16], "%Y-%m-%d %H:%M"))
        except ValueError:
            continue
    return out


def _get_candidate_hours_for_scheduler(db_path: Path | str | None = None) -> list[tuple[str, str]]:
    """
    Kembalikan daftar (jam_HH:MM, alasan):
    - Jika data tayang dengan views >= 20 video, urutkan jam berdasarkan median views akun sendiri.
    - Jika belum cukup, pakai jam kandidat asumsi awal.
    """
    import statistics

    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT sp.scheduled_time,
                   (SELECT pm.views FROM post_metrics pm WHERE pm.post_id = sp.id ORDER BY pm.fetched_at DESC, pm.id DESC LIMIT 1) AS latest_views
            FROM scheduled_posts sp
            WHERE sp.status = 'posted'
              AND sp.scheduled_time IS NOT NULL
            """
        ).fetchall()

    valid_rows = [r for r in rows if r.get("latest_views") is not None]
    if len(valid_rows) < 20:
        return [(h, f"Jam utama {h} WIB") for h in CANDIDATE_HOURS_WIB]

    by_slot: dict[str, list[int]] = {}
    for r in valid_rows:
        raw = str(r["scheduled_time"]).strip()
        hhmm = raw[11:16] if len(raw) >= 16 else ""
        if len(hhmm) == 5 and ":" in hhmm:
            by_slot.setdefault(hhmm, []).append(int(r["latest_views"]))

    if not by_slot:
        return [(h, f"Jam utama {h} WIB") for h in CANDIDATE_HOURS_WIB]

    scored: list[tuple[float, str]] = []
    for hhmm, vals in by_slot.items():
        scored.append((float(statistics.median(vals)), hhmm))
    scored.sort(key=lambda x: (-x[0], x[1]))

    result = [(hhmm, f"Median {int(med):,} views") for med, hhmm in scored[:6]]
    seen = {hhmm for hhmm, _ in result}
    for h in CANDIDATE_HOURS_WIB:
        if h not in seen:
            result.append((h, f"Jam cadangan {h} WIB"))
    return result


def build_schedule_recommendations(
    selected_videos: list[dict[str, Any]],
    spread_days: int = 1,
    min_gap_minutes: int = 60,
    now_wib: datetime | None = None,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Susun slot jam tayang otomatis mengikuti aturan §6 (selang-seling, jeda min 60 menit, overflow hari)."""
    from zoneinfo import ZoneInfo

    if not selected_videos:
        return []

    if now_wib is None:
        now_wib = datetime.now(ZoneInfo("Asia/Jakarta")).replace(tzinfo=None)

    ordered = _interleave_videos_by_product(selected_videos)
    existing_dts = _parse_existing_schedule_dts(db_path=db_path)
    min_gap = timedelta(minutes=max(1, int(min_gap_minutes)))
    min_lead = now_wib + timedelta(minutes=20)
    candidate_hours = _get_candidate_hours_for_scheduler(db_path=db_path)

    spread = 2 if int(spread_days) >= 2 else 1
    taken_dts = list(existing_dts)
    assigned: list[dict[str, Any]] = []

    def _is_slot_free(cand_dt: datetime) -> bool:
        if cand_dt < min_lead:
            return False
        for t in taken_dts:
            if abs(cand_dt - t) < min_gap:
                return False
        return True

    def _find_next_slot(start_day_offset: int) -> tuple[datetime, str]:
        for day_offset in range(start_day_offset, start_day_offset + 14):
            day_date = (now_wib + timedelta(days=day_offset)).date()
            for hhmm, reason in candidate_hours:
                hh, mm = map(int, hhmm.split(":"))
                cand_dt = datetime(day_date.year, day_date.month, day_date.day, hh, mm)
                if _is_slot_free(cand_dt):
                    suffix = " (hari berikutnya)" if day_offset > 0 else ""
                    return cand_dt, f"{reason}{suffix}"
        fallback_dt = (now_wib + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
        return fallback_dt, "Slot cadangan"

    for idx, vid in enumerate(ordered):
        start_day = (idx % 2) if spread == 2 else 0
        slot_dt, reason = _find_next_slot(start_day)
        taken_dts.append(slot_dt)
        assigned.append(
            {
                "key": vid.get("key") or f"{vid['product_id']}:{vid['version']}",
                "product_id": int(vid["product_id"]),
                "product_name": vid["product_name"],
                "version": int(vid["version"]),
                "video_path": vid["video_path"],
                "date": slot_dt.strftime("%Y-%m-%d"),
                "time": slot_dt.strftime("%H:%M"),
                "reason": reason,
                "conflict": False,
                "conflict_reason": None,
            }
        )

    return assigned


def check_slot_conflicts(
    slots: list[dict[str, Any]],
    min_gap_minutes: int = 60,
    db_path: Path | str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Validasi bentrok antar slot dan terhadap antrean DB (jeda minimal min_gap_minutes)."""
    existing_dts = _parse_existing_schedule_dts(db_path=db_path)
    min_gap = timedelta(minutes=max(1, int(min_gap_minutes)))
    parsed: list[tuple[int, datetime | None]] = []

    for i, s in enumerate(slots):
        raw = f"{str(s.get('date') or '').strip()} {str(s.get('time') or '').strip()}"
        try:
            dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            dt = None
        parsed.append((i, dt))

    has_conflict = False
    out: list[dict[str, Any]] = []
    for i, s in enumerate(slots):
        item = dict(s)
        dt = parsed[i][1]
        if dt is None:
            item["conflict"] = True
            item["conflict_reason"] = "Format tanggal/jam tidak valid"
            has_conflict = True
            out.append(item)
            continue

        conflict_msg: str | None = None
        for ex in existing_dts:
            if abs(dt - ex) < min_gap:
                conflict_msg = f"Bentrok dengan antrean {ex.strftime('%d/%m %H:%M')}"
                break
        if not conflict_msg:
            for j, other_dt in parsed:
                if i == j or other_dt is None:
                    continue
                if abs(dt - other_dt) < min_gap:
                    conflict_msg = f"Jeda < {min_gap_minutes} menit dengan slot lain"
                    break

        item["conflict"] = conflict_msg is not None
        item["conflict_reason"] = conflict_msg
        if conflict_msg:
            has_conflict = True
        out.append(item)

    return out, has_conflict


def create_schedule_from_slots(
    slots: list[dict[str, Any]],
    post_mode: str = "schedule",
    min_gap_minutes: int = 60,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Simpan daftar slot terpilih ke scheduled_posts setelah cek tidak ada bentrok."""
    import uuid

    if not slots:
        raise ValidationError("Pilih minimal 1 video untuk dijadwalkan.")

    checked, has_conflict = check_slot_conflicts(slots, min_gap_minutes=min_gap_minutes, db_path=db_path)
    if has_conflict:
        first_err = next((s["conflict_reason"] for s in checked if s.get("conflict")), "Ada jadwal bentrok.")
        raise ValidationError(first_err)

    batch_id = f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
    created = 0
    with db_session(db_path) as conn:
        for idx, s in enumerate(checked, start=1):
            pid = int(s["product_id"])
            prod = get_product(pid, db_path=db_path)
            if not prod:
                raise ValidationError(f"Produk #{pid} tidak ditemukan.")
            ver = int(s.get("version") or 1)
            vp = conn.execute(
                "SELECT plan_json FROM video_prompts WHERE product_id = ? AND version = ?",
                (pid, ver),
            ).fetchone()
            caption = f"Rekomendasi {prod['name']}"
            if vp:
                try:
                    pl = json.loads(vp["plan_json"])
                    hook = str(pl.get("caption_hook") or pl.get("hook") or "").strip()
                    cap = str(pl.get("caption") or "").strip()
                    cta = str(pl.get("cta") or "").strip()
                    tags = " ".join(str(h).strip() for h in (pl.get("hashtags") or []) if str(h).strip())
                    parts = [p for p in (hook, cap, cta, tags) if p]
                    if parts:
                        caption = "\n\n".join(parts)
                except Exception:
                    pass
            sched_str = f"{s['date']} {s['time']}"
            default_title = (prod.get("tiktok_link_title") or "Klik keranjang kuning").strip()[:30] or "Klik keranjang kuning"
            conn.execute(
                """
                INSERT INTO scheduled_posts (
                    product_id, batch_id, slot_no, scheduled_time, caption,
                    video_path, tiktok_product_id, tiktok_link_title,
                    post_mode, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?)
                """,
                (
                    pid,
                    batch_id,
                    idx,
                    sched_str,
                    caption,
                    s["video_path"],
                    prod.get("tiktok_product_id"),
                    default_title,
                    post_mode,
                    _now_iso(),
                ),
            )
            created += 1

    return {"batch_id": batch_id, "total_slots": created}


def bulk_delete_scheduled_posts(
    post_ids: list[int], db_path: Path | str | None = None
) -> int:
    """Hapus beberapa jadwal sekaligus berdasarkan daftar ID."""
    clean_ids = [int(pid) for pid in post_ids if int(pid) > 0]
    if not clean_ids:
        return 0
    placeholders = ",".join("?" for _ in clean_ids)
    with db_session(db_path) as conn:
        cur = conn.execute(
            f"DELETE FROM scheduled_posts WHERE id IN ({placeholders})",
            tuple(clean_ids),
        )
        return cur.rowcount or 0


def delete_product(product_id: int, db_path: Path | str | None = None) -> bool:
    """Hapus produk beserta relasi DB (cascade) dan folder gambar/video lokal."""
    import shutil

    with db_session(db_path) as conn:
        row = conn.execute("SELECT id FROM products WHERE id = ?", (product_id,)).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM jobs WHERE product_id = ?", (product_id,))
        conn.execute("DELETE FROM products WHERE id = ?", (product_id,))

    shutil.rmtree(config.IMAGES_DIR / str(product_id), ignore_errors=True)
    shutil.rmtree(config.VIDEOS_DIR / str(product_id), ignore_errors=True)
    return True


def set_primary_image(
    product_id: int, filename: str, db_path: Path | str | None = None
) -> str:
    """Tukar foto pilihan dengan foto utama (posisi 1) di disk agar menjadi anchor default."""
    import shutil

    safe_name = Path(filename).name
    if not safe_name or safe_name != filename:
        raise ValidationError("Nama file gambar tidak valid.")

    prod = get_product(product_id, db_path=db_path)
    if not prod:
        raise ValidationError(f"Produk #{product_id} tidak ditemukan.")

    imgs = prod.get("images") or []
    if not imgs:
        raise ValidationError("Produk belum memiliki gambar.")

    first_path = Path(imgs[0]["local_path"]).resolve()
    target_path = (config.IMAGES_DIR / str(product_id) / safe_name).resolve()
    if not target_path.exists() or target_path.parent != (config.IMAGES_DIR / str(product_id)).resolve():
        raise ValidationError(f"File gambar {safe_name} tidak ditemukan.")

    if target_path != first_path and first_path.exists():
        tmp = first_path.with_name(f".swap_{first_path.name}")
        shutil.move(str(first_path), str(tmp))
        shutil.move(str(target_path), str(first_path))
        shutil.move(str(tmp), str(target_path))

    shutil.rmtree(config.VIDEOS_DIR / str(product_id) / "_ref_cache", ignore_errors=True)
    return first_path.name


def remove_image_background(
    product_id: int, filename: str, db_path: Path | str | None = None
) -> str:
    """Hapus background foto produk menggunakan rembg lalu komposit ke latar putih polos."""
    import io
    import shutil

    safe_name = Path(filename).name
    if not safe_name or safe_name != filename:
        raise ValidationError("Nama file gambar tidak valid.")

    prod = get_product(product_id, db_path=db_path)
    if not prod:
        raise ValidationError(f"Produk #{product_id} tidak ditemukan.")

    prod_dir = (config.IMAGES_DIR / str(product_id)).resolve()
    target_path = (prod_dir / safe_name).resolve()
    if not target_path.exists() or target_path.parent != prod_dir:
        raise ValidationError(f"File gambar {safe_name} tidak ditemukan.")

    try:
        from PIL import Image
        from rembg import remove
    except ImportError as e:
        raise ValidationError(f"Library rembg/Pillow belum terpasang: {e}")

    raw_bytes = target_path.read_bytes()
    cutout_bytes = remove(raw_bytes)
    rgba = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
    white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    composited = Image.alpha_composite(white_bg, rgba).convert("RGB")

    ext = target_path.suffix.lower()
    fmt = "PNG" if ext == ".png" else ("WEBP" if ext == ".webp" else "JPEG")
    save_kwargs = {"quality": 95} if fmt in ("JPEG", "WEBP") else {}
    composited.save(target_path, format=fmt, **save_kwargs)

    shutil.rmtree(config.VIDEOS_DIR / str(product_id) / "_ref_cache", ignore_errors=True)
    return target_path.name


def update_scene_reference_image(
    product_id: int,
    version: int,
    scene_no: int,
    reference_image: str | None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Perbarui foto referensi (atau ubah ke AI Clip) pada satu scene di plan_json."""
    prompt_rec = get_prompt(product_id, version, db_path=db_path)
    if not prompt_rec:
        raise ValidationError(f"Prompt v{version} untuk produk #{product_id} tidak ditemukan.")

    ref_clean = Path(reference_image).name if (reference_image or "").strip() else None
    if ref_clean:
        img_path = (config.IMAGES_DIR / str(product_id) / ref_clean).resolve()
        if not img_path.exists() or img_path.parent != (config.IMAGES_DIR / str(product_id)).resolve():
            raise ValidationError(f"Gambar referensi {ref_clean} tidak ditemukan.")

    plan = prompt_rec["plan"]
    found = False
    for sc in plan.get("scenes", []):
        if int(sc.get("scene_no", 0)) == int(scene_no):
            if ref_clean:
                sc["visual_type"] = "product_photo"
                sc["reference_image"] = ref_clean
            else:
                sc["visual_type"] = "ai_clip"
                sc["reference_image"] = None
            found = True
            break

    if not found:
        raise ValidationError(f"Scene #{scene_no} tidak ditemukan pada prompt v{version}.")

    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE video_prompts SET plan_json = ? WHERE product_id = ? AND version = ?",
            (json.dumps(plan, ensure_ascii=False), product_id, version),
        )
    return plan
