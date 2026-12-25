from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
import subprocess
from types import SimpleNamespace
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


class _AgyMessagesNamespace:
    """Adapter sinkron yang memanggil `agy -p` dengan antarmuka mirip `client.messages.create`."""

    def __init__(
        self,
        agy_bin: str = "agy",
        model: str = "",
        effort: str = "",
        default_timeout: float = 120.0,
    ) -> None:
        self.agy_bin = agy_bin
        self.model = model
        self.effort = effort
        self.default_timeout = default_timeout

    def create(
        self,
        *,
        model: str = "",
        max_tokens: int = 1024,
        messages: list[dict[str, Any]],
        system: str | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> SimpleNamespace:
        parts: list[str] = []
        if system:
            parts.append(f"[SYSTEM INSTRUCTIONS]\n{system.strip()}")

        for msg in messages:
            role = str(msg.get("role") or "user").upper()
            content = msg.get("content")
            if isinstance(content, str):
                parts.append(f"[{role}]\n{content}")
            elif isinstance(content, list):
                text_chunks = [
                    str(item.get("text", ""))
                    for item in content
                    if isinstance(item, dict) and item.get("type") == "text" and item.get("text")
                ]
                if text_chunks:
                    parts.append(f"[{role}]\n" + "\n".join(text_chunks))

        full_prompt = "\n\n".join(parts).strip()
        cmd = [
            self.agy_bin,
            "-p",
            full_prompt,
            "--output-format",
            "text",
            "--mode",
            "auto",
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
        ]
        chosen_model = self.model.strip()
        if chosen_model:
            cmd.extend(["--model", chosen_model])
        chosen_effort = self.effort.strip()
        if chosen_effort:
            cmd.extend(["--effort", chosen_effort])

        effective_timeout = float(timeout if timeout is not None else self.default_timeout)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                check=False,
            )
        except FileNotFoundError as e:
            raise GenerationError(
                f"Binary '{self.agy_bin}' tidak ditemukan. Pastikan Antigravity CLI (`agy`) sudah terpasang."
            ) from e
        except subprocess.TimeoutExpired as e:
            raise GenerationError(
                f"Antigravity CLI (`agy`) timeout setelah {effective_timeout:.0f} detik."
            ) from e

        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or "").strip()
            low = err_msg.lower()
            if "sign in" in low or "login" in low or "unauthorized" in low:
                raise GenerationError(
                    "Akun Antigravity (`agy`) belum login atau sesi habis. Jalankan `agy login` di terminal."
                )
            raise GenerationError(f"Antigravity CLI (`agy`) gagal (exit {proc.returncode}): {err_msg[:300]}")

        out_text = (proc.stdout or "").strip()
        return SimpleNamespace(content=[SimpleNamespace(text=out_text)])


class _AgyMessagesClient:
    def __init__(
        self,
        agy_bin: str = "agy",
        model: str = "",
        effort: str = "",
        default_timeout: float = 120.0,
    ) -> None:
        self.messages = _AgyMessagesNamespace(
            agy_bin=agy_bin,
            model=model,
            effort=effort,
            default_timeout=default_timeout,
        )


def _get_llm_client(
    client: Any = None,
    *,
    max_retries: int = 1,
    timeout: float = 90.0,
) -> Any:
    if client is not None:
        return client
    if config.get_llm_provider() == "agy":
        return _AgyMessagesClient(
            agy_bin=config.get_agy_bin(),
            model=config.get_agy_model(),
            effort=config.get_agy_effort(),
            default_timeout=max(timeout, 120.0),
        )
    return anthropic.Anthropic(
        api_key=config.get_anthropic_api_key(),
        base_url=config.get_anthropic_base_url(),
        max_retries=max_retries,
        timeout=timeout,
    )


