from __future__ import annotations

import pytest
from scraper import parse_shopee_url


def test_parse_standard_shopee_url():
    url = "https://shopee.co.id/Kemeja-Pria-Lengan-Panjang-i.12345678.987654321"
    shop_id, item_id = parse_shopee_url(url)
    assert shop_id == "12345678"
    assert item_id == "987654321"


def test_parse_url_with_query_params():
    url = "https://shopee.co.id/product-title-i.112233.445566?sp_atk=abc-123&xptdk=def-456"
    shop_id, item_id = parse_shopee_url(url)
    assert shop_id == "112233"
    assert item_id == "445566"


def test_parse_product_slash_format():
    url = "https://shopee.co.id/product/998877/11223344"
    shop_id, item_id = parse_shopee_url(url)
    assert shop_id == "998877"
    assert item_id == "11223344"


def test_parse_invalid_url_raises_value_error():
    with pytest.raises(ValueError):
        parse_shopee_url("https://google.com/search?q=shopee")

    with pytest.raises(ValueError):
        parse_shopee_url("https://shopee.co.id/category-not-product")
