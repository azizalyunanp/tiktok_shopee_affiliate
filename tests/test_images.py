from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
import httpx
import pytest
from images import download_images


def test_download_images_mocked(tmp_path, monkeypatch):
    monkeypatch.setattr("config.IMAGES_DIR", tmp_path / "images")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        if "fail" in str(request.url):
            return httpx.Response(500, request=request)
        return httpx.Response(200, content=b"fake-image-bytes", request=request)

    transport = httpx.MockTransport(mock_handler)
    with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
        urls = [
            "https://down-id.img.susercontent.com/file/img1",
            "https://down-id.img.susercontent.com/file/img_fail",
            "https://down-id.img.susercontent.com/file/img2",
        ]
        paths = download_images(product_id=99, urls=urls, limit=6)
        assert len(paths) == 2
        assert paths[0].name == "01.jpg"
        assert paths[1].name == "02.jpg"
        assert paths[0].read_bytes() == b"fake-image-bytes"
