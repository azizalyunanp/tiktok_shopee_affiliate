from __future__ import annotations

import pytest
import db
import services
import tiktok


@pytest.fixture
def test_db_path(tmp_path):
    p = tmp_path / "test_tiktok.db"
    db.init_db(p)
    return p


def test_is_tiktok_url():
    assert tiktok.is_tiktok_url("https://vt.tiktok.com/ZS2xYqWp/") is True
    assert tiktok.is_tiktok_url("https://shop.tiktok.com/view/product/172948291") is True
    assert tiktok.is_tiktok_url("https://www.tiktok.com/view/product/172948291") is True
    assert tiktok.is_tiktok_url("https://shopee.co.id/product-i.123.456") is False
    assert tiktok.is_tiktok_url("https://google.com") is False


def test_parse_tiktok_url():
    short_code = tiktok.parse_tiktok_url("https://vt.tiktok.com/ZS2xYqWp/")
    assert short_code == "ZS2xYqWp"

    product_id = tiktok.parse_tiktok_url("https://shop.tiktok.com/view/product/172948291048")
    assert product_id == "172948291048"


def test_fetch_trending_products():
    items = tiktok.fetch_trending_products(region="ID", category="all")
    assert len(items) > 0
    item = items[0]
    assert "name" in item
    assert "category" in item
    assert "rank" in item
    assert "trend_score" in item
    assert "price" in item


def test_import_trending_product(test_db_path):
    item = {
        "item_id": "tt_viral_01",
        "name": "Lip Velvet Matte Tahan 16 Jam Viral TikTok",
        "category": "Beauty & Personal Care",
        "price": 59000,
        "sold": 18500,
        "rating": 4.9,
        "shop_name": "Official Beauty TikTok",
        "description": "Lip velvet viral dengan tekstur ringan dan transferproof.",
        "url": "https://shop.tiktok.com/view/product/tt_viral_01",
    }

    prod_id = tiktok.import_trending_product(item, db_path=test_db_path)
    assert prod_id > 0

    prod = services.get_product(prod_id, db_path=test_db_path)
    assert prod["name"] == "Lip Velvet Matte Tahan 16 Jam Viral TikTok"
    assert prod["source"] == "tiktok"
    assert prod["status"] == "new"
    assert prod["price"] == 59000


def test_fetch_trending_paged():
    items_p1, total = tiktok.fetch_trending_paged(category="Fragrance", page=1, per_page=10)
    assert total >= 20
    assert len(items_p1) == 10
    assert items_p1[0]["rank"] == 1
    assert items_p1[-1]["rank"] == 10

    items_p2, total2 = tiktok.fetch_trending_paged(category="Fragrance", page=2, per_page=10)
    assert total2 == total
    assert len(items_p2) == 10
    assert items_p2[0]["rank"] == 11
    assert items_p2[-1]["rank"] == 20


def test_has_tiktok_session(tmp_path):
    fake_session = tmp_path / "fake_session.json"
    assert not tiktok.has_tiktok_session(fake_session)

    fake_session.write_text('{"cookies": [{"name": "sid", "value": "123"}]}')
    assert tiktok.has_tiktok_session(fake_session)