def analyze_product_images(
    image_paths: list[str | Path],
    client: anthropic.Anthropic | None = None,
    max_images: int = 3,
) -> str:
    """Analisis foto fisik produk dengan Vision untuk menghasilkan deskripsi visual presisi."""
    use_agy = client is None and config.get_llm_provider() == "agy"
    client = _get_llm_client(client, max_retries=1, timeout=90.0)

    content: list[dict[str, Any]] = []
    loaded_count = 0

    for p in image_paths[:max_images]:
        path_obj = Path(p)
        if not path_obj.exists() or path_obj.stat().st_size == 0:
            continue
        try:
            if use_agy:
                content.append({"type": "text", "text": f"Image filename: {path_obj.name} (local path: {path_obj})"})
            else:
                b64_data = base64.b64encode(path_obj.read_bytes()).decode("utf-8")
                ext = path_obj.suffix.lower()
                media_type = "image/png" if ext == ".png" else "image/webp" if ext == ".webp" else "image/jpeg"
                content.append({"type": "text", "text": f"Image filename: {path_obj.name}"})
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
            "Ignore any external promotional banners, store watermarks, or floating marketing badges. "
            "Extract in 4 concise, factual sentences: "
            "1) Exact product type and physical components (e.g. for apparel: polo shirt with zipper, collar, short sleeves, cargo shorts; for bottles: rectangular glass bottle with cylindrical cap). "
            "2) EXACT colors and finish of EVERY part (e.g. crisp white shirt body, white collar, slate-blue chest stripe, black cargo shorts — specify exact shades, never generalize). "
            "3) EXACT pattern scale/density and EXACT printed text/logo wording, size, color, and placement (e.g. subtle spaced small monogram across shirt, small white 'LITTLE BOSS' text on the right side of the chest band; or label placement on bottle). "
            "4) If any photo shows the product without a human face (flat-lay/close-up), note it. "
            "5) End with 'BEST_HERO_IMAGE: <filename>' naming the single cleanest product photo (avoiding size charts, promo text tables, or collage banners). Be strictly factual, no marketing fluff."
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

            stage = str(sc.get("story_stage") or "").strip().lower()
            if stage not in ("hook", "masalah", "solusi", "cta"):
                total_sc = len(scenes)
                if idx == 1:
                    sc["story_stage"] = "hook"
                elif idx == total_sc:
                    sc["story_stage"] = "cta"
                elif idx == 2 and total_sc >= 4:
                    sc["story_stage"] = "masalah"
                else:
                    sc["story_stage"] = "solusi"
            else:
                sc["story_stage"] = stage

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
    client = _get_llm_client(client, max_retries=1, timeout=90.0)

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
        f"Setiap variasi harus natural, tanpa overclaim, tanpa klaim medis/instan, DILARANG menyebut nominal angka Rupiah/harga pasti agar aman jika harga toko berubah, wajib mencantumkan CTA keranjang kuning dan hashtag relevan.\n\n"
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
    style: str = "storytelling",
    duration: int = 24,
    client: anthropic.Anthropic | None = None,
    visual_context: str | None = None,
    has_voiceover: bool = False,
) -> dict[str, Any]:
    client = _get_llm_client(client, max_retries=1, timeout=90.0)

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
            f"{visual_context}\n"
            "(Jika terdapat BEST_HERO_IMAGE, WAJIB gunakan nama file tersebut sebagai reference_image di Scene 1 agar tidak memakai foto tabel ukuran/banner promo.)\n\n"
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

    hard_selling_instruction = ""
    if style == "hard_selling":
        has_discount = (
            product.get("price") is not None
            and product.get("price_before") is not None
            and int(product["price_before"]) > int(product["price"])
        )
        price_rule = (
            "Produk ini sedang promo: tonjolkan kata kunci 'lagi promo' atau 'diskon terbatas' di Scene 1 & on_screen_text. DILARANG memakai istilah 'harga coret' dan DILARANG menyebut nominal angka Rupiah pasti di voiceover/on_screen_text agar aman bila harga toko berubah."
            if has_discount
            else "Fokus pada nilai, keunggulan nyata, dan stok terbatas (DILARANG memakai istilah 'harga coret' atau menyebut nominal angka Rupiah pasti di voiceover/on_screen_text)."
        )
        hard_selling_instruction = (
            "- KHUSUS GAYA HARD SELLING (JURUS EMAK-EMAK / DIRECT RESPONSE):\n"
            "  * Detik pertama (Scene 1 'hook') WAJIB langsung sebut ini barang apa, alasan kenapa harus beli sekarang, dan daya tarik promo/kegunaannya (jangan muter-muter/drama), TANPA ajakan CTA 'klik keranjang kuning' di Scene 1.\n"
            f"  * {price_rule}\n"
            "  * Scene 2-3 ('masalah' & 'solusi') langsung tunjukkan fungsi nyata/kebutuhan harian to the point.\n"
            "  * CTA 'klik keranjang kuning' HANYA ditaruh di Scene terakhir ('cta') bersama ajakan cek harga promo di keranjang kuning.\n"
        )

    initial_prompt = (
        f"DATA PRODUK:\n{json.dumps(product_facts, ensure_ascii=False, indent=2)}\n\n"
        f"DAFTAR FOTO PRODUK TERSEDIA:\n{json.dumps(image_files)}\n\n"
        f"{vision_section}"
        f"PARAMETER TARGET:\n"
        f"{audio_target}"
        f"{hard_selling_instruction}"
        f"- Ending Video (Scene Terakhir): Wajib ajakan CTA 'klik keranjang kuning' (di on_screen_text dan cta)\n"
        f"- Struktur Alur Cerita (WAJIB berurutan): Hook Storytelling -> Masalah -> Solusi -> CTA (Scene 1 wajib dibuka dengan Hook Storytelling yang memancing rasa penasaran/situasi relatable tanpa testimoni pribadi palsu; setiap scene wajib menyertakan 'story_stage': 'hook' | 'masalah' | 'solusi' | 'cta' secara berurutan; gunakan minimal 4 scene)\n"
        f"- Caption & Copywriting: Wajib sertakan 'caption_hook' (kalimat pembuka caption yang menarik), 'caption' persuasif, 'hashtags', dan 'cta' klik keranjang kuning\n"
        f"- Gaya narasi: {style}\n"
        f"- Aturan Harga (Semua Gaya): DILARANG menyebut nominal angka Rupiah/harga pasti (misal 'Rp ...', '... ribu', '... rb') di voiceover, on_screen_text, maupun caption agar aman bila harga toko berubah; cukup arahkan cek harga atau promo di keranjang kuning.\n"
        f"- Target total durasi: {duration} detik (durasi per scene max 8 detik, sesuaikan jumlah scene antara 2-7 scene agar pas dengan target {duration}s)\n"
        f"- Rasio: 9:16 (vertikal)\n"
        f"- Konsep: 100% Faceless (default & mutlak, dilarang menampilkan wajah/orang jelas)\n"
        f"- Format flow_prompt: Objek JSON per scene untuk Google Flow/Veo\n"
        f"- ATURAN VISUAL ANCHOR & SETTING:\n"
        f"  1. Scene 1 WAJIB 'Pure Product Hero Shot' (tanpa tangan, foto asli sebagai sumber, teks merek dan logo terbaca tajam).\n"
        f"  2. Setting: Hindari interior mobil. Gunakan latar aesthetic minimalis sesuai kategori produk (meja rias kayu/marmer untuk botol/skincare; untuk pakaian: jika foto referensi berupa flat-lay/gantungan gunakan flat-lay rapi atau hanger kayu — dilarang baju berdiri/melayang melawan gravitasi; jika foto referensi memakai model berwajah, gunakan framing leher-ke-bawah / torso-ke-lutut atau close-up detail kain agar warna, kerah, motif, dan tulisan produk tidak berubah oleh AI).\n"
        f"  3. Scene UGC / Tangan: Untuk botol, pegang HANYA di bagian alas bawah (bottom-base grip). Untuk pakaian, tangan hanya merapikan/menunjukkan tekstur kain.\n"
        f"  4. Konsistensi Warna & Detail: flow_prompt.subject WAJIB menyebut secara presisi warna dasar, warna kerah/list, skala motif, serta ukuran & posisi tulisan/logo sesuai foto referensi/Vision agar tidak berubah warna atau terdistorsi.\n"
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
    style: str = "storytelling",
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


def _parse_dt_flexible(val: str) -> datetime | None:
    from datetime import datetime

    s = (val or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(s[:16], fmt)
        except ValueError:
            continue
    return None


def _resolve_slot_collision(
    candidate_dt: Any,
    occupied: list[Any],
    min_gap_minutes: int,
    floor_dt: Any,
    same_product_occupied: list[Any] | None = None,
    same_product_gap_minutes: int = 240,
) -> Any:
    from datetime import timedelta

    dt = candidate_dt if candidate_dt >= floor_dt else floor_dt
    gap = timedelta(minutes=max(15, min_gap_minutes))
    same_gap = timedelta(minutes=max(min_gap_minutes, same_product_gap_minutes))
    same_occ = same_product_occupied or []
    while any(abs(dt - occ) < gap for occ in occupied) or any(abs(dt - s_occ) < same_gap for s_occ in same_occ):
        dt += timedelta(minutes=30)
    # Bulatkan ke kelipatan 5 menit agar rapi
    if dt.minute % 5 != 0:
        dt += timedelta(minutes=5 - (dt.minute % 5))
    return dt


def _fallback_schedule_slots(
    products: list[dict[str, Any]],
    start_date: str,
    slots_per_product: int,
    min_gap_minutes: int,
    occupied: list[Any],
    floor_dt: Any,
) -> dict[str, Any]:
    from datetime import datetime, timedelta

    try:
        base_day = datetime.strptime(start_date[:10], "%Y-%m-%d")
    except ValueError:
        base_day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    prime_hours = [(7, 30), (11, 30), (16, 30), (19, 30), (21, 0), (13, 0)]
    recs: list[dict[str, Any]] = []
    occ = list(occupied)

    for p_idx, prod in enumerate(products):
        slots: list[str] = []
        same_occ: list[Any] = []
        for s_idx in range(slots_per_product):
            hour, minute = prime_hours[(p_idx + s_idx) % len(prime_hours)]
            day_offset = (p_idx * slots_per_product + s_idx) // len(prime_hours)
            cand = base_day.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=day_offset)
            resolved = _resolve_slot_collision(cand, occ, min_gap_minutes, floor_dt, same_product_occupied=same_occ)
            occ.append(resolved)
            same_occ.append(resolved)
            slots.append(resolved.strftime("%Y-%m-%d %H:%M"))

        recs.append({
            "product_id": prod["id"],
            "slots": slots,
            "reason": "Jam prime trafik audiens Indonesia (pagi/siang/malam WIB) tanpa bentrok.",
        })

    return {
        "summary": "Rekomendasi jam tayang prime WIB (pagi, istirahat siang, sore, & malam) dengan jeda aman antar-post.",
        "recommendations": recs,
        "source": "fallback",
    }


def recommend_schedule_slots(
    products: list[dict[str, Any]],
    start_date: str,
    slots_per_product: int = 2,
    min_gap_minutes: int = 60,
    existing_times: list[str] | None = None,
    client: anthropic.Anthropic | None = None,
) -> dict[str, Any]:
    """Minta AI merekomendasikan jam tayang TikTok terbaik (WIB) per produk tanpa bentrok."""
    from datetime import datetime, timedelta

    now = datetime.now()
    floor_dt = (now + timedelta(minutes=25)).replace(second=0, microsecond=0)
    occupied = [dt for t in (existing_times or []) if (dt := _parse_dt_flexible(t)) is not None]

    if not products:
        return {"summary": "Tidak ada produk yang dipilih.", "recommendations": [], "source": "empty"}

    product_briefs = [
        {
            "product_id": p["id"],
            "name": p.get("name", ""),
            "price": p.get("price"),
            "sold": p.get("sold"),
            "description": str(p.get("description") or "")[:240],
        }
        for p in products
    ]

    prompt = (
        "Kamu adalah ahli strategi TikTok Shop Affiliate Indonesia (zona waktu WIB).\n"
        f"Tanggal mulai jadwal: {start_date}. Waktu saat ini: {now.strftime('%Y-%m-%d %H:%M')}.\n"
        f"Jumlah slot per produk: {slots_per_product}.\n"
        f"Jeda minimal antar-post (lintas semua produk): {min_gap_minutes} menit. Jeda minimal antar-slot untuk PRODUK YANG SAMA: 240 menit (4 jam) agar tidak dianggap spam/duplikat.\n"
        f"Slot yang sudah terpakai (JANGAN dipakai lagi): {json.dumps(existing_times or [])}\n\n"
        f"DAFTAR PRODUK:\n{json.dumps(product_briefs, ensure_ascii=False)}\n\n"
        "Tugas: Tentukan jam tayang paling potensial untuk setiap produk berdasarkan target pembelinya "
        "(mis. produk ibu/anak kuat pagi 07:00-09:00 & malam 19:00-21:30; fashion/kecantikan kuat siang 11:30-13:30 & malam 19:30-22:00; elektronik/hobi kuat sore 16:30-18:00 & malam).\n"
        "Semua jam wajib >= waktu saat ini + 25 menit, menit kelipatan 5 (00/05/10/.../55), format 'YYYY-MM-DD HH:MM', dan antar slot berjarak minimal sesuai jeda.\n"
        "Balas HANYA JSON valid tanpa markdown fence:\n"
        "{\n"
        '  "summary": "Ringkasan strategi jadwal 1-2 kalimat",\n'
        '  "recommendations": [\n'
        '    {"product_id": 1, "slots": ["2026-12-01 07:30", "2026-12-01 19:45"], "reason": "Alasan singkat maks 12 kata"}\n'
        "  ]\n"
        "}"
    )

    try:
        client = _get_llm_client(client, max_retries=1, timeout=45.0)
        msg = client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=1500,
            messages=[{"role": "user", "content": prompt}],
        )
        data = _extract_json(_extract_response_text(msg))
        raw_recs = data.get("recommendations", []) if isinstance(data, dict) else []
        by_pid = {int(r["product_id"]): r for r in raw_recs if isinstance(r, dict) and r.get("product_id") is not None}

        occ = list(occupied)
        final_recs: list[dict[str, Any]] = []
        for p in products:
            pid = int(p["id"])
            rec = by_pid.get(pid, {})
            raw_slots = rec.get("slots") if isinstance(rec.get("slots"), list) else []
            resolved_slots: list[str] = []
            same_occ: list[Any] = []
            for s_idx in range(slots_per_product):
                cand = _parse_dt_flexible(str(raw_slots[s_idx])) if s_idx < len(raw_slots) else None
                if cand is None:
                    cand = floor_dt + timedelta(hours=(len(occ) + 1))
                res_dt = _resolve_slot_collision(cand, occ, min_gap_minutes, floor_dt, same_product_occupied=same_occ)
                occ.append(res_dt)
                same_occ.append(res_dt)
                resolved_slots.append(res_dt.strftime("%Y-%m-%d %H:%M"))

            final_recs.append({
                "product_id": pid,
                "slots": resolved_slots,
                "reason": str(rec.get("reason") or "Jam optimal berdasarkan karakter produk & audiens WIB."),
            })

        return {
            "summary": str(data.get("summary") or "Rekomendasi jam tayang AI (WIB) siap digunakan."),
            "recommendations": final_recs,
            "source": "ai",
        }
    except Exception as e:
        logger.warning("Gagal rekomendasi jadwal via AI, pakai fallback prime WIB: %s", e)
        return _fallback_schedule_slots(
            products=products,
            start_date=start_date,
            slots_per_product=slots_per_product,
            min_gap_minutes=min_gap_minutes,
            occupied=occupied,
            floor_dt=floor_dt,
        )


def check_ai_model_health(
    timeout_seconds: float = 12.0,
    client: anthropic.Anthropic | None = None,
) -> dict[str, Any]:
    """Cek cepat koneksi & respons model AI (tanpa retry panjang agar cepat tahu jika timeout/error)."""
    import time

    t0 = time.monotonic()
    is_agy = client is None and config.get_llm_provider() == "agy"
    model_name = (config.get_agy_model() or "agy-default") if is_agy else config.CLAUDE_MODEL
    try:
        client = _get_llm_client(client, max_retries=0, timeout=timeout_seconds)
        resp = client.messages.create(
            model=model_name,
            max_tokens=16,
            messages=[{"role": "user", "content": "Balas: OK"}],
            timeout=timeout_seconds,
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        text = _extract_response_text(resp).strip()
        if not text:
            return {
                "ok": False,
                "model": model_name,
                "latency_ms": latency_ms,
                "error": "Model merespons kosong (content=None).",
            }
        return {
            "ok": True,
            "model": model_name,
            "latency_ms": latency_ms,
            "reply": text[:40],
        }
    except Exception as e:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": False,
            "model": model_name,
            "latency_ms": latency_ms,
            "error": str(e)[:220],
        }
