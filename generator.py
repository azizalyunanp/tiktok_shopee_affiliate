from __future__ import annotations

import base64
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


def analyze_product_images(
    image_paths: list[str | Path],
    client: anthropic.Anthropic | None = None,
    max_images: int = 3,
) -> str:
    """Analisis foto fisik produk dengan Vision untuk menghasilkan deskripsi visual presisi."""
    if client is None:
        client = anthropic.Anthropic(
            api_key=config.get_anthropic_api_key(),
            base_url=config.get_anthropic_base_url(),
        )

    content: list[dict[str, Any]] = []
    loaded_count = 0

    for p in image_paths[:max_images]:
        path_obj = Path(p)
        if not path_obj.exists() or path_obj.stat().st_size == 0:
            continue
        try:
            b64_data = base64.b64encode(path_obj.read_bytes()).decode("utf-8")
            ext = path_obj.suffix.lower()
            media_type = "image/png" if ext == ".png" else "image/webp" if ext == ".webp" else "image/jpeg"
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type,
                    "data": b64_data,
                },
            })
            loaded_count += 1
        except Exception as e:
            logger.warning("Gagal memuat gambar %s untuk vision: %s", path_obj, e)

    if not loaded_count:
        return ""

    content.append({
        "type": "text",
        "text": (
            "Analyze these real product photos strictly for video generation visual consistency. "
            "Ignore any external promotional banners, marketing badges, or floating shop text outside the bottle. "
            "Extract in 2-3 concise sentences: "
            "1) Exact packaging form and cap type (e.g. rectangular thick-glass bottle with cylindrical cap), "
            "2) Primary body color, gradient and finish (e.g. glossy cobalt-blue to black gradient), "
            "3) EXACT label text and GEOMETRY/PLACEMENT on the bottle surface: explicitly identify which text is at the TOP (e.g. 'EXTRAIT DE PARFUM SANTAL + NOIR' with exact symbols like '+'), which text is at the BOTTOM (e.g. bold brand 'FYNE'), and which area is clear glass. "
            "4) Physical proportions. Be strictly factual, no marketing fluff."
        ),
    })

    try:
        resp = client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=400,
            messages=[{"role": "user", "content": content}],
        )
        return _extract_response_text(resp).strip()
    except Exception as e:
        logger.warning("Gagal menganalisis gambar dengan Vision: %s", e)
        return ""


def _normalize_plan(
    plan: dict[str, Any],
    default_duration: int = 24,
    available_images: list[str] | None = None,
    has_voiceover: bool = False,
) -> dict[str, Any]:
    """Normalisasi alias kunci jika model menghasilkan variasi penamaan field."""
    if not isinstance(plan, dict):
        return plan
    plan["has_voiceover"] = has_voiceover
    if has_voiceover:
        plan["audio_type"] = "voiceover"
        plan.setdefault("music_style", "Upbeat subtle background acoustic beat")
    else:
        plan["audio_type"] = "commercial_music"
        plan.setdefault(
            "music_style",
            "Upbeat modern commercial pop-house, luxury chill beats, 115 BPM, corporate clean aesthetic background music",
        )
        plan["voiceover_full"] = None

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
        if scenes and available_images and isinstance(scenes[0], dict):
            # Scene one uses uploaded photo directly; no AI package recreation.
            scenes[0]["visual_type"] = "product_photo"
            scenes[0]["reference_image"] = available_images[0]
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

            if not has_voiceover:
                sc["voiceover"] = None
                if not sc.get("sound_effects"):
                    sc["sound_effects"] = "Smooth commercial audio sweep with subtle punchy beat"

            # Keep delivery copy self-contained: Flow JSON also carries audio cues and overlay.
            flow_prompt = sc.get("flow_prompt")
            if isinstance(flow_prompt, dict):
                flow_prompt.setdefault("on_screen_text", sc.get("on_screen_text", ""))
                if has_voiceover:
                    flow_prompt.setdefault("voiceover", sc.get("voiceover", ""))
                else:
                    flow_prompt["voiceover"] = None
                    flow_prompt.setdefault(
                        "sound_effects",
                        sc.get("sound_effects", "Commercial marketing audio cue with crisp sound effect"),
                    )
                if sc.get("visual_type") == "product_photo" and sc.get("reference_image"):
                    flow_prompt["reference_image"] = sc["reference_image"]
                    flow_prompt["reference_image_instruction"] = (
                        "Use the uploaded reference image as the exact source frame. Preserve the original product, "
                        "packaging, brand, label, colors, proportions, printed text, and composition unchanged. "
                        "Do not replace, redesign, reinterpret, or generate a different package. Only apply subtle "
                        "camera movement and lighting; keep all label text legible and unchanged."
                    )
                elif sc.get("visual_type") == "ai_clip":
                    flow_prompt.setdefault(
                        "reference_image_instruction",
                        "Use uploaded product reference as exact identity guide. Keep product packaging, brand, label, "
                        "colors, proportions, and printed text unchanged; do not substitute another product.",
                    )

    claims = plan.get("claims_used")
    if isinstance(claims, list):
        valid_sources = {"description", "price", "sold", "rating"}
        for c in claims:
            if isinstance(c, dict) and c.get("source_field") not in valid_sources:
                c["source_field"] = "description"

    # Pastikan CTA, caption_hook, dan ending scene mengarah ke 'klik keranjang kuning'
    if not plan.get("caption_hook"):
        plan["caption_hook"] = str(plan.get("hook") or "").strip()
    if not plan.get("cta") or "keranjang kuning" not in str(plan.get("cta", "")).lower():
        plan["cta"] = "Klik keranjang kuning sekarang sebelum kehabisan!"

    if isinstance(scenes, list) and len(scenes) > 0:
        last_scene = scenes[-1]
        if isinstance(last_scene, dict):
            if has_voiceover:
                vo = str(last_scene.get("voiceover", ""))
                if "keranjang kuning" not in vo.lower():
                    last_scene["voiceover"] = f"{vo} Yuk klik keranjang kuning sekarang!".strip()
            ost = str(last_scene.get("on_screen_text", ""))
            if "keranjang" not in ost.lower() and len(ost.split()) <= 5:
                last_scene["on_screen_text"] = "Klik Keranjang Kuning"

    if has_voiceover:
        vo_full = str(plan.get("voiceover_full", ""))
        if "keranjang kuning" not in vo_full.lower():
            plan["voiceover_full"] = f"{vo_full} Yuk langsung klik keranjang kuning sekarang!".strip()

    return plan


