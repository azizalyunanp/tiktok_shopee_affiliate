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
    res = client.get("/products")
    assert res.status_code == 200
    assert "Daftar Produk Affiliate" in res.text

    # Tambah produk lewat services
    prod_id = services.add_manual_product({"name": "Produk Web Test", "price": 50000}, [])
    res2 = client.get("/products")
    assert res2.status_code == 200
    assert "Produk Web Test" in res2.text


def test_dashboard_metrics_and_action_banner(client, tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import config
    import db

    empty = client.get("/")
    assert empty.status_code == 200
    assert "Video hari ini" in empty.text
    assert "Belum ada video dijadwalkan untuk hari ini" in empty.text

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    pid = services.add_manual_product({"name": "Produk Dashboard"}, [])
    vdir = config.VIDEOS_DIR / str(pid) / "v1"
    vdir.mkdir(parents=True, exist_ok=True)
    vfile = vdir / "final.mp4"
    vfile.write_bytes(b"v1")

    today_str = datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%Y-%m-%d")
    with db.db_session() as conn:
        conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, ai_label_applied, created_at)
            VALUES (?, 'bd1', 1, ?, 'cap ok', ?, 'schedule', 'posted', FALSE, '2026-01-01T00:00:00')
            """,
            (pid, f"{today_str} 12:00", str(vfile)),
        )
        conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, result_message, created_at)
            VALUES (?, 'bd1', 2, ?, 'cap fail', ?, 'schedule', 'failed', 'Upload error', '2026-01-01T00:00:00')
            """,
            (pid, f"{today_str} 18:00", str(vfile)),
        )

    res = client.get("/")
    assert res.status_code == 200
    assert "Produk Dashboard" in res.text
    assert "Perlu tindakan" in res.text
    assert "Label konten AI belum aktif" in res.text
    assert "Upload error" in res.text
    assert "✓ Tayang" in res.text
    assert "✕ Gagal" in res.text
    assert "–" in res.text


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
    assert "/schedules" in res.text
    assert "Buat Batch Jadwal Post" not in res.text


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
    import config
    import tiktok_uploader

    monkeypatch.setattr(config, "TIKTOK_CHROME_CDP_URL", "")
    monkeypatch.setattr(tiktok_uploader, "SESSION_FILE", tmp_path / "nope.json")
    res = client.get("/schedules")
    assert res.status_code == 200
    assert "Jadwal Post" in res.text
    assert "Sesi TikTok terputus" in res.text


def test_create_schedule_endpoint_requires_video(client):
    prod_id = services.add_manual_product(
        {"name": "Tanpa Video", "tiktok_product_id": "123"}, []
    )
    res = client.post(f"/products/{prod_id}/schedule", data={"slot_count": 2, "post_mode": "schedule"})
    assert res.status_code == 200
    assert "Belum ada video" in res.text


