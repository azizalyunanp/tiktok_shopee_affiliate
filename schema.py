from __future__ import annotations

import re
from typing import Any

BANNED_PHRASES: list[str] = [
    # Testimoni palsu / pengalaman fiktif
    "sudah kupakai",
    "sudah aku pakai",
    "aku coba sendiri",
    "pengalaman pribadiku",
    "aku coba",
    # Klaim medis / kesehatan berlebihan (overclaim)
    "dapat menyembuhkan",
    "bisa menyembuhkan",
    "pasti menyembuhkan",
    "terbukti menyembuhkan",
    "menyembuhkan penyakit",
    "mengobati penyakit",
    "pasti sembuh",
    "dijamin sembuh",
    "obat mujarab",
    # Klaim kecantikan / hasil instan berlebihan
    "dapat mencerahkan",
    "bisa mencerahkan",
    "pasti mencerahkan",
    "memutihkan instan",
    "langsung putih",
    "cepat putih",
    "putih permanen",
    "langsung glowing",
    "pasti glowing",
    # Klaim bombastis / garansi mutlak
    "dijamin 100%",
    "100% ampuh",
    "pasti manjur",
    "paling bagus se-indonesia",
    "paling bagus seindonesia",
    "nomor 1 di dunia",
    "tanpa efek samping",
]

FACELESS_BANNED_TERMS: list[str] = [
    "face",
    "faces",
    "portrait of person",
    "smiling woman",
    "smiling man",
    "looking at camera",
    "eye contact",
    "close up of face",
]


def _word_count(text: str) -> int:
    return len(text.strip().split())


