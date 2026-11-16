from __future__ import annotations

import json
from pathlib import Path
from scraper import _extract_from_payload


def test_extract_from_shopee_payload():
    fixture_path = Path(__file__).parent / "fixtures" / "shopee_payload.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))

    prod = _extract_from_payload(payload)
    assert prod.name == "Kemeja Pria Polos Formal Lengan Panjang Cotton Pique"
    assert prod.price == 145000
    assert prod.price_before == 220000
    assert prod.sold == 5420
    assert prod.rating == 4.88
    assert prod.rating_count == 1250
    assert prod.shop_name == "Kemeja Official Store"
    assert len(prod.image_urls) == 2
    assert prod.image_urls[0] == "https://down-id.img.susercontent.com/file/id-11134207-7ras9-m4kabc1234"