def test_mass_schedule_ai_recommend_and_create(client, monkeypatch, tmp_path):
    import config
    import generator
    import tiktok_uploader

    monkeypatch.setattr(tiktok_uploader, "SESSION_FILE", tmp_path / "nope.json")
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")

    p1 = services.add_manual_product({"name": "Setelan Anak", "tiktok_product_id": "111222"}, [])
    p2 = services.add_manual_product({"name": "Belum Ada Video", "tiktok_product_id": "333444"}, [])

    vdir = config.VIDEOS_DIR / str(p1) / "v1"
    vdir.mkdir(parents=True)
    (vdir / "final.mp4").write_bytes(b"fake_mp4")

    # Cek readiness: p1 siap, p2 belum siap
    readiness = services.list_products_for_mass_schedule()
    by_id = {r["id"]: r for r in readiness}
    assert by_id[p1]["ready"] is True
    assert by_id[p2]["ready"] is False

    monkeypatch.setattr(
        generator,
        "recommend_schedule_slots",
        lambda products, start_date, slots_per_product=2, min_gap_minutes=60, existing_times=None: {
            "summary": "Jam terbaik pagi & malam WIB.",
            "recommendations": [
                {"product_id": p["id"], "slots": ["2099-12-01 07:30", "2099-12-01 19:30"], "reason": "Audiens aktif"}
                for p in products
            ],
            "source": "ai",
        },
    )

    rec_res = client.post(
        "/schedules/ai-recommend",
        data={"product_ids": [str(p1)], "start_date": "2099-12-01", "slots_per_product": "2", "min_gap_minutes": "60"},
    )
    assert rec_res.status_code == 200
    assert "Jam terbaik pagi" in rec_res.text
    assert "2099-12-01 07:30" in rec_res.text

    monkeypatch.setattr(
        generator,
        "generate_caption_options",
        lambda prod, count=3: [
            {"caption_hook": "Hook 1", "caption": "Cap 1", "hashtags": ["#fyp"], "cta": "Klik keranjang kuning!"},
            {"caption_hook": "Hook 2", "caption": "Cap 2", "hashtags": ["#racun"], "cta": "Cek keranjang kuning!"},
        ],
    )
    monkeypatch.setattr(
        tiktok_uploader,
        "create_video_variation",
        lambda src, dst, slot_no: (dst.parent.mkdir(parents=True, exist_ok=True), dst.write_bytes(b"var"), dst)[2],
    )

    create_res = client.post(
        "/schedules/mass-create",
        data={"product_ids": [str(p1)], f"slots_{p1}": ["2099-12-01 07:30", "2099-12-01 19:30"], "post_mode": "schedule"},
        follow_redirects=False,
    )
    assert create_res.status_code == 303
    assert "created=2" in create_res.headers["location"]

    posts = services.list_scheduled_posts()
    assert len(posts) == 2
    assert {p["scheduled_time"] for p in posts} == {"2099-12-01 07:30", "2099-12-01 19:30"}
    assert posts[0]["caption"] != posts[1]["caption"]


