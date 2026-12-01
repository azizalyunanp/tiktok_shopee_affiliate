from __future__ import annotations

import pytest
from schema import validate_plan, BANNED_PHRASES


@pytest.fixture
def valid_plan():
    return {
        "product_id": 1,
        "video_title": "Earphone Bluetooth Bass Mantap",
        "aspect_ratio": "9:16",
        "total_duration_sec": 24,
        "hook": "Masih pakai earphone kabel ribet begini?",
        "scenes": [
            {
                "scene_no": 1,
                "duration_sec": 6,
                "visual_type": "product_photo",
                "reference_image": "01.jpg",
                "flow_prompt": "Close-up cinematic shot of sleek black wireless earbuds on a matte surface with neon rim light, vertical 9:16",
                "camera_motion": "slow zoom in",
                "on_screen_text": "Earphone Bluetooth TWS",
                "voiceover": "Ini dia earphone bluetooth dengan bass mantap.",
            },
            {
                "scene_no": 2,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": "Overhead top-down desk view showing hands placing case next to laptop, soft atmospheric lighting, vertical 9:16",
                "camera_motion": "static shot",
                "on_screen_text": "Baterai 24 Jam",
                "voiceover": "Baterainya tahan sampai 24 jam pemakaian.",
            },
            {
                "scene_no": 3,
                "duration_sec": 6,
                "visual_type": "product_photo",
                "reference_image": "02.jpg",
                "flow_prompt": "Macro details of charging case LED indicator glowing blue, vertical 9:16",
                "camera_motion": "slow pan right",
                "on_screen_text": "Sudah Terjual 3400",
                "voiceover": "Sudah terjual lebih dari 3000 unit di marketplace.",
            },
            {
                "scene_no": 4,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": "A smartphone showing music waveform with soft ambient background, vertical 9:16",
                "camera_motion": "slow tilt down",
                "on_screen_text": "Cek Keranjang Sekarang",
                "voiceover": "Yuk langsung klik keranjang kuning untuk promo hari ini.",
            },
        ],
        "voiceover_full": "Ini dia earphone bluetooth dengan bass mantap. Baterainya tahan sampai 24 jam pemakaian. Sudah terjual lebih dari 3000 unit di marketplace. Yuk langsung klik keranjang kuning untuk promo hari ini.",
        "caption": "Earphone bluetooth wireless tahan 24 jam buat temani hari kamu! #earphone #tws #audio",
        "hashtags": ["#earphone", "#tws", "#audio"],
        "cta": "Klik keranjang kuning sekarang!",
        "disclosure": {"ai_generated": True, "affiliate": True},
        "claims_used": [
            {"claim": "baterai tahan 24 jam", "source_field": "description"},
            {"claim": "terjual 3400", "source_field": "sold"},
        ],
    }


def test_valid_plan_passes(valid_plan):
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert errors == []


def test_fail_invalid_aspect_ratio(valid_plan):
    valid_plan["aspect_ratio"] = "16:9"
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("aspect_ratio" in e for e in errors)


def test_fail_scenes_count_out_of_bounds(valid_plan):
    # Kurang dari batas minimum scene (1 scene)
    valid_plan["scenes"] = valid_plan["scenes"][:1]
    valid_plan["total_duration_sec"] = 6
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=6)
    assert any("scenes" in e for e in errors)


def test_fail_scene_duration_exceeds_veo_limit(valid_plan):
    # Veo limit per scene max 8 detik
    valid_plan["scenes"][0]["duration_sec"] = 10
    valid_plan["total_duration_sec"] = 28
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=28)
    assert any("durasi scene" in e.lower() for e in errors)


def test_fail_sum_durations_mismatch(valid_plan):
    valid_plan["total_duration_sec"] = 20  # sum of scenes is 24
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("jumlah durasi scene" in e.lower() for e in errors)


def test_fail_target_duration_drift(valid_plan):
    # target 15 detik, tapi total 24 detik (selisih > 3 detik)
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=15)
    assert any("target durasi" in e.lower() for e in errors)


def test_fail_scene_no_not_sequential(valid_plan):
    valid_plan["scenes"][1]["scene_no"] = 4
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("berurutan" in e.lower() for e in errors)


def test_fail_scene_one_not_product_photo(valid_plan):
    valid_plan["scenes"][0]["visual_type"] = "ai_clip"
    valid_plan["scenes"][0]["reference_image"] = None
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("Scene pertama wajib" in e for e in errors)


