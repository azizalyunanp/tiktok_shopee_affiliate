from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import anthropic
import config
from db import db_session
from models import GenerationError, ValidationError
import schema
import services

logger = logging.getLogger(__name__)

PROMPT_FILE = Path(__file__).parent / "prompts" / "video_plan_system.txt"


def _get_system_prompt() -> str:
    if PROMPT_FILE.exists():
        return PROMPT_FILE.read_text(encoding="utf-8")
    return "Kamu adalah penulis skrip dan prompt video affiliate faceless TikTok. Hasilkan JSON valid sesuai skema."


def _extract_response_text(resp: Any) -> str:
    """Ekstrak teks dari respon Anthropic SDK atau OpenAI-compatible proxy."""
    if hasattr(resp, "content") and resp.content:
        item = resp.content[0]
        if hasattr(item, "text"):
            return item.text
        if isinstance(item, dict) and "text" in item:
            return item["text"]
    choices = getattr(resp, "choices", None)
    if choices and len(choices) > 0:
        c = choices[0]
        if isinstance(c, dict):
            msg = c.get("message", {})
            return msg.get("content", "")
        if hasattr(c, "message"):
            return getattr(c.message, "content", "")
    raise ValueError(f"Tidak dapat mengekstrak teks dari respon API: {resp}")


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError(f"Tidak dapat menemukan objek JSON di dalam respon: {text[:200]}")
    json_str = text[start : end + 1]
    return json.loads(json_str)


def _normalize_plan(plan: dict[str, Any], default_duration: int = 24) -> dict[str, Any]:
    """Normalisasi alias kunci jika model menghasilkan variasi penamaan field."""
    if not isinstance(plan, dict):
        return plan
    if not plan.get("aspect_ratio"):
        plan["aspect_ratio"] = "9:16"
    if not plan.get("video_title"):
        plan["video_title"] = str(plan.get("hook") or "Video Affiliate Faceless")[:60]
    if not plan.get("total_duration_sec"):
        plan["total_duration_sec"] = default_duration
    if not plan.get("hashtags") or not isinstance(plan.get("hashtags"), list):
        import re
        caption = str(plan.get("caption", ""))
        tags = re.findall(r"#\w+", caption)
        plan["hashtags"] = tags if tags else ["#affiliate", "#racuntiktok", "#fyp"]

    scenes = plan.get("scenes")
    if isinstance(scenes, list):
        for idx, sc in enumerate(scenes, start=1):
            if not isinstance(sc, dict):
                continue
            if "scene_no" not in sc and "scene_number" in sc:
                sc["scene_no"] = sc["scene_number"]
            elif "scene_no" not in sc:
                sc["scene_no"] = idx
            if "visual_type" not in sc and "type" in sc:
                sc["visual_type"] = sc["type"]
            if "camera_motion" not in sc:
                sc["camera_motion"] = "slow zoom in"

    claims = plan.get("claims_used")
    if isinstance(claims, list):
        valid_sources = {"description", "price", "sold", "rating"}
        for c in claims:
            if isinstance(c, dict) and c.get("source_field") not in valid_sources:
                c["source_field"] = "description"

    # Pastikan CTA dan ending scene mengarah ke 'klik keranjang kuning'
    if not plan.get("cta") or "keranjang kuning" not in str(plan.get("cta", "")).lower():
        plan["cta"] = "Klik keranjang kuning sekarang sebelum kehabisan!"

    if isinstance(scenes, list) and len(scenes) > 0:
        last_scene = scenes[-1]
        if isinstance(last_scene, dict):
            vo = str(last_scene.get("voiceover", ""))
            if "keranjang kuning" not in vo.lower():
                last_scene["voiceover"] = f"{vo} Yuk klik keranjang kuning sekarang!".strip()
            ost = str(last_scene.get("on_screen_text", ""))
            if "keranjang" not in ost.lower() and len(ost.split()) <= 5:
                last_scene["on_screen_text"] = "Klik Keranjang Kuning"

    vo_full = str(plan.get("voiceover_full", ""))
    if "keranjang kuning" not in vo_full.lower():
        plan["voiceover_full"] = f"{vo_full} Yuk langsung klik keranjang kuning sekarang!".strip()

    return plan