def test_elevenlabs_credits_endpoint(client, monkeypatch):
    import flow_runner

    monkeypatch.setenv("TTS_PROVIDER", "elevenlabs")
    monkeypatch.setattr(
        flow_runner,
        "get_elevenlabs_credits",
        lambda force_refresh=False: {"ok": True, "tier": "free", "used": 9900, "limit": 10000, "remaining": 100},
    )
    res_ok = client.get("/elevenlabs/credits?estimated=50")
    assert res_ok.status_code == 200
    assert "100 / 10,000" in res_ok.text
    assert "Cukup" in res_ok.text

    res_low = client.get("/elevenlabs/credits?estimated=250")
    assert res_low.status_code == 200
    assert "Kurang dari estimasi (250 credit)" in res_low.text

    monkeypatch.setenv("TTS_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "gem_123")
    res_gem = client.get("/elevenlabs/credits?estimated=50")
    assert res_gem.status_code == 200
    assert "TTS Aktif:" in res_gem.text
    assert "API Key Siap" in res_gem.text


def test_delete_product_endpoint(client, monkeypatch, tmp_path):
    import config

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")

    prod_id = services.add_manual_product({"name": "Produk Hapus"}, [])
    img_dir = config.IMAGES_DIR / str(prod_id)
    img_dir.mkdir(parents=True)
    (img_dir / "01.jpg").write_bytes(b"img")

    res = client.post(f"/products/{prod_id}/delete", follow_redirects=False)
    assert res.status_code == 303
    assert res.headers["location"] == "/products"
    assert services.get_product(prod_id) is None
    assert not img_dir.exists()

    res_404 = client.post(f"/products/{prod_id}/delete", follow_redirects=False)
    assert res_404.status_code == 404


def test_ai_status_endpoint(client, monkeypatch):
    import generator

    monkeypatch.setattr(
        generator,
        "check_ai_model_health",
        lambda timeout_seconds=12.0: {"ok": True, "model": "test-model", "latency_ms": 120, "reply": "OK"},
    )
    res_ok = client.get("/ai/status")
    assert res_ok.status_code == 200
    assert "test-model" in res_ok.text
    assert "120 ms" in res_ok.text

    monkeypatch.setattr(
        generator,
        "check_ai_model_health",
        lambda timeout_seconds=12.0: {"ok": False, "model": "test-model", "latency_ms": 12000, "error": "Timeout"},
    )
    res_err = client.get("/ai/status")
    assert res_err.status_code == 200
    assert "bermasalah" in res_err.text
    assert "Timeout" in res_err.text


def test_jobs_list_stop_and_delete(client):
    from db import db_session
    import jobs

    with db_session() as conn:
        cur = conn.execute(
            "INSERT INTO jobs (kind, product_id, payload, status, created_at) VALUES (?, ?, ?, ?, ?)",
            ("generate", None, "{}", "running", "2026-12-01T00:00:00+00:00"),
        )
        job_id = int(cur.lastrowid)

    page = client.get("/jobs")
    assert page.status_code == 200
    assert f"#{job_id}" in page.text
    assert "running" in page.text

    stop_res = client.post(f"/jobs/{job_id}/stop", follow_redirects=False)
    assert stop_res.status_code == 303
    assert jobs.get(job_id)["status"] == "stopped"

    del_res = client.post(f"/jobs/{job_id}/delete", follow_redirects=False)
    assert del_res.status_code == 303
    assert jobs.get(job_id) is None


def test_ai_health_page(client):
    res = client.get("/ai-health")
    assert res.status_code == 200
    assert "Cek Kesehatan Model AI" in res.text
    assert "/ai/status" in res.text


def test_prompt_view_tojson_without_sound_effects(client):
    from db import db_session
    import json

    prod_id = services.add_manual_product({"name": "Produk Tanpa SFX"}, [])
    plan = {
        "hook": "Hook singkat",
        "caption_hook": "Caption hook",
        "caption": "Caption utama",
        "cta": "Klik keranjang kuning",
        "hashtags": ["#fyp"],
        "scenes": [
            {
                "scene_no": 1,
                "story_stage": "hook",
                "duration_sec": 6,
                "visual_type": "ai_video",
                "flow_prompt": {"subject": "Botol", "action": "Static"},
            }
        ],
    }
    with db_session() as conn:
        conn.execute(
            "INSERT INTO video_prompts (product_id, version, style, duration, plan_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (prod_id, 1, "santai", 6, json.dumps(plan), "2026-12-01T00:00:00+00:00"),
        )

    res = client.get(f"/products/{prod_id}/prompts/1")
    assert res.status_code == 200
    assert "Copy Semua Format JSON" in res.text


def test_mass_schedule_empty_slots_shows_clear_error(client):
    res = client.post(
        "/schedules/mass-create",
        data={"product_ids": ["6"], "post_mode": "schedule", "slots_6": ""},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert "Jam%20tayang%20belum%20diisi" in res.headers["location"]


def test_web_set_primary_and_update_scene_reference(client, tmp_path, monkeypatch):
    from db import db_session

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    img1 = tmp_path / "src1.jpg"
    img2 = tmp_path / "src2.jpg"
    img1.write_bytes(b"ONE")
    img2.write_bytes(b"TWO")

    prod_id = services.add_manual_product({"name": "Blouse Web"}, [img1, img2])
    prod = services.get_product(prod_id)
    f1 = Path(prod["images"][0]["local_path"]).name
    f2 = Path(prod["images"][1]["local_path"]).name

    res_pri = client.post(
        f"/products/{prod_id}/images/set-primary",
        data={"filename": f2},
        follow_redirects=False,
    )
    assert res_pri.status_code == 303
    assert "primary_updated=1" in res_pri.headers["location"]
    assert (config.IMAGES_DIR / str(prod_id) / f1).read_bytes() == b"TWO"

    res_detail = client.get(f"/products/{prod_id}?primary_updated=1")
    assert res_detail.status_code == 200
    assert "Foto utama berhasil diperbarui." in res_detail.text
    assert f"/images/{prod_id}/{f1}?v=" in res_detail.text

    res_img = client.get(f"/images/{prod_id}/{f1}")
    assert res_img.status_code == 200
    assert res_img.headers.get("cache-control") == "no-store"

    plan = {
        "video_title": "Web Ref",
        "total_duration_sec": 6,
        "caption_hook": "Hook",
        "caption": "Cap",
        "cta": "klik keranjang kuning",
        "disclosure": "AI",
        "claims_used": [],
        "scenes": [{"scene_no": 1, "duration_sec": 6, "visual_type": "product_photo", "reference_image": f1, "flow_prompt": {"subject": "Blouse"}}],
    }
    with db_session() as conn:
        conn.execute(
            "INSERT INTO video_prompts (product_id, version, style, duration, plan_json, created_at) VALUES (?, 1, 'storytelling', 6, ?, now())",
            (prod_id, json.dumps(plan)),
        )

    res_ref = client.post(
        f"/products/{prod_id}/prompts/1/scenes/1/reference",
        data={"reference_image": f2},
        follow_redirects=False,
    )
    assert res_ref.status_code == 303
    pr = services.get_prompt(prod_id, 1)
    assert pr["plan"]["scenes"][0]["reference_image"] == f2


def test_schedule_batch_status_triggers_hx_refresh_when_done(client, monkeypatch):
    import jobs as jobs_mod

    monkeypatch.setattr(jobs_mod, "get", lambda jid: {"id": jid, "status": "running"})
    res_run = client.get("/schedules/batch-status/99")
    assert res_run.status_code == 200
    assert "HX-Refresh" not in res_run.headers

    monkeypatch.setattr(jobs_mod, "get", lambda jid: {"id": jid, "status": "done"})
    res_done = client.get("/schedules/batch-status/99")
    assert res_done.status_code == 200
    assert res_done.headers.get("HX-Refresh") == "true"


def test_reschedule_and_bulk_delete_endpoints(client, tmp_path):
    from db import db_session

    vid = tmp_path / "final.mp4"
    vid.write_bytes(b"video")
    prod_id = services.add_manual_product({"name": "Reschedule Prod"}, [])
    with db_session() as conn:
        c1 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, result_message, created_at)
            VALUES (?, 'b1', 1, '2030-01-01 10:00', 'cap1', ?, 'schedule', 'failed', 'err', '2026-12-01T00:00:00')
            """,
            (prod_id, str(vid)),
        )
        p1 = int(c1.lastrowid)
        c2 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
            VALUES (?, 'b1', 2, '2030-01-01 12:00', 'cap2', ?, 'schedule', 'scheduled', '2026-12-01T00:00:00')
            """,
            (prod_id, str(vid)),
        )
        p2 = int(c2.lastrowid)

    res_re = client.post(
        f"/schedules/{p1}/reschedule",
        data={"scheduled_time": "2030-01-02T15:30"},
    )
    assert res_re.status_code == 200
    assert "2030-01-02 15:30" in res_re.text
    updated = services.get_scheduled_post(p1)
    assert updated["status"] == "scheduled"
    assert updated["scheduled_time"] == "2030-01-02 15:30"

    res_del = client.post(
        "/schedules/bulk-delete",
        data={"post_ids": [str(p1), str(p2)]},
        follow_redirects=False,
    )
    assert res_del.status_code == 303
    assert services.get_scheduled_post(p1) is None
    assert services.get_scheduled_post(p2) is None