def validate_plan(
    plan: dict[str, Any],
    available_images: list[str],
    target_duration: int = 24,
) -> list[str]:
    errors: list[str] = []

    if not isinstance(plan, dict):
        return ["Payload video plan harus berupa objek dictionary JSON."]

    has_vo = plan.get("has_voiceover")
    if has_vo is None:
        has_vo = bool(plan.get("voiceover_full"))

    required_keys = [
        "product_id",
        "video_title",
        "aspect_ratio",
        "total_duration_sec",
        "hook",
        "scenes",
        "caption",
        "hashtags",
        "cta",
        "disclosure",
        "claims_used",
    ]
    if has_vo:
        required_keys.append("voiceover_full")

    for key in required_keys:
        if key not in plan:
            errors.append(f"Kunci wajib '{key}' tidak ditemukan.")

    if errors:
        return errors

    if has_vo and not plan.get("voiceover_full"):
        errors.append("voiceover_full tidak boleh kosong saat mode voiceover aktif.")

    # aspect ratio
    if plan.get("aspect_ratio") != "9:16":
        errors.append(f"aspect_ratio harus '9:16', didapat: '{plan.get('aspect_ratio')}'.")

    # hook
    hook = str(plan.get("hook", ""))
    if _word_count(hook) > 12:
        errors.append(f"hook maksimal 12 kata, didapat {_word_count(hook)} kata: '{hook}'.")

    # disclosure
    disclosure = plan.get("disclosure")
    if not isinstance(disclosure, dict) or not disclosure.get("ai_generated") or not disclosure.get("affiliate"):
        errors.append("disclosure harus memuat ai_generated=True dan affiliate=True.")

    # scenes
    scenes = plan.get("scenes")
    min_scenes = 2 if target_duration <= 12 else 3
    if not isinstance(scenes, list) or len(scenes) < min_scenes or len(scenes) > 7:
        errors.append(f"scenes harus berupa list dengan {min_scenes} sampai 7 scene. Ditemukan: {len(scenes) if isinstance(scenes, list) else 0}.")
        return errors

    total_duration = plan.get("total_duration_sec")
    if not isinstance(total_duration, int):
        errors.append("total_duration_sec harus berupa bilangan bulat.")
        total_duration = 0

    if abs(total_duration - target_duration) > 3:
        errors.append(
            f"total_duration_sec ({total_duration}s) menyimpang lebih dari 3 detik dari target durasi ({target_duration}s)."
        )

    sum_scenes_duration = 0
    all_voiceovers: list[str] = [str(plan.get("voiceover_full") or "")]

    # Scene pertama wajib product_photo jika ada foto tersedia
    first_scene = scenes[0]
    if available_images and isinstance(first_scene, dict) and first_scene.get("visual_type") != "product_photo":
        errors.append("Scene pertama wajib visual_type='product_photo' agar memakai foto produk asli sebagai sumber.")

    for idx, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            errors.append(f"Scene #{idx} harus berupa dictionary.")
            continue

        scene_no = scene.get("scene_no")
        if scene_no != idx:
            errors.append(f"Nomor scene tidak berurutan: scene #{idx} memiliki scene_no={scene_no}.")

        dur = scene.get("duration_sec")
        if not isinstance(dur, int) or dur < 1 or dur > 8:
            errors.append(f"Durasi scene #{idx} ({dur}) tidak valid. Tiap scene Veo harus 1 sampai 8 detik.")
        else:
            sum_scenes_duration += dur

        vis_type = scene.get("visual_type")
        if vis_type not in ("product_photo", "ai_clip"):
            errors.append(f"visual_type scene #{idx} tidak valid: '{vis_type}'. Harus 'product_photo' atau 'ai_clip'.")

        ref_img = scene.get("reference_image")
        if vis_type == "product_photo":
            if not available_images:
                # Jika produk sama sekali belum punya foto di database, perbolehkan null atau fallback ke ai_clip
                pass
            elif not ref_img or ref_img not in available_images:
                errors.append(
                    f"Scene #{idx} (product_photo) membutuhkan reference_image yang tersedia di {available_images}. Diberikan: '{ref_img}'."
                )

        ost = str(scene.get("on_screen_text", ""))
        if _word_count(ost) > 8:
            errors.append(f"on_screen_text scene #{idx} maksimal 8 kata, didapat {_word_count(ost)} kata.")

        flow_raw = scene.get("flow_prompt")
        if not flow_raw:
            errors.append(f"flow_prompt scene #{idx} tidak boleh kosong.")
        elif isinstance(flow_raw, dict):
            if has_vo and not flow_raw.get("voiceover"):
                errors.append(f"flow_prompt scene #{idx} wajib memuat voiceover Bahasa Indonesia.")
            if not flow_raw.get("on_screen_text"):
                errors.append(f"flow_prompt scene #{idx} wajib memuat on_screen_text Bahasa Indonesia.")

            text_to_check = " ".join(
                str(v)
                for k, v in flow_raw.items()
                if k not in ("negative_prompt", "faceless", "concept", "voiceover")
            ).lower()
            text_to_check = re.sub(r"\bno\s+(?:human\s+)?faces?\b", "", text_to_check)
            for term in FACELESS_BANNED_TERMS:
                if re.search(r"\b" + re.escape(term) + r"\b", text_to_check):
                    errors.append(
                        f"flow_prompt scene #{idx} melanggar aturan faceless (ditemukan '{term}'). Dilarang menampilkan wajah/orang jelas."
                    )
                    break
        else:
            text_to_check = str(flow_raw).lower()
            text_to_check = re.sub(r"\bno\s+(?:human\s+)?faces?\b", "", text_to_check)
            for term in FACELESS_BANNED_TERMS:
                if re.search(r"\b" + re.escape(term) + r"\b", text_to_check):
                    errors.append(
                        f"flow_prompt scene #{idx} melanggar aturan faceless (ditemukan '{term}'). Dilarang menampilkan wajah/orang jelas."
                    )
                    break

        vo = str(scene.get("voiceover") or "")
        all_voiceovers.append(vo)

    if sum_scenes_duration != total_duration:
        errors.append(
            f"Jumlah durasi scene ({sum_scenes_duration}s) tidak sama dengan total_duration_sec ({total_duration}s)."
        )

    valid_stages = ("hook", "masalah", "solusi", "cta")
    present_stages: list[str] = []
    for idx, sc in enumerate(scenes, start=1):
        if isinstance(sc, dict) and sc.get("story_stage") is not None:
            st = str(sc.get("story_stage")).strip().lower()
            if st not in valid_stages:
                errors.append(f"story_stage scene #{idx} tidak valid: '{st}'. Harus salah satu dari hook/masalah/solusi/cta.")
            else:
                present_stages.append(st)
    if present_stages and len(scenes) >= 4:
        missing = [s for s in valid_stages if s not in present_stages]
        if missing:
            errors.append(f"Alur cerita belum lengkap (kurang tahap: {', '.join(missing)}). Wajib ada hook -> masalah -> solusi -> cta.")
        elif [valid_stages.index(s) for s in present_stages] != sorted(valid_stages.index(s) for s in present_stages):
            errors.append("Urutan story_stage tidak sesuai alur wajib: hook -> masalah -> solusi -> cta.")

    # Check claims used vs voiceover numbers
    combined_text = " ".join(all_voiceovers)
    has_numbers = bool(re.search(r"\d+", combined_text))
    claims_used = plan.get("claims_used", [])

    if has_numbers and (not isinstance(claims_used, list) or len(claims_used) == 0):
        errors.append("claims_used tidak boleh kosong jika voiceover memuat angka/fakta kuantitatif.")

    valid_sources = {"sold", "rating", "price", "description"}
    if isinstance(claims_used, list):
        for c in claims_used:
            if not isinstance(c, dict) or not c.get("claim") or c.get("source_field") not in valid_sources:
                errors.append(f"Elemen claims_used tidak valid: {c}. source_field harus salah satu dari {valid_sources}.")

    # Check banned deceptive phrases
    text_to_check = (
        combined_text
        + " "
        + str(plan.get("caption_hook", ""))
        + " "
        + str(plan.get("caption", ""))
        + " "
        + str(plan.get("cta", ""))
    ).lower()
    for phrase in BANNED_PHRASES:
        if phrase in text_to_check:
            errors.append(f"Ditemukan kata/klaim terlarang pada voiceover/caption: '{phrase}'.")

    return errors
