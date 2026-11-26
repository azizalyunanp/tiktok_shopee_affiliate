from __future__ import annotations

import io
import json
import time
from pathlib import Path
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient

import config
import db
import services
from web.app import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    img_dir = tmp_path / "images"
    export_dir = tmp_path / "exports"
    video_dir = tmp_path / "videos"
    monkeypatch.setattr(config, "IMAGES_DIR", img_dir)
    monkeypatch.setattr(config, "EXPORTS_DIR", export_dir)
    monkeypatch.setattr(config, "VIDEOS_DIR", video_dir)

    db.init_db()
    with TestClient(app) as tc:
        yield tc


def test_trending_page_and_import(client, monkeypatch):
    import kalodata

    monkeypatch.setattr(kalodata, "is_kalodata_configured", lambda: True)
    monkeypatch.setattr(
        kalodata,
        "fetch_trending_products",
        lambda **kwargs: (
            [
                {
                    "rank": 1,
                    "item_id": "test_viral_item",
                    "product_id": "test_viral_item",
                    "name": "Serum Niacinamide Glowing Viral",
                    "price": 85000,
                    "sold": 15000,
                    "revenue": 1275000000,
                    "revenue_formatted": "Rp 1.3 M",
                    "trend_score": "Rp 1.3 M (7day)",
                    "shop_name": "Glow Official",
                    "category": "Beauty",
                    "image_urls": [],
                    "source": "kalodata",
                }
            ],
            1,
            None,
        ),
    )

    # 1. Page view
    res = client.get("/trending")
    assert res.status_code == 200
    assert "Produk TikTok Sedang Booming" in res.text
    assert "Serum Niacinamide Glowing Viral" in res.text

    # 2. Import item
    item_payload = json.dumps({
        "item_id": "test_viral_item",
        "name": "Serum Niacinamide Glowing Viral",
        "price": 85000,
        "sold": 15000,
        "shop_name": "Glow Official",
        "description": "Serum viral mencerahkan wajah",
        "url": "https://shop.tiktok.com/view/product/test_viral_item",
    })
    res_import = client.post("/trending/import", data={"item_json": item_payload})
    assert res_import.status_code == 200
    assert "berhasil diimpor" in res_import.text
    assert "Buka Produk" in res_import.text


def test_reject_unauthorized_host(client):
    res = client.get("/", headers={"host": "evil-domain.com"})
    assert res.status_code == 400
    assert "Akses ditolak" in res.text