def test_web_remove_image_background(client, tmp_path, monkeypatch):
    import io
    import sys
    import types
    from PIL import Image

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")

    src = tmp_path / "poster.jpg"
    Image.new("RGB", (20, 20), (120, 10, 10)).save(src, format="JPEG")

    prod_id = services.add_manual_product({"name": "Parfum Poster"}, [src])
    prod = services.get_product(prod_id)
    fname = Path(prod["images"][0]["local_path"]).name

    ref_cache = config.VIDEOS_DIR / str(prod_id) / "_ref_cache"
    ref_cache.mkdir(parents=True)
    (ref_cache / "stale.jpg").write_bytes(b"old")

    # Mock rembg.remove returning an RGBA PNG with transparent corner and red center
    rgba = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
    rgba.putpixel((10, 10), (200, 30, 30, 255))
    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    fake_rembg = types.SimpleNamespace(remove=lambda _b: buf.getvalue())
    monkeypatch.setitem(sys.modules, "rembg", fake_rembg)

    res = client.post(
        f"/products/{prod_id}/images/remove-bg",
        data={"filename": fname},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert "bg_removed=1" in res.headers["location"]
    assert not ref_cache.exists()

    out_img = Image.open(config.IMAGES_DIR / str(prod_id) / fname)
    # Corner (transparent in cutout) composited onto pure white
    r, g, b = out_img.getpixel((0, 0))
    assert r > 245 and g > 245 and b > 245

    res_bad = client.post(
        f"/products/{prod_id}/images/remove-bg",
        data={"filename": "../evil.jpg"},
        follow_redirects=False,
    )
    assert res_bad.status_code == 400


def test_trigger_render_flow_forwards_force_flag(client, monkeypatch):
    import jobs

    captured = {}

    def fake_submit(kind, fn, payload):
        captured["kind"] = kind
        captured["payload"] = payload
        return 99

    monkeypatch.setattr(jobs, "submit", fake_submit)
    monkeypatch.setattr(jobs, "get", lambda jid: {"id": jid, "kind": "render-flow", "status": "queued", "message": ""})

    res = client.post(
        "/products/4/prompts/2/render-flow",
        data={"model": "omni-flash", "force": "true"},
    )
    assert res.status_code == 200
    assert captured["kind"] == "render-flow"
    assert captured["payload"]["force"] is True


def test_schedules_page_thumbnail_and_check_controls(client, tmp_path, monkeypatch):
    from db import db_session

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    img = tmp_path / "thumb.jpg"
    img.write_bytes(b"IMGDATA")
    prod_id = services.add_manual_product({"name": "Kaos Preview"}, [img])
    prod = services.get_product(prod_id)
    fname = Path(prod["images"][0]["local_path"]).name

    vid = tmp_path / "final.mp4"
    vid.write_bytes(b"video")
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
            VALUES (?, 'b_thumb', 1, '2030-01-01 10:00', 'cap', ?, 'schedule', 'scheduled', '2026-12-01T00:00:00')
            """,
            (prod_id, str(vid)),
        )

    res = client.get("/schedules")
    assert res.status_code == 200
    assert f"/images/{prod_id}/{fname}" in res.text
    assert 'name="post_ids"' in res.text
    assert "Reschedule Semua Gagal" not in res.text


def test_reschedule_all_failed_endpoint(client, tmp_path):
    from db import db_session

    vid = tmp_path / "final.mp4"
    vid.write_bytes(b"video")
    prod_id = services.add_manual_product({"name": "Reschedule All Prod"}, [])
    with db_session() as conn:
        c1 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, result_message, created_at)
            VALUES (?, 'b_fail', 1, '2026-12-01 08:00', 'cap1', ?, 'schedule', 'failed', 'timeout', '2026-12-01T00:00:00')
            """,
            (prod_id, str(vid)),
        )
        f1 = int(c1.lastrowid)
        c2 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, result_message, created_at)
            VALUES (?, 'b_fail', 2, '2026-12-01 09:00', 'cap2', ?, 'schedule', 'failed', 'err', '2026-12-01T00:00:00')
            """,
            (prod_id, str(vid)),
        )
        f2 = int(c2.lastrowid)
        c3 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
            VALUES (?, 'b_ok', 1, '2030-01-05 12:00', 'cap3', ?, 'schedule', 'scheduled', '2026-12-01T00:00:00')
            """,
            (prod_id, str(vid)),
        )
        s1 = int(c3.lastrowid)

    page = client.get("/schedules")
    assert page.status_code == 200
    assert "Reschedule Semua Gagal (2)" in page.text
    assert "Coba Lagi Semua Gagal (2)" in page.text

    import jobs as jobs_mod
    submitted = {}

    def fake_submit(kind, fn, payload):
        submitted["kind"] = kind
        submitted["fn"] = fn
        return 77

    orig_submit = jobs_mod.submit
    jobs_mod.submit = fake_submit
    try:
        res_retry = client.post("/schedules/execute-failed")
        assert res_retry.status_code == 200
        assert submitted["kind"] == "tiktok-post-batch"
        assert submitted["fn"] is services.execute_all_failed_schedules
        assert "/schedules/batch-status/77" in res_retry.text
    finally:
        jobs_mod.submit = orig_submit

    res = client.post(
        "/schedules/reschedule-failed",
        data={"start_time": "2030-02-01T10:00", "interval_minutes": "45"},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert res.headers["location"] == "/schedules?rescheduled=2"

    p_f1 = services.get_scheduled_post(f1)
    p_f2 = services.get_scheduled_post(f2)
    p_s1 = services.get_scheduled_post(s1)
    assert p_f1["status"] == "scheduled"
    assert p_f1["scheduled_time"] == "2030-02-01 10:00"
    assert p_f1["result_message"] is None
    assert p_f2["status"] == "scheduled"
    assert p_f2["scheduled_time"] == "2030-02-01 10:45"
    assert p_f2["result_message"] is None
    assert p_s1["status"] == "scheduled"
    assert p_s1["scheduled_time"] == "2030-01-05 12:00"

    after = client.get("/schedules?rescheduled=2")
    assert after.status_code == 200
    assert "2 jadwal gagal" in after.text
    assert "Reschedule Semua Gagal" not in after.text

    bad = client.post(
        "/schedules/reschedule-failed",
        data={"start_time": "invalid-date", "interval_minutes": "60"},
        follow_redirects=False,
    )
    assert bad.status_code == 303
    assert "/schedules?error=" in bad.headers["location"]


def test_rolling_schedule_endpoint_interleaves_products(client, monkeypatch, tmp_path):
    import config
    import tiktok_uploader

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    monkeypatch.setattr(
        tiktok_uploader,
        "create_video_variation",
        lambda inp, out, idx: __import__("shutil").copy2(inp, out) or out,
    )

    p1 = services.add_manual_product({"name": "Produk A"}, [])
    p2 = services.add_manual_product({"name": "Produk B"}, [])
    for pid in (p1, p2):
        vdir = config.VIDEOS_DIR / str(pid) / "v1"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "final.mp4").write_bytes(b"video")

    res = client.post(
        "/schedules/rolling-create",
        data={
            "product_ids": [str(p1), str(p2)],
            "slots_per_product": "2",
            "rolling_start": "2035-01-01T08:00",
            "rolling_interval_hours": "4",
            "post_mode": "schedule",
        },
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert res.headers["location"] == "/schedules?created=4"

    posts = sorted(services.list_scheduled_posts(), key=lambda r: r["scheduled_time"])
    assert [(p["product_id"], p["scheduled_time"]) for p in posts] == [
        (p1, "2035-01-01 08:00"),
        (p2, "2035-01-01 12:00"),
        (p1, "2035-01-01 16:00"),
        (p2, "2035-01-01 20:00"),
    ]


def test_add_product_dialog_present_on_home_and_new_route(client):
    home = client.get("/products")
    assert home.status_code == 200
    assert 'id="add-product-dialog"' in home.text
    assert "openAddProductDialog()" in home.text

    new_page = client.get("/products/new")
    assert new_page.status_code == 200
    assert 'id="add-product-dialog"' not in new_page.text
    assert 'id="tab-manual-btn"' in new_page.text


def test_rolling_schedule_auto_match_videos_3_plus_2(client, tmp_path, monkeypatch):
    import config
    import services

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    p_a = services.add_manual_product({"name": "Produk A"}, [])
    p_b = services.add_manual_product({"name": "Produk B"}, [])

    for ver in (1, 2, 3):
        vdir = config.VIDEOS_DIR / str(p_a) / f"v{ver}"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "final.mp4").write_bytes(f"a-{ver}".encode())
    for ver in (1, 2):
        vdir = config.VIDEOS_DIR / str(p_b) / f"v{ver}"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "final.mp4").write_bytes(f"b-{ver}".encode())

    res = client.post(
        "/schedules/rolling-create",
        data={
            "product_ids": [str(p_a), str(p_b)],
            "slots_per_product": "1",
            "auto_match_videos": "1",
            "rolling_start": "2035-02-01T08:00",
            "rolling_interval_hours": "4",
            "post_mode": "schedule",
        },
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert res.headers["location"] == "/schedules?created=5"

    posts = sorted(services.list_scheduled_posts(), key=lambda r: r["scheduled_time"])
    assert [(p["product_id"], p["video_path"].split("/")[-2]) for p in posts] == [
        (p_a, "v1"),
        (p_b, "v1"),
        (p_a, "v2"),
        (p_b, "v2"),
        (p_a, "v3"),
    ]


def test_schedule_inline_update_and_recover_stale(client, tmp_path, monkeypatch):
    import config
    import db
    import services

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    pid = services.add_manual_product({"name": "Produk UI Edit"}, [])
    for ver in (1, 2):
        vdir = config.VIDEOS_DIR / str(pid) / f"v{ver}"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "final.mp4").write_bytes(f"v{ver}".encode())

    b = services.create_schedule_batch(pid, slot_count=1, start_time="2035-03-01 09:00")
    post_id = b["slots"][0]["id"]

    with db.db_session() as conn:
        conn.execute("UPDATE scheduled_posts SET status = 'uploading' WHERE id = ?", (post_id,))

    rec = client.post("/schedules/recover-stale", follow_redirects=False)
    assert rec.status_code == 303
    assert rec.headers["location"] == "/schedules?recovered=1"

    v2_path = str(config.VIDEOS_DIR / str(pid) / "v2" / "final.mp4")
    upd = client.post(
        f"/schedules/{post_id}/update",
        data={
            "scheduled_time": "2035-03-02T20:15",
            "caption": "Caption baru via HTMX",
            "video_path": v2_path,
        },
    )
    assert upd.status_code == 200
    assert "2035-03-02 20:15" in upd.text
    assert "Caption baru via HTMX" in upd.text