def test_fail_product_photo_missing_reference_image(valid_plan):
    valid_plan["scenes"][0]["reference_image"] = "not_exist.jpg"
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("reference_image" in e for e in errors)


def test_fail_hook_too_long(valid_plan):
    valid_plan["hook"] = "Satu dua tiga empat lima enam tujuh delapan sembilan sepuluh sebelas dua belas tiga belas"
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("hook" in e.lower() for e in errors)


def test_fail_on_screen_text_too_long(valid_plan):
    valid_plan["scenes"][0]["on_screen_text"] = "Satu dua tiga empat lima enam tujuh delapan sembilan"
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("on_screen_text" in e.lower() for e in errors)


def test_fail_disclosure_missing_or_false(valid_plan):
    valid_plan["disclosure"] = {"ai_generated": False, "affiliate": True}
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("disclosure" in e.lower() for e in errors)


def test_fail_numbers_in_voiceover_without_claims_used(valid_plan):
    # Voiceover ada angka tapi claims_used dikosongkan
    valid_plan["claims_used"] = []
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("claims_used" in e.lower() for e in errors)


def test_fail_banned_deceptive_phrases(valid_plan):
    valid_plan["scenes"][0]["voiceover"] = "Ini barang sudah kupakai sebulan dan mantap banget."
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("kata/klaim terlarang" in e.lower() for e in errors)


def test_fail_banned_overclaim_medical(valid_plan):
    valid_plan["scenes"][0]["voiceover"] = "Produk herbal ini dapat menyembuhkan segala keluhan."
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("kata/klaim terlarang" in e.lower() for e in errors)


def test_fail_banned_overclaim_brightening(valid_plan):
    valid_plan["scenes"][0]["voiceover"] = "Lotion ini dapat mencerahkan dan memutihkan instan."
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("kata/klaim terlarang" in e.lower() for e in errors)


def test_fail_flow_prompt_missing_delivery_fields(valid_plan):
    valid_plan["scenes"][0]["flow_prompt"] = {
        "subject": "Product close-up",
        "concept": "faceless",
    }
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("voiceover" in e for e in errors)
    assert any("on_screen_text" in e for e in errors)


def test_fail_faceless_violation(valid_plan):
    valid_plan["scenes"][0]["flow_prompt"] = "A smiling woman face looking directly into the camera in vertical 9:16"
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("wajah" in e.lower() or "faceless" in e.lower() for e in errors)


def test_valid_plan_without_voiceover(valid_plan):
    valid_plan["has_voiceover"] = False
    valid_plan["audio_type"] = "commercial_music"
    valid_plan["music_style"] = "Upbeat modern commercial pop-house, luxury chill beats, 115 BPM"
    valid_plan["voiceover_full"] = None
    for sc in valid_plan["scenes"]:
        sc["voiceover"] = None
        sc["sound_effects"] = "Punchy modern audio sweep with subtle bassline"
        sc["flow_prompt"] = {
            "subject": "Product hero shot",
            "concept": "faceless",
            "on_screen_text": "Earphone Bluetooth TWS",
            "sound_effects": "Punchy audio cue",
            "voiceover": None,
        }

    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert errors == []


def test_banned_phrase_in_caption_hook_and_cta(valid_plan):
    valid_plan["caption_hook"] = "Dijamin 100% bikin kamu kaget!"
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("terlarang" in e.lower() for e in errors)

    valid_plan["caption_hook"] = "Capek kabel kusut tiap hari?"
    valid_plan["cta"] = "Pasti manjur, klik keranjang kuning sekarang!"
    errors2 = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("terlarang" in e.lower() for e in errors2)


def test_story_stage_sequence_valid_and_invalid(valid_plan):
    stages = ["hook", "masalah", "solusi", "cta"]
    for sc, st in zip(valid_plan["scenes"], stages):
        sc["story_stage"] = st
    assert validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24) == []

    # Urutan terbalik: masalah sebelum hook -> harus ditolak
    valid_plan["scenes"][0]["story_stage"] = "masalah"
    valid_plan["scenes"][1]["story_stage"] = "hook"
    errors = validate_plan(valid_plan, available_images=["01.jpg", "02.jpg"], target_duration=24)
    assert any("story_stage" in e.lower() for e in errors)