def test_index_page_empty_and_populated(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "Daftar Produk Affiliate" in res.text

    # Tambah produk lewat services
    prod_id = services.add_manual_product({"name": "Produk Web Test", "price": 50000}, [])
    res2 = client.get("/")
    assert res2.status_code == 200
    assert "Produk Web Test" in res2.text


def test_add_manual_product_with_image(client):
    fake_img = io.BytesIO(b"fake image bytes")
    files = {"images": ("test.jpg", fake_img, "image/jpeg")}
    data = {
        "name": "Kemeja Kantor Formal",
        "price": 120000,
        "price_before": 180000,
        "sold": 250,
        "rating": 4.8,
        "shop_name": "Fashion Store",
        "description": "Kemeja bahan katun sejuk.",
    }

    res = client.post("/products/new/manual", data=data, files=files, follow_redirects=False)
    assert res.status_code == 303
    redirect_url = res.headers["location"]
    assert "/products/" in redirect_url

    detail_res = client.get(redirect_url)
    assert detail_res.status_code == 200
    assert "Kemeja Kantor Formal" in detail_res.text


def test_toggle_checklist_step(client):
    prod_id = services.add_manual_product({"name": "Barang Checklist", "price": 30000}, [])

    # Toggle clips
    res = client.post(f"/products/{prod_id}/checklist/clips")
    assert res.status_code == 200
    assert "checked" in res.text

    # Toggle edited -> video_done
    res2 = client.post(f"/products/{prod_id}/checklist/edited")
    assert res2.status_code == 200
    assert "badge-video_done" in res2.text

    # Toggle uploaded -> posted
    res3 = client.post(f"/products/{prod_id}/checklist/uploaded")
    assert res3.status_code == 200
    assert "badge-posted" in res3.text


def test_image_route_and_path_traversal(client, tmp_path):
    prod_id = 42
    target_dir = config.IMAGES_DIR / str(prod_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    img_file = target_dir / "01.jpg"
    img_file.write_bytes(b"valid image")

    # 1. Valid request
    res = client.get(f"/images/{prod_id}/01.jpg")
    assert res.status_code == 200
    assert res.content == b"valid image"

    # 2. Path traversal attempt
    res_traversal = client.get(f"/images/{prod_id}/../../etc/passwd")
    assert res_traversal.status_code in (400, 403, 404)


def test_generate_job_and_prompt_view(client):
    prod_id = services.add_manual_product({"name": "Earphone AI", "price": 99000}, [])

    plan = {
        "product_id": prod_id,
        "video_title": "Earphone Canggih",
        "aspect_ratio": "9:16",
        "total_duration_sec": 24,
        "hook": "Masih pakai kabel kusut?",
        "scenes": [
            {
                "scene_no": 1,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": "Cinematic shot of earbuds, vertical 9:16",
                "camera_motion": "slow zoom in",
                "on_screen_text": "Earphone Canggih",
                "voiceover": "Ini dia earphone canggih.",
            },
            {
                "scene_no": 2,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": "Hands working on laptop, vertical 9:16",
                "camera_motion": "static shot",
                "on_screen_text": "Tahan Seharian",
                "voiceover": "Baterai tahan seharian.",
            },
            {
                "scene_no": 3,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": "Desk setup ambient light, vertical 9:16",
                "camera_motion": "pan left",
                "on_screen_text": "Terlaris",
                "voiceover": "Sudah terjual ribuan.",
            },
            {
                "scene_no": 4,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": "Smartphone on desk, vertical 9:16",
                "camera_motion": "tilt down",
                "on_screen_text": "Beli Sekarang",
                "voiceover": "Klik keranjang sekarang.",
            },
        ],
        "voiceover_full": "Ini dia earphone canggih. Baterai tahan seharian. Sudah terjual ribuan. Klik keranjang sekarang.",
        "caption": "Earphone canggih tanpa kabel!",
        "hashtags": ["#earphone"],
        "cta": "Beli sekarang!",
        "disclosure": {"ai_generated": True, "affiliate": True},
        "claims_used": [],
    }

    with patch("generator.generate_video_plan", return_value=plan):
        # Trigger generate with use_vision=True
        gen_res = client.post(
            f"/products/{prod_id}/generate",
            data={"style": "santai", "duration": 24, "use_vision": "true"},
        )
        assert gen_res.status_code == 200

        # Wait for worker thread to finish job
        time.sleep(0.3)

        # Prompt view
        view_res = client.get(f"/products/{prod_id}/prompts/1")
        assert view_res.status_code == 200
        assert "Masih pakai kabel kusut?" in view_res.text
        assert 'data-copy="Masih pakai kabel kusut?"' in view_res.text

        # JSON download
        json_res = client.get(f"/products/{prod_id}/prompts/1.json")
        assert json_res.status_code == 200
        data = json.loads(json_res.content)
        assert data["video_title"] == "Earphone Canggih"


def test_generate_flow_without_voiceover_default(client):
    prod_id = services.add_manual_product(
        {"name": "Parfum Santal", "price": 150000, "sold": 500, "rating": 4.9},
        [],
    )

    plan = {
        "product_id": prod_id,
        "video_title": "Parfum Santal Mewah",
        "aspect_ratio": "9:16",
        "total_duration_sec": 12,
        "has_voiceover": False,
        "audio_type": "commercial_music",
        "music_style": "Upbeat modern commercial pop-house, luxury chill beats, 115 BPM",
        "hook": "Wangi parfum pria mewah tahan lama",
        "scenes": [
            {
                "scene_no": 1,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": {
                    "subject": "Product hero shot",
                    "concept": "faceless",
                    "on_screen_text": "Parfum Santal Mewah",
                    "sound_effects": "Clean bass drop",
                    "voiceover": None,
                },
                "camera_motion": "slow zoom in",
                "on_screen_text": "Parfum Santal Mewah",
                "voiceover": None,
                "sound_effects": "Clean bass drop",
            },
            {
                "scene_no": 2,
                "duration_sec": 6,
                "visual_type": "ai_clip",
                "reference_image": None,
                "flow_prompt": {
                    "subject": "Hand mist spray",
                    "concept": "faceless",
                    "on_screen_text": "Klik Keranjang Kuning",
                    "sound_effects": "Crisp spray sound effect",
                    "voiceover": None,
                },
                "camera_motion": "slow pan",
                "on_screen_text": "Klik Keranjang Kuning",
                "voiceover": None,
                "sound_effects": "Crisp spray sound effect",
            },
        ],
        "voiceover_full": None,
        "caption": "Parfum mewah tahan lama buat kamu!",
        "hashtags": ["#parfum", "#affiliate"],
        "cta": "Klik keranjang kuning sekarang!",
        "disclosure": {"ai_generated": True, "affiliate": True},
        "claims_used": [],
    }

    with patch("generator.generate_video_plan", return_value=plan):
        # Trigger generate without voiceover (default unchecked)
        gen_res = client.post(
            f"/products/{prod_id}/generate",
            data={"style": "santai", "duration": 12},
        )
        assert gen_res.status_code == 200

        time.sleep(0.3)

        view_res = client.get(f"/products/{prod_id}/prompts/1")
        assert view_res.status_code == 200
        assert "Musik Marketing Profesional" in view_res.text
        assert "SOUND EFFECTS / AUDIO CUE:" in view_res.text


def test_open_video_folder_endpoint(client):
    with patch("services.open_folder_in_os", return_value=True) as mock_open:
        res = client.post("/products/19/prompts/1/open-folder")
        assert res.status_code == 200
        assert "Folder dibuka" in res.text
        assert mock_open.call_count == 1


def test_product_detail_shows_tiktok_form(client):
    prod_id = services.add_manual_product({"name": "Produk TikTok UI", "price": 25000}, [])
    res = client.get(f"/products/{prod_id}")
    assert res.status_code == 200
    assert "TikTok Product ID" in res.text
    assert "Buat Batch Jadwal Post" in res.text


def test_save_tiktok_info_endpoint(client):
    prod_id = services.add_manual_product({"name": "Produk ID Panjang Sekali", "price": 10000}, [])
    res = client.post(
        f"/products/{prod_id}/tiktok-info",
        data={"tiktok_product_id": "1737767276926698984", "tiktok_link_title": ""},
    )
    assert res.status_code == 200
    prod = services.get_product(prod_id)
    assert prod["tiktok_product_id"] == "1737767276926698984"
    # title defaulted to first 30 chars of product name
    assert prod["tiktok_link_title"] == "Produk ID Panjang Sekali"[:30]


def test_schedules_page_renders(client, monkeypatch, tmp_path):
    import tiktok_uploader

    monkeypatch.setattr(tiktok_uploader, "SESSION_FILE", tmp_path / "nope.json")
    res = client.get("/schedules")
    assert res.status_code == 200
    assert "Jadwal Post TikTok Studio" in res.text
    assert "Belum login TikTok" in res.text


def test_create_schedule_endpoint_requires_video(client):
    prod_id = services.add_manual_product(
        {"name": "Tanpa Video", "tiktok_product_id": "123"}, []
    )
    res = client.post(f"/products/{prod_id}/schedule", data={"slot_count": 2, "post_mode": "schedule"})
    assert res.status_code == 200
    assert "Belum ada video" in res.text