def test_ai_health_page_shows_agy_config(client, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "agy")
    monkeypatch.setenv("AGY_BIN", "agy")
    monkeypatch.setenv("AGY_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("AGY_EFFORT", "medium")

    res = client.get("/ai-health")
    assert res.status_code == 200
    assert "Antigravity CLI (agy)" in res.text
    assert "gemini-4-hydrogen" in res.text
    assert "effort: medium" in res.text
    assert "CLAUDE_MODEL" not in res.text


def test_schedules_auto_pipeline_endpoint_and_status(client, monkeypatch):
    import jobs
    import services

    pid = services.add_manual_product({"name": "Produk Pipeline"}, [])
    submitted = {}

    def fake_submit(kind, fn, payload):
        submitted["kind"] = kind
        submitted["fn"] = fn
        submitted["payload"] = payload
        return 88

    monkeypatch.setattr(jobs, "submit", fake_submit)
    res = client.post(
        "/schedules/auto-pipeline",
        data={
            "product_ids": [str(pid)],
            "slots_per_product": "3",
            "pipeline_style": "santai",
            "pipeline_duration": "24",
            "pipeline_voiceover": "1",
            "pipeline_flow_model": "omni-flash",
            "pipeline_schedule_mode": "rolling",
        },
    )
    assert res.status_code == 200
    assert submitted["kind"] == "auto-schedule-pipeline"
    assert submitted["fn"] is services.auto_prepare_and_schedule
    assert submitted["payload"]["slots_per_product"] == 3
    assert "/schedules/pipeline-status/88" in res.text

    monkeypatch.setattr(
        jobs,
        "get",
        lambda jid: {
            "id": jid,
            "status": "done",
            "result": {
                "total_products": 1,
                "succeeded_products": 1,
                "failed_products": [],
                "generated_prompts": 2,
                "rendered_videos": 2,
                "total_slots": 3,
            },
        },
    )
    st = client.get("/schedules/pipeline-status/88")
    assert st.status_code == 200
    assert "1/1 produk" in st.text
    assert "2 prompt baru" in st.text
    assert st.headers.get("hx-refresh") == "true"


def test_schedules_redesign_auto_recommend_and_conflict_check(client, tmp_path, monkeypatch):
    from datetime import datetime
    import config

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    p_a = services.add_manual_product({"name": "Produk Alpha"}, [])
    p_b = services.add_manual_product({"name": "Produk Beta"}, [])
    p_empty = services.add_manual_product({"name": "Produk Tanpa Video"}, [])

    for pid in (p_a, p_b):
        vdir = config.VIDEOS_DIR / str(pid) / "v1"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "final.mp4").write_bytes(b"video")

    # 1. GET /schedules: default tidak auto-centang, ada toggle Pilih semua, dan produk tanpa video pakai checkbox manual
    page = client.get("/schedules")
    assert page.status_code == 200
    assert "1. Pilih video" in page.text
    assert "2. Cek jam" in page.text
    assert 'id="ready-videos-master"' in page.text
    assert "1 produk belum punya video" in page.text
    assert "Buat video otomatis" in page.text
    assert "Pilih video terlebih dahulu" in page.text
    assert 'class="no-video-cb"' in page.text
    assert f'<input type="hidden" name="product_ids" value="{p_empty}">' not in page.text

    # Tanpa memilih produk tanpa video, auto-pipeline harus menolak
    empty_auto = client.post("/schedules/auto-pipeline", data={})
    assert empty_auto.status_code == 200
    assert "Pilih minimal 1 produk" in empty_auto.text

    # 2. Aturan rekomendasi: selang-seling, buang jam lewat, jeda 60 menit
    now_fixed = datetime(2030, 5, 1, 13, 0)
    recs = services.build_schedule_recommendations(
        selected_videos=[
            {"product_id": p_a, "product_name": "Produk Alpha", "version": 1, "video_path": str(config.VIDEOS_DIR / str(p_a) / "v1" / "final.mp4")},
            {"product_id": p_b, "product_name": "Produk Beta", "version": 1, "video_path": str(config.VIDEOS_DIR / str(p_b) / "v1" / "final.mp4")},
        ],
        spread_days=1,
        min_gap_minutes=60,
        now_wib=now_fixed,
    )
    assert len(recs) == 2
    assert recs[0]["time"] == "18:00"  # 12:00 sudah lewat
    assert recs[1]["time"] == "19:30"

    # 3. Validasi bentrok manual lewat POST /schedules/recommend-slots
    conflict_res = client.post(
        "/schedules/recommend-slots",
        data={
            "recalc_mode": "validate",
            "min_gap_minutes": "60",
            "video_keys": [f"{p_a}:1", f"{p_b}:1"],
            "slot_key": [f"{p_a}:1", f"{p_b}:1"],
            "slot_date": ["2030-05-02", "2030-05-02"],
            "slot_time": ["18:00", "18:30"],  # jeda hanya 30 menit -> bentrok!
        },
    )
    assert conflict_res.status_code == 200
    assert "Jeda &lt; 60 menit" in conflict_res.text
    assert "disabled" in conflict_res.text

    # 4. Simpan slot valid lewat POST /schedules/create-from-slots
    save_res = client.post(
        "/schedules/create-from-slots",
        data={
            "min_gap_minutes": "60",
            "post_mode": "schedule",
            "slot_key": [f"{p_a}:1", f"{p_b}:1"],
            "slot_date": ["2030-05-02", "2030-05-02"],
            "slot_time": ["18:00", "19:30"],
        },
        follow_redirects=False,
    )
    assert save_res.status_code == 303
    assert save_res.headers["location"] == "/schedules?created=2"


