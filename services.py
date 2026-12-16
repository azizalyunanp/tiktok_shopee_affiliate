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
            WHERE product_id = ? AND status IN ('pending', 'posting', 'scheduled', 'posted', 'draft')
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
            tiktok_link_title=(post.get("tiktok_link_title") or "").strip() or "Klik keranjang kuning",
            product_name=post.get("product_name"),
            post_mode=post.get("post_mode", "schedule"),
            scheduled_time=post.get("scheduled_time"),
            ai_label=config.TIKTOK_AI_LABEL,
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
            "SELECT scheduled_time FROM scheduled_posts WHERE status IN ('pending', 'posting', 'scheduled') AND scheduled_time IS NOT NULL"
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
            "SELECT scheduled_time FROM scheduled_posts WHERE status IN ('pending', 'posting', 'scheduled') AND scheduled_time IS NOT NULL"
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


def recover_stale_posting_schedules(db_path: Path | str | None = None) -> int:
    """Pulihkan jadwal yang macet di status 'posting' kembali ke 'pending'."""
    with db_session(db_path) as conn:
        cursor = conn.execute(
            """
            UPDATE scheduled_posts
            SET status = 'pending',
                result_message = 'Dipulihkan dari status posting macet'
            WHERE status = 'posting'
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
    """Edit jam tayang, caption, atau file video pada jadwal berstatus pending/failed."""
    post = get_scheduled_post(post_id, db_path=db_path)
    if not post:
        raise ValidationError(f"Jadwal #{post_id} tidak ditemukan.")
    if post["status"] not in ("pending", "failed"):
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
    """Jalankan semua antrean berstatus pending secara berurutan ke TikTok Studio."""
    return _execute_schedules_by_status("pending", db_path=db_path)


def execute_all_failed_schedules(db_path: Path | str | None = None) -> dict[str, Any]:
    """Jalankan ulang semua antrean berstatus failed secara berurutan ke TikTok Studio."""
    return _execute_schedules_by_status("failed", db_path=db_path)


def reschedule_post(
    post_id: int, new_scheduled_time: str, db_path: Path | str | None = None
) -> dict[str, Any]:
    """Ubah waktu tayang jadwal dan reset status menjadi pending agar bisa dijalankan ulang."""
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
            SET scheduled_time = ?, status = 'pending', result_message = NULL, executed_at = NULL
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
    """Jadwalkan ulang semua antrean berstatus failed menjadi pending dengan jeda berurutan."""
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
                SET scheduled_time = ?, status = 'pending', result_message = NULL, executed_at = NULL
                WHERE id = ? AND status = 'failed'
                """,
                (slot_dt.strftime("%Y-%m-%d %H:%M"), pid),
            )

    return {"count": len(post_ids), "post_ids": post_ids}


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
