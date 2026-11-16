from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest

import kalodata


def test_format_revenue():
    assert "M" in kalodata.format_revenue(10_500_000_000, region="ID")
    assert "Jt" in kalodata.format_revenue(5_200_000, region="ID")
    assert "$1.5M" == kalodata.format_revenue(1_500_000, region="US")
    assert "-" == kalodata.format_revenue(None)


def test_is_kalodata_configured(monkeypatch):
    monkeypatch.setenv("KALODATA_API_KEY", "test-key-123")
    assert kalodata.is_kalodata_configured() is True

    monkeypatch.setenv("KALODATA_API_KEY", "")
    with patch("pathlib.Path.exists", return_value=False):
        assert kalodata.is_kalodata_configured() is False


def test_fetch_trending_products_mocked(tmp_path, monkeypatch):
    test_db = tmp_path / "test_kalo_fetch.db"
    import db
    import config
    db.init_db(test_db)
    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setenv("KALODATA_API_KEY", "test-key-123")

    mock_resp = {
        "success": True,
        "data": [
            {
                "product_id": "1734952346944177689",
                "product_name": "POCO X8 Pro Series",
                "revenue": 19722514904.71,
                "sales_volumn": 2831,
                "unit_price": 6999000,
                "master_image_url": "https://p16-oec-sg.ibyteimg.com/test~tplv-resize.webp",
                "shop_name": "Xiaomi Official",
                "pri_cate_id": "Phones",
            }
        ],
    }

    with patch("kalodata._api_request", return_value=mock_resp["data"]):
        items, total, err = kalodata.fetch_trending_products(region="ID", refresh=True)
        assert err is None
        assert len(items) == 1
        assert total == 100
        assert items[0]["item_id"] == "1734952346944177689"
        assert items[0]["name"] == "POCO X8 Pro Series"
        assert items[0]["sold"] == 2831
        assert "Rp 19.7 M" in items[0]["trend_score"]
        assert items[0]["source"] == "kalodata"


def test_fetch_trending_insufficient_credits(tmp_path, monkeypatch):
    test_db = tmp_path / "test_kalo_insufficient.db"
    import db
    import config
    db.init_db(test_db)
    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setenv("KALODATA_API_KEY", "test-key-123")

    with patch("kalodata._api_request", side_effect=RuntimeError("Insufficient credit balance. Please recharge and try again.")):
        items, total, err = kalodata.fetch_trending_products(region="ID", refresh=True)
        assert len(items) == 0
        assert total == 0
        assert err is not None
        assert "Saldo kredit KaloData tidak mencukupi" in err


def test_import_kalodata_product_mocked(tmp_path, monkeypatch):
    monkeypatch.setenv("KALODATA_API_KEY", "test-key-123")
    test_db = tmp_path / "test_kalo.db"
    import db
    db.init_db(test_db)
    monkeypatch.setattr("config.IMAGES_DIR", tmp_path / "images")

    mock_insights = {
        "product_id": "12345",
        "region": "ID",
        "images": ["https://test.com/img1.jpg"],
        "pain_points": ["Kurang tahan lama"],
        "positive_points": ["Warna bagus"],
        "summary": "Ulasan pembeli positif.",
        "viral_videos": [{"title": "Review jujur!", "views": 100000, "revenue": 500000}],
        "detail": {
            "product_name": "Maybelline Lipstick Viral",
            "unit_price": 85000,
            "sales_volumn": 12000,
            "shop_name": "Maybelline Store",
            "product_description": "Lipstick tahan lama",
        },
    }

    with patch("kalodata.fetch_product_details_and_insights", return_value=mock_insights), \
         patch("kalodata.download_images", return_value=[]):
        prod_id = kalodata.import_kalodata_product(
            {"item_id": "12345", "name": "Maybelline Lipstick Viral"},
            db_path=test_db,
        )
        assert prod_id > 0

        # Verify DB content
        with db.db_session(test_db) as conn:
            row = conn.execute("SELECT * FROM products WHERE id = ?", (prod_id,)).fetchone()
            assert row["name"] == "Maybelline Lipstick Viral"
            assert "Kurang tahan lama" in row["description"]
            assert "Review jujur!" in row["description"]
            assert row["sold"] == 12000