def test_phase4_sync_views_chart_and_phase5_data_driven_recommendations(client, tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import config
    import db
    import tiktok_uploader

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    pid = services.add_manual_product({"name": "Produk Data"}, [])
    vdir = config.VIDEOS_DIR / str(pid) / "v1"
    vdir.mkdir(parents=True, exist_ok=True)
    vfile = vdir / "final.mp4"
    vfile.write_bytes(b"v1")

    today_str = datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%Y-%m-%d")
    with db.db_session() as conn:
        c1 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
            VALUES (?, 'bsync', 1, ?, 'Caption sinkron views', ?, 'schedule', 'posted', '2026-01-01T00:00:00')
            """,
            (pid, f"{today_str} 18:00", str(vfile)),
        )
        p_sync = int(c1.lastrowid)

    monkeypatch.setattr(
        tiktok_uploader,
        "fetch_tiktok_studio_posts",
        lambda limit=50: [
            {"tiktok_video_id": "999111", "caption": "Caption sinkron views", "status": "posted", "views": 2400}
        ],
    )
    sync_res = services.sync_tiktok_views()
    assert sync_res["synced"] == 1

    dash = client.get("/")
    assert dash.status_code == 200
    assert "Views 7 hari terakhir" in dash.text
    assert "2,400" in dash.text

    # Phase 5: >= 20 video posted dengan views mengurutkan jam berdasarkan median views
    with db.db_session() as conn:
        for i in range(10):
            c_hi = conn.execute(
                """
                INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
                VALUES (?, 'bp5', ?, '2026-01-01 21:00', ?, ?, 'schedule', 'posted', '2026-01-01T00:00:00')
                """,
                (pid, i + 1, f"hi {i}", str(vfile)),
            )
            conn.execute("INSERT INTO post_metrics (post_id, views, fetched_at) VALUES (?, ?, '2026-01-02')", (int(c_hi.lastrowid), 5000 + i * 10))

            c_lo = conn.execute(
                """
                INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
                VALUES (?, 'bp5', ?, '2026-01-01 12:00', ?, ?, 'schedule', 'posted', '2026-01-01T00:00:00')
                """,
                (pid, i + 11, f"lo {i}", str(vfile)),
            )
            conn.execute("INSERT INTO post_metrics (post_id, views, fetched_at) VALUES (?, ?, '2026-01-02')", (int(c_lo.lastrowid), 300 + i * 5))

    recs = services.build_schedule_recommendations(
        selected_videos=[{"product_id": pid, "product_name": "Produk Data", "version": 1, "video_path": str(vfile)}],
        spread_days=1,
        now_wib=datetime(2030, 6, 1, 8, 0),
    )
    assert recs[0]["time"] == "21:00"
    assert "Median" in recs[0]["reason"]
