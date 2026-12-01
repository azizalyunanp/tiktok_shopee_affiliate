from __future__ import annotations

import json
from pathlib import Path
import pytest
from db import init_db, get_connection
import services


@pytest.fixture
def test_db_path(tmp_path):
    db_file = tmp_path / "test.db"
    init_db(db_file)
    return db_file


def test_add_manual_and_get_product(test_db_path, tmp_path):
    img_file = tmp_path / "sample.jpg"
    img_file.write_bytes(b"fake image data")

    prod_id = services.add_manual_product(
        data={
            "name": "Serum Wajah Glowing",
            "price": 85000,
            "price_before": 120000,
            "sold": 1500,
            "rating": 4.9,
            "rating_count": 850,
            "description": "Serum vitamin C untuk mencerahkan kulit.",
            "shop_name": "Beauty Official",
        },
        image_paths=[img_file],
        db_path=test_db_path,
    )
    assert prod_id > 0

    product = services.get_product(prod_id, db_path=test_db_path)
    assert product["name"] == "Serum Wajah Glowing"
    assert product["price"] == 85000
    assert product["status"] == "new"
    assert len(product["images"]) == 1
    assert product["images"][0]["position"] == 1


def test_list_products_and_filter(test_db_path):
    services.add_manual_product(
        {"name": "Sepatu Lari Sport", "price": 200000}, [], db_path=test_db_path
    )
    p2 = services.add_manual_product(
        {"name": "Kemeja Flanel Kotak", "price": 150000}, [], db_path=test_db_path
    )
    services.set_status(p2, "posted", db_path=test_db_path)

    all_prods = services.list_products(db_path=test_db_path)
    assert len(all_prods) == 2

    posted = services.list_products(status="posted", db_path=test_db_path)
    assert len(posted) == 1
    assert posted[0]["name"] == "Kemeja Flanel Kotak"

    searched = services.list_products(q="Sepatu", db_path=test_db_path)
    assert len(searched) == 1
    assert searched[0]["name"] == "Sepatu Lari Sport"


def test_set_affiliate(test_db_path):
    prod_id = services.add_manual_product(
        {"name": "Produk Affiliate", "price": 50000}, [], db_path=test_db_path
    )
    services.set_affiliate(prod_id, "https://shope.ee/test123", db_path=test_db_path)
    prod = services.get_product(prod_id, db_path=test_db_path)
    assert prod["affiliate_url"] == "https://shope.ee/test123"


def test_checklist_status_sync(test_db_path):
    prod_id = services.add_manual_product(
        {"name": "Barang Review", "price": 100000}, [], db_path=test_db_path
    )
    # 1. checklist clips & voiceover do not change status
    res = services.toggle_checklist(prod_id, "clips", True, db_path=test_db_path)
    assert res["status"] == "new"

    res = services.toggle_checklist(prod_id, "voiceover", True, db_path=test_db_path)
    assert res["status"] == "new"

    # 2. edited checked -> video_done
    res = services.toggle_checklist(prod_id, "edited", True, db_path=test_db_path)
    assert res["status"] == "video_done"

    # 3. uploaded checked -> posted
    res = services.toggle_checklist(prod_id, "uploaded", True, db_path=test_db_path)
    assert res["status"] == "posted"

    # 4. uploaded unchecked -> video_done (karena edited masih checked)
    res = services.toggle_checklist(prod_id, "uploaded", False, db_path=test_db_path)
    assert res["status"] == "video_done"

    # 5. edited unchecked -> prompted (or new if never prompted)
    res = services.toggle_checklist(prod_id, "edited", False, db_path=test_db_path)
    assert res["status"] in ("prompted", "new")


def test_export_prompt(test_db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(services.config, "EXPORTS_DIR", tmp_path / "exports")
    prod_id = services.add_manual_product(
        {"name": "Produk Export", "price": 100000}, [], db_path=test_db_path
    )

    plan = {
        "product_id": prod_id,
        "video_title": "Test Title",
        "aspect_ratio": "9:16",
        "total_duration_sec": 24,
        "hook": "Lihat produk ini!",
        "scenes": [],
        "voiceover_full": "VO test",
        "caption": "Cap test",
        "hashtags": ["#test"],
        "cta": "Beli sekarang",
        "disclosure": {"ai_generated": True, "affiliate": True},
        "claims_used": [],
    }

    # Insert prompt directly into db
    with services.get_connection(test_db_path) as conn:
        conn.execute(
            """
            INSERT INTO video_prompts (product_id, version, style, duration, model, plan_json, created_at)
            VALUES (?, 1, 'santai', 24, 'test-model', ?, now())
            """,
            (prod_id, json.dumps(plan)),
        )

    export_path = services.export_prompt(prod_id, version=1, db_path=test_db_path)
    assert export_path.exists()
    content = json.loads(export_path.read_text(encoding="utf-8"))
    assert content["video_title"] == "Test Title"

    all_export = services.export_all(db_path=test_db_path)
    assert all_export.exists()
    all_content = json.loads(all_export.read_text(encoding="utf-8"))
    assert len(all_content) == 1


def test_set_primary_image_and_update_scene_reference(tmp_path, monkeypatch, test_db_path):
    from pathlib import Path
    import config

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")

    img1 = tmp_path / "a.jpg"
    img2 = tmp_path / "b.jpg"
    img1.write_bytes(b"IMG_ONE")
    img2.write_bytes(b"IMG_TWO")

    prod_id = services.add_manual_product(
        {"name": "Blouse"}, [img1, img2], db_path=test_db_path
    )
    prod = services.get_product(prod_id, db_path=test_db_path)
    f1 = Path(prod["images"][0]["local_path"]).name
    f2 = Path(prod["images"][1]["local_path"]).name

    services.set_primary_image(prod_id, f2, db_path=test_db_path)
    assert (config.IMAGES_DIR / str(prod_id) / f1).read_bytes() == b"IMG_TWO"
    assert (config.IMAGES_DIR / str(prod_id) / f2).read_bytes() == b"IMG_ONE"

    plan = {
        "video_title": "Test",
        "total_duration_sec": 6,
        "caption_hook": "Hook",
        "caption": "Cap",
        "cta": "klik keranjang kuning",
        "disclosure": "AI",
        "claims_used": [],
        "scenes": [
            {"scene_no": 1, "duration_sec": 6, "visual_type": "product_photo", "reference_image": f1, "flow_prompt": {"subject": "Blouse"}}
        ],
    }
    with services.get_connection(test_db_path) as conn:
        conn.execute(
            "INSERT INTO video_prompts (product_id, version, style, duration, model, plan_json, created_at) VALUES (?, 1, 'storytelling', 6, 'm', ?, now())",
            (prod_id, json.dumps(plan)),
        )

    updated = services.update_scene_reference_image(prod_id, 1, 1, f2, db_path=test_db_path)
    assert updated["scenes"][0]["reference_image"] == f2
    assert updated["scenes"][0]["visual_type"] == "product_photo"

    updated_ai = services.update_scene_reference_image(prod_id, 1, 1, None, db_path=test_db_path)
    assert updated_ai["scenes"][0]["reference_image"] is None
    assert updated_ai["scenes"][0]["visual_type"] == "ai_clip"