def generate_caption_options(
    product: dict[str, Any],
    client: anthropic.Anthropic | None = None,
    count: int = 3,
) -> list[dict[str, Any]]:
    """Generate beberapa variasi caption TikTok untuk produk (cocok untuk upload massal)."""
    if client is None:
        client = anthropic.Anthropic(
            api_key=config.get_anthropic_api_key(),
            base_url=config.get_anthropic_base_url(),
        )

    product_facts = {
        "name": product.get("name"),
        "price": product.get("price"),
        "price_before": product.get("price_before"),
        "sold": product.get("sold"),
        "rating": product.get("rating"),
        "shop_name": product.get("shop_name"),
        "description": product.get("description", "")[:1000],
    }

    prompt = (
        f"DATA PRODUK:\n{json.dumps(product_facts, ensure_ascii=False, indent=2)}\n\n"
        f"TUGAS:\n"
        f"Buatlah {count} variasi caption & deskripsi TikTok affiliate yang berbeda sudut pandang (misal: hook penasaran, fokus solusi masalah, fokus promo/harga hemat). "
        f"Setiap variasi harus natural, tanpa overclaim, tanpa klaim medis/instan, wajib mencantumkan CTA keranjang kuning dan hashtag relevan.\n\n"
        f"FORMAT OUTPUT (HANYA JSON VALID):\n"
        f"[\n"
        f"  {{\n"
        f"    \"angle\": \"Fokus Masalah / Solusi\",\n"
        f"    \"caption_hook\": \"Kalimat pembuka caption (scroll-stopper) maks 12 kata\",\n"
        f"    \"caption\": \"Teks narasi deskripsi 2-3 kalimat\",\n"
        f"    \"hashtags\": [\"#racuntiktok\", \"#keranjangkuning\", \"#affiliate\"],\n"
        f"    \"cta\": \"Yuk langsung cek keranjang kuning sebelum kehabisan!\"\n"
        f"  }}\n"
        f"]"
    )

    try:
        resp = client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=800,
            messages=[{"role": "user", "content": prompt}],
        )
        text = _extract_response_text(resp)
        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end != -1 and end > start:
            items = json.loads(text[start : end + 1])
            if isinstance(items, list):
                return items
    except Exception as e:
        logger.warning("Gagal generate caption options: %s", e)

    # Fallback default jika model gagal
    name = product.get("name", "Produk Rekomendasi")
    return [
        {
            "angle": "Standar Affiliate",
            "caption_hook": f"Jangan skip kalau lagi cari {name}!",
            "caption": f"Rekomendasi terbaik buat kamu: {name}. Kualitas terjamin dan sudah banyak yang checkout!",
            "hashtags": ["#racuntiktok", "#keranjangkuning", "#affiliate"],
            "cta": "Klik keranjang kuning sekarang sebelum kehabisan promo!",
        }
    ]


