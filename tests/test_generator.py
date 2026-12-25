from __future__ import annotations

import json
from unittest.mock import MagicMock, patch
import pytest
from models import GenerationError
import db
import services
import generator


@pytest.fixture
def test_db_path(tmp_path):
    p = tmp_path / "test.db"
    db.init_db(p)
    return p


@pytest.fixture
def sample_valid_plan():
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
                "flow_prompt": "Close-up cinematic shot of earbuds on dark background, vertical 9:16",
                "camera_motion": "slow zoom in",
                "on_screen_text": "Earphone Bluetooth",
                "voiceover": "Ini dia earphone bluetooth dengan bass mantap.",
            },
            {
                "scene_no": 2,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": "Hands working on laptop desk setup, vertical 9:16",
                "camera_motion": "static shot",
                "on_screen_text": "Baterai 24 Jam",
                "voiceover": "Baterainya tahan sampai 24 jam pemakaian.",
            },
            {
                "scene_no": 3,
                "duration_sec": 6,
                "visual_type": "product_photo",
                "reference_image": "01.jpg",
                "flow_prompt": "Macro details of charging case, vertical 9:16",
                "camera_motion": "slow pan right",
                "on_screen_text": "Terjual 3400 Unit",
                "voiceover": "Sudah terjual lebih dari 3000 unit di marketplace.",
            },
            {
                "scene_no": 4,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": "Cozy room ambient light, vertical 9:16",
                "camera_motion": "slow tilt down",
                "on_screen_text": "Cek Keranjang Kuning",
                "voiceover": "Yuk langsung klik keranjang kuning sekarang.",
            },
        ],
        "voiceover_full": "Ini dia earphone bluetooth dengan bass mantap. Baterainya tahan sampai 24 jam pemakaian. Sudah terjual lebih dari 3000 unit di marketplace. Yuk langsung klik keranjang kuning sekarang.",
        "caption": "Earphone bluetooth wireless bass mantap!",
        "hashtags": ["#earphone", "#bluetooth"],
        "cta": "Klik keranjang kuning sekarang!",
        "disclosure": {"ai_generated": True, "affiliate": True},
        "claims_used": [
            {"claim": "baterai 24 jam", "source_field": "description"},
            {"claim": "terjual 3400", "source_field": "sold"},
        ],
    }


def make_mock_client(responses: list[str]):
    mock_client = MagicMock()
    mock_messages = MagicMock()

    side_effects = []
    for r in responses:
        msg = MagicMock()
        block = MagicMock()
        block.text = r
        msg.content = [block]
        side_effects.append(msg)

    mock_messages.create.side_effect = side_effects
    mock_client.messages = mock_messages
    return mock_client


def test_normalize_plan_preserves_uploaded_product_reference(sample_valid_plan):
    sample_valid_plan["scenes"][0]["flow_prompt"] = {
        "subject": "Product display",
        "concept": "faceless",
        "negative_prompt": "no people",
    }
    sample_valid_plan["scenes"][0]["visual_type"] = "product_photo"
    sample_valid_plan["scenes"][0]["reference_image"] = "01.jpg"

    plan = generator._normalize_plan(sample_valid_plan)
    first = plan["scenes"][0]["flow_prompt"]

    assert first["reference_image"] == "01.jpg"
    assert "preserve" in first["reference_image_instruction"].lower()
    assert "voiceover" in first
    assert "on_screen_text" in first


def test_analyze_product_images_vision(tmp_path):
    mock_client = MagicMock()
    mock_msg = MagicMock()
    mock_block = MagicMock()
    mock_block.text = "Dark blue squeeze tube with black flip-top cap."
    mock_msg.content = [mock_block]
    mock_client.messages.create.return_value = mock_msg

    fake_img = tmp_path / "01.jpg"
    fake_img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00\xff\xdb\x00C\x00")

    desc = generator.analyze_product_images(
        image_paths=[fake_img],
        client=mock_client,
    )
    assert "tube" in desc.lower() or "dark blue" in desc.lower()
    assert mock_client.messages.create.call_count == 1


