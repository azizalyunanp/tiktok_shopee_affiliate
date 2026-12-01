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


def test_tiktok_scrape_rejects_security_check(monkeypatch):
    import httpx
    import tiktok
    from models import ScrapeError

    class FakeResp:
        url = "https://shop-id.tokopedia.com/view/product/123456?og_info=%7B%22title%22%3A%22Tes%22%7D"
        text = "<html><head><title>Security Check</title></head><body>Verify</body></html>"

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **kw):
            return FakeResp()

    class FakePage:
        def add_init_script(self, *a, **kw):
            pass

        def goto(self, *a, **kw):
            pass

        def wait_for_timeout(self, *a, **kw):
            pass

        def title(self):
            return "Security Check"

    class FakeCtx:
        def new_page(self):
            return FakePage()

        def close(self):
            pass

    class FakePlaywright:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        class chromium:
            @staticmethod
            def launch_persistent_context(*a, **kw):
                return FakeCtx()

    monkeypatch.setattr(httpx, "Client", FakeClient)
    monkeypatch.setattr(tiktok, "sync_playwright", lambda: FakePlaywright())
    with pytest.raises(ScrapeError, match="Security Check"):
        tiktok.scrape_tiktok_product("https://vt.tokopedia.com/t/ZS9PECaoBnq8U-IPUVp/")

    with pytest.raises(ValueError):
        parse_shopee_url("https://shopee.co.id/category-not-product")