def generate_video_plan(
    product: dict[str, Any],
    image_files: list[str],
    style: str = "santai",
    duration: int = 24,
    client: anthropic.Anthropic | None = None,
) -> dict[str, Any]:
    if client is None:
        client = anthropic.Anthropic(
            api_key=config.get_anthropic_api_key(),
            base_url=config.get_anthropic_base_url(),
        )

    system_prompt = _get_system_prompt()

    product_facts = {
        "product_id": product.get("id"),
        "name": product.get("name"),
        "price": product.get("price"),
        "price_before": product.get("price_before"),
        "sold": product.get("sold"),
        "rating": product.get("rating"),
        "rating_count": product.get("rating_count"),
        "description": product.get("description"),
        "shop_name": product.get("shop_name"),
    }

    initial_prompt = (
        f"DATA PRODUK:\n{json.dumps(product_facts, ensure_ascii=False, indent=2)}\n\n"
        f"DAFTAR FOTO PRODUK TERSEDIA:\n{json.dumps(image_files)}\n\n"
        f"PARAMETER TARGET:\n"
        f"- Bahasa Voiceover: Wajib Bahasa Indonesia natural, mengalir, dan persuasif untuk TikTok affiliate\n"
        f"- Ending Video (Scene Terakhir): Wajib ajakan CTA 'klik keranjang kuning' (di voiceover, on_screen_text, dan cta)\n"
        f"- Gaya narasi: {style}\n"
        f"- Target total durasi: {duration} detik (3-7 scene, max 8 detik per scene)\n"
        f"- Rasio: 9:16 (vertikal)\n"
        f"- Konsep: 100% Faceless (default & mutlak, dilarang menampilkan wajah/orang jelas)\n"
        f"- Format flow_prompt: Objek JSON per scene untuk Google Flow/Veo\n\n"
        f"Hasilkan satu objek JSON VideoPlan lengkap sesuai instruksi sistem."
    )

    messages = [{"role": "user", "content": initial_prompt}]
    max_retries = 2
    last_errors: list[str] = []

    for attempt in range(max_retries + 1):
        try:
            resp = client.messages.create(
                model=config.CLAUDE_MODEL,
                system=system_prompt,
                messages=messages,
                max_tokens=2500,
            )
            resp_text = _extract_response_text(resp)
            raw_plan = _extract_json(resp_text)
            plan = _normalize_plan(raw_plan, default_duration=duration)

            # Ensure product_id matches
            if product.get("id") is not None:
                plan["product_id"] = product["id"]

            errors = schema.validate_plan(
                plan,
                available_images=image_files,
                target_duration=duration,
            )

            if not errors:
                return plan

            last_errors = errors
            logger.warning("Validasi plan gagal (percobaan %d): %s", attempt + 1, errors)

            # Add to conversation history for retry
            messages.append({"role": "assistant", "content": resp_text})
            retry_msg = (
                f"Output JSON kamu memiliki kesalahan validasi berikut:\n"
                + "\n".join(f"- {e}" for e in errors)
                + "\n\nPerbaiki kesalahan di atas dan balas HANYA dengan objek JSON yang valid dan lengkap."
            )
            messages.append({"role": "user", "content": retry_msg})

        except Exception as e:
            last_errors = [f"Error saat memproses model: {e}"]
            logger.warning("Error percobaan %d: %s", attempt + 1, e)

    raise GenerationError(f"Gagal setelah {max_retries} retry. Kesalahan validasi terakhir: {last_errors}")


def generate_for_product(
    product_id: int,
    style: str = "santai",
    duration: int = 24,
    db_path: Path | str | None = None,
    client: anthropic.Anthropic | None = None,
) -> int:
    prod = services.get_product(product_id, db_path=db_path)
    if not prod:
        raise ValidationError(f"Produk #{product_id} tidak ditemukan.")

    available_images = [Path(img["local_path"]).name for img in prod.get("images", []) if img.get("local_path")]

    plan = generate_video_plan(
        product=prod,
        image_files=available_images,
        style=style,
        duration=duration,
        client=client,
    )

    now = services._now_iso()
    with db_session(db_path) as conn:
        # Calculate next version
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 as next_ver FROM video_prompts WHERE product_id = ?",
            (product_id,),
        ).fetchone()
        next_version = int(row["next_ver"])

        conn.execute(
            """
            INSERT INTO video_prompts (
                product_id, version, style, duration, model, plan_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                product_id,
                next_version,
                style,
                duration,
                config.CLAUDE_MODEL,
                json.dumps(plan, ensure_ascii=False),
                now,
            ),
        )

        # Update product status to 'prompted' if current status is 'new'
        if prod.get("status") == "new":
            conn.execute("UPDATE products SET status = 'prompted' WHERE id = ?", (product_id,))

        return next_version