def test_generate_video_plan_with_vision(sample_valid_plan):
    resp_text = json.dumps(sample_valid_plan)
    client = make_mock_client([resp_text])

    prod = {"id": 1, "name": "Earphone TWS", "price": 100000, "sold": 3400, "description": "Baterai 24 jam"}
    plan = generator.generate_video_plan(
        prod,
        ["01.jpg"],
        style="santai",
        duration=24,
        client=client,
        visual_context="Matte black charging case with small glossy earbuds",
    )
    assert plan["video_title"] == "Earphone Bluetooth Bass Mantap"
    # Call prompt includes visual_context
    sent_prompt = client.messages.create.call_args[1]["messages"][0]["content"]
    assert "Matte black charging case" in sent_prompt


def test_generate_video_plan_success(sample_valid_plan):
    resp_text = json.dumps(sample_valid_plan)
    client = make_mock_client([resp_text])

    prod = {"id": 1, "name": "Earphone TWS", "price": 100000, "sold": 3400, "description": "Baterai 24 jam"}
    plan = generator.generate_video_plan(prod, ["01.jpg"], style="santai", duration=24, client=client)
    assert plan["video_title"] == "Earphone Bluetooth Bass Mantap"
    assert client.messages.create.call_count == 1


def test_generate_retry_on_invalid_then_succeed(sample_valid_plan):
    # Percobaan 1: invalid aspect_ratio
    invalid_plan = dict(sample_valid_plan)
    invalid_plan["aspect_ratio"] = "16:9"

    # Percobaan 2: valid plan
    client = make_mock_client([json.dumps(invalid_plan), json.dumps(sample_valid_plan)])

    prod = {"id": 1, "name": "Earphone TWS", "price": 100000, "sold": 3400, "description": "Baterai 24 jam"}
    plan = generator.generate_video_plan(prod, ["01.jpg"], style="santai", duration=24, client=client)
    assert plan["aspect_ratio"] == "9:16"
    assert client.messages.create.call_count == 2


def test_generate_exhausts_retries_and_raises(sample_valid_plan):
    # Selalu invalid
    invalid_plan = dict(sample_valid_plan)
    invalid_plan["aspect_ratio"] = "16:9"

    client = make_mock_client([
        json.dumps(invalid_plan),
        json.dumps(invalid_plan),
        json.dumps(invalid_plan),
    ])

    prod = {"id": 1, "name": "Earphone TWS", "price": 100000, "sold": 3400, "description": "Baterai 24 jam"}
    with pytest.raises(GenerationError) as exc_info:
        generator.generate_video_plan(prod, ["01.jpg"], style="santai", duration=24, client=client)
    assert "gagal setelah 2 retry" in str(exc_info.value).lower()


def test_generate_for_product_integration(test_db_path, sample_valid_plan, tmp_path):
    img = tmp_path / "01.jpg"
    img.write_bytes(b"dummy image")
    prod_id = services.add_manual_product(
        {"name": "Earphone TWS", "price": 100000, "sold": 3400, "description": "Baterai 24 jam"},
        [img],
        db_path=test_db_path,
    )
    client = make_mock_client([json.dumps(sample_valid_plan)])

    v1 = generator.generate_for_product(
        prod_id, style="santai", duration=24, db_path=test_db_path, client=client
    )
    assert v1 == 1

    prod = services.get_product(prod_id, db_path=test_db_path)
    assert prod["status"] == "prompted"
    assert len(prod["prompts"]) == 1

    # Second generate -> version 2
    client2 = make_mock_client([json.dumps(sample_valid_plan)])
    v2 = generator.generate_for_product(
        prod_id, style="storytelling", duration=24, db_path=test_db_path, client=client2
    )
    assert v2 == 2
    prod_after = services.get_product(prod_id, db_path=test_db_path)
    assert len(prod_after["prompts"]) == 2