def generate_video_plan(
    product: dict[str, Any],
    image_files: list[str],
    style: str = "santai",
    duration: int = 24,
    client: anthropic.Anthropic | None = None,
    visual_context: str | None = None,
    has_voiceover: bool = False,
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

    vision_section = ""
    if visual_context:
        vision_section = (
            f"DESKRIPSI VISUAL FISIK PRODUK (DARI ANALISIS FOTO ASLI - WAJIB KONSISTEN):\n"
            f"{visual_context}\n\n"
        )

    if has_voiceover:
        audio_target = (
            "- Mode Audio: VOICEOVER Bahasa Indonesia natural, mengalir, dan persuasif untuk TikTok affiliate.\n"
            "- 'voiceover_full' wajib memuat naskah narasi lengkap dari awal sampai akhir.\n"
            "- Setiap scene dan flow_prompt wajib memuat 'voiceover'.\n"
        )
    else:
        audio_target = (
            "- Mode Audio: TANPA VOICEOVER (Commercial Music & Sound Marketing Profesional).\n"
            "- Musik latar menggunakan gaya marketing profesional yang modern, upbeat, dan catchy (commercial affiliate track).\n"
            "- Level root plan: sertakan 'has_voiceover': false, 'audio_type': 'commercial_music', dan 'music_style': deskripsi gaya musik komersial profesional (misal: 'Upbeat modern commercial pop-house, luxury chill beats, 115 BPM, corporate clean aesthetic background music').\n"
            "- 'voiceover_full' diset null. Di setiap scene: 'voiceover' diset null.\n"
            "- Di setiap scene dan di dalam 'flow_prompt' setiap scene: sertakan field 'sound_effects' (deskripsi audio/SFX marketing profesional per scene, misal: 'Crisp perfume mist spray with punchy bass drop').\n"
            "- Karena TANPA voiceover, teks overlay 'on_screen_text' menjadi fokus utama pesan marketing bagi penonton (maks 8 kata per scene, padat, informatif, dan scene terakhir wajib ajakan ke keranjang kuning).\n"
        )

    initial_prompt = (
        f"DATA PRODUK:\n{json.dumps(product_facts, ensure_ascii=False, indent=2)}\n\n"
        f"DAFTAR FOTO PRODUK TERSEDIA:\n{json.dumps(image_files)}\n\n"
        f"{vision_section}"
        f"PARAMETER TARGET:\n"
        f"{audio_target}"
        f"- Ending Video (Scene Terakhir): Wajib ajakan CTA 'klik keranjang kuning' (di on_screen_text dan cta)\n"
        f"- Caption & Copywriting: Wajib sertakan 'caption_hook' (kalimat pembuka caption yang menarik), 'caption' persuasif, 'hashtags', dan 'cta' klik keranjang kuning\n"
        f"- Gaya narasi: {style}\n"
        f"- Target total durasi: {duration} detik (durasi per scene max 8 detik, sesuaikan jumlah scene antara 2-7 scene agar pas dengan target {duration}s)\n"
        f"- Rasio: 9:16 (vertikal)\n"
        f"- Konsep: 100% Faceless (default & mutlak, dilarang menampilkan wajah/orang jelas)\n"
        f"- Format flow_prompt: Objek JSON per scene untuk Google Flow/Veo\n"
        f"- ATURAN VISUAL ANCHOR & SETTING:\n"
        f"  1. Scene 1 WAJIB 'Pure Product Hero Shot' (tanpa tangan, foto asli sebagai sumber, teks merek dan logo terbaca tajam).\n"
        f"  2. Setting: Hindari interior mobil. Gunakan latar aesthetic minimalis seperti meja rias kayu/marmer (vanity dresser) dengan pencahayaan warm natural/golden hour.\n"
        f"  3. Scene UGC / Tangan: Tangan memegang botol HANYA di bagian alas bawah (bottom-base grip) agar bodi dan teks merek tidak tertutup jari sama sekali.\n"
        f"  4. GEOMETRI LABEL: Jaga posisi vertikal teks persis seperti foto asli (jika teks varian seperti 'SANTAL + NOIR' di atas dan brand seperti 'FYNE' di bawah, jangan dibalik). Pertahankan simbol persis seperti tanda plus '+'.\n\n"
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
            plan = _normalize_plan(
                raw_plan,
                default_duration=duration,
                available_images=image_files,
                has_voiceover=has_voiceover,
            )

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
    use_vision: bool = False,
    has_voiceover: bool = False,
    db_path: Path | str | None = None,
    client: anthropic.Anthropic | None = None,
) -> int:
    prod = services.get_product(product_id, db_path=db_path)
    if not prod:
        raise ValidationError(f"Produk #{product_id} tidak ditemukan.")

    available_images = [Path(img["local_path"]).name for img in prod.get("images", []) if img.get("local_path")]

    visual_context = None
    if use_vision:
        image_full_paths = [img["local_path"] for img in prod.get("images", []) if img.get("local_path")]
        if image_full_paths:
            logger.info("Menganalisis foto produk dengan Vision (maks 3 foto)...")
            visual_context = analyze_product_images(image_full_paths, client=client, max_images=3)
            if visual_context:
                logger.info("Visual context didapatkan: %s", visual_context[:100])

    plan = generate_video_plan(
        product=prod,
        image_files=available_images,
        style=style,
        duration=duration,
        client=client,
        visual_context=visual_context,
        has_voiceover=has_voiceover,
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