def test_generate_video_plan_without_voiceover(sample_valid_plan):
    # Set flow_prompt to dict format
    for sc in sample_valid_plan["scenes"]:
        sc["flow_prompt"] = {
            "subject": sc["flow_prompt"],
            "concept": "faceless",
            "on_screen_text": sc["on_screen_text"],
            "voiceover": sc["voiceover"],
        }
    resp_text = json.dumps(sample_valid_plan)
    client = make_mock_client([resp_text])

    prod = {"id": 1, "name": "Earphone TWS", "price": 100000, "sold": 3400, "description": "Baterai 24 jam"}
    plan = generator.generate_video_plan(
        prod, ["01.jpg"], style="santai", duration=24, client=client, has_voiceover=False
    )
    assert plan["has_voiceover"] is False
    assert plan["audio_type"] == "commercial_music"
    assert plan["voiceover_full"] is None
    for sc in plan["scenes"]:
        assert sc["voiceover"] is None
        assert "sound_effects" in sc
        assert sc["flow_prompt"]["voiceover"] is None
    assert plan["caption_hook"] == sample_valid_plan["hook"]
    assert "keranjang kuning" in plan["cta"].lower()
    assert [sc["story_stage"] for sc in plan["scenes"]] == ["hook", "masalah", "solusi", "cta"]


def test_recommend_schedule_slots_ai_and_collision_avoidance():
    prods = [
        {"id": 1, "name": "Baju Anak Gasba", "price": 55000, "sold": 500, "description": "Setelan anak"},
        {"id": 2, "name": "Parfum Fyne", "price": 89000, "sold": 1200, "description": "Wangi tahan lama"},
    ]
    # Simulasi AI mengembalikan jam yang tabrakan untuk kedua produk
    ai_json = json.dumps({
        "summary": "Fokus pagi dan malam WIB.",
        "recommendations": [
            {"product_id": 1, "slots": ["2099-12-01 07:30", "2099-12-01 19:30"], "reason": "Ibu aktif pagi & malam"},
            {"product_id": 2, "slots": ["2099-12-01 07:30", "2099-12-01 19:30"], "reason": "Prime hour"},
        ],
    })
    client = make_mock_client([ai_json])
    res = generator.recommend_schedule_slots(
        products=prods,
        start_date="2099-12-01",
        slots_per_product=2,
        min_gap_minutes=60,
        existing_times=["2099-12-01 07:30"],
        client=client,
    )
    assert res["source"] == "ai"
    all_slots = [t for r in res["recommendations"] for t in r["slots"]]
    assert len(all_slots) == 4
    # Tidak ada slot yang sama dan tidak memakai 07:30 yang sudah terpakai
    assert "2099-12-01 07:30" not in all_slots
    assert len(set(all_slots)) == 4


def test_recommend_schedule_slots_fallback_when_ai_fails():
    prods = [{"id": 1, "name": "Kaos Polos", "price": 45000, "sold": 100, "description": "Katun combed"}]
    bad_client = MagicMock()
    bad_client.messages.create.side_effect = RuntimeError("API down")
    res = generator.recommend_schedule_slots(
        products=prods,
        start_date="2099-12-05",
        slots_per_product=2,
        min_gap_minutes=60,
        client=bad_client,
    )
    assert res["source"] == "fallback"
    assert len(res["recommendations"]) == 1
    assert len(res["recommendations"][0]["slots"]) == 2


def test_check_ai_model_health_ok_and_error():
    ok_client = make_mock_client(["OK"])
    st_ok = generator.check_ai_model_health(client=ok_client)
    assert st_ok["ok"] is True
    assert st_ok["reply"] == "OK"

    bad_client = MagicMock()
    bad_client.messages.create.side_effect = TimeoutError("Request timed out")
    st_err = generator.check_ai_model_health(client=bad_client)
    assert st_err["ok"] is False
    assert "timed out" in st_err["error"]


def test_recommend_schedule_enforces_4h_same_product_gap():
    from datetime import datetime

    prods = [{"id": 1, "name": "Blouse"}]
    res = generator._fallback_schedule_slots(
        products=prods,
        start_date="2030-01-01",
        slots_per_product=2,
        min_gap_minutes=60,
        occupied=[],
        floor_dt=datetime(2030, 1, 1, 6, 0),
    )
    s1, s2 = res["recommendations"][0]["slots"]
    dt1 = datetime.strptime(s1, "%Y-%m-%d %H:%M")
    dt2 = datetime.strptime(s2, "%Y-%m-%d %H:%M")
    assert (dt2 - dt1).total_seconds() >= 240 * 60


def test_hard_selling_prompt_includes_safe_promo_when_discount_available(sample_valid_plan):
    client = make_mock_client([json.dumps(sample_valid_plan)])
    prod = {
        "id": 1,
        "name": "MOANA Blouse Bordir",
        "price": 77805,
        "price_before": 180000,
        "sold": 5282,
        "description": "Blouse rayon twill adem.",
    }

    generator.generate_video_plan(prod, ["01.jpg"], style="hard_selling", duration=24, client=client)
    sent_prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "HARD SELLING" in sent_prompt
    assert "TANPA ajakan CTA" in sent_prompt
    assert "lagi promo" in sent_prompt
    assert "DILARANG memakai istilah 'harga coret'" in sent_prompt
    assert "DILARANG menyebut nominal angka Rupiah pasti" in sent_prompt


def test_hard_selling_prompt_forbids_fake_strikethrough_when_price_before_missing(sample_valid_plan):
    client = make_mock_client([json.dumps(sample_valid_plan)])
    prod = {
        "id": 1,
        "name": "MOANA Blouse Bordir",
        "price": 77805,
        "price_before": None,
        "sold": 5282,
        "description": "Blouse rayon twill adem.",
    }

    generator.generate_video_plan(prod, ["01.jpg"], style="hard_selling", duration=24, client=client)
    sent_prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "HARD SELLING" in sent_prompt
    assert "DILARANG memakai istilah 'harga coret'" in sent_prompt


def test_llm_provider_agy_success_and_not_logged_in(monkeypatch, sample_valid_plan):
    monkeypatch.setenv("LLM_PROVIDER", "agy")
    monkeypatch.setenv("AGY_BIN", "agy")
    monkeypatch.setenv("AGY_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("AGY_EFFORT", "medium")

    ok_proc = MagicMock(returncode=0, stdout=json.dumps(sample_valid_plan), stderr="")
    with patch("generator.subprocess.run", return_value=ok_proc) as mock_run:
        prod = {"id": 1, "name": "Earphone TWS", "price": 100000, "sold": 3400, "description": "Baterai 24 jam"}
        plan = generator.generate_video_plan(prod, ["01.jpg"], style="santai", duration=24)
        assert plan["hook"] == sample_valid_plan["hook"]
        cmd = mock_run.call_args.args[0]
        assert cmd[0] == "agy"
        assert "-p" in cmd
        assert "--model" in cmd
        assert "gemini-4-hydrogen" in cmd
        assert "--effort" in cmd
        assert "medium" in cmd

    unauth_proc = MagicMock(returncode=1, stdout="", stderr="Error: Please sign in to view account usage.")
    with patch("generator.subprocess.run", return_value=unauth_proc):
        st = generator.check_ai_model_health()
        assert st["ok"] is False
        assert "agy login" in st["error"]


def test_storytelling_prompt_forbids_exact_price_mention(sample_valid_plan):
    client = make_mock_client([json.dumps(sample_valid_plan)])
    prod = {
        "id": 1,
        "name": "Parfum Elegan",
        "price": 89000,
        "sold": 1200,
        "description": "Wangi tahan lama.",
    }
    generator.generate_video_plan(prod, ["01.jpg"], style="storytelling", duration=24, client=client)
    sent_prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "DILARANG menyebut nominal angka Rupiah/harga pasti" in sent_prompt
