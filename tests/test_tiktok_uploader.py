from __future__ import annotations

import json

import pytest

import config
import db
import services
import tiktok_uploader
from models import UploadError, ValidationError


@pytest.fixture
def test_db_path(tmp_path):
    p = tmp_path / "test_sched.db"
    db.init_db(p)
    return p


def test_check_login_status_missing(tmp_path):
    fake = tmp_path / "missing.json"
    res = tiktok_uploader.check_tiktok_login_status(fake)
    assert res["logged_in"] is False
    assert res["cookies_count"] == 0


def test_check_login_status_with_session(tmp_path):
    fake = tmp_path / "sess.json"
    fake.write_text(
        json.dumps({"cookies": [{"name": "sessionid", "value": "x"}, {"name": "tt_csrf", "value": "y"}]}),
        encoding="utf-8",
    )
    res = tiktok_uploader.check_tiktok_login_status(fake)
    assert res["logged_in"] is True
    assert res["cookies_count"] == 2
    assert res["has_session_id"] is True


def test_check_login_status_without_session_cookie(tmp_path):
    fake = tmp_path / "sess2.json"
    fake.write_text(json.dumps({"cookies": [{"name": "other", "value": "y"}]}), encoding="utf-8")
    res = tiktok_uploader.check_tiktok_login_status(fake)
    assert res["logged_in"] is False


def test_add_manual_product_stores_tiktok_fields(test_db_path):
    pid = services.add_manual_product(
        {"name": "Serum Test", "tiktok_product_id": "1737767276926698984", "tiktok_link_title": "Serum Test"},
        [],
        db_path=test_db_path,
    )
    prod = services.get_product(pid, db_path=test_db_path)
    assert prod["tiktok_product_id"] == "1737767276926698984"
    assert prod["tiktok_link_title"] == "Serum Test"


def test_update_product_tiktok_info(test_db_path):
    pid = services.add_manual_product({"name": "Barang A"}, [], db_path=test_db_path)
    services.update_product_tiktok_info(pid, "999888", "Judul Pendek", db_path=test_db_path)
    prod = services.get_product(pid, db_path=test_db_path)
    assert prod["tiktok_product_id"] == "999888"
    assert prod["tiktok_link_title"] == "Judul Pendek"


def _make_video(tmp_path, version):
    vdir = config.VIDEOS_DIR / "1" / f"v{version}"
    vdir.mkdir(parents=True, exist_ok=True)
    f = vdir / "final.mp4"
    f.write_bytes(b"\x00" * 32)
    return f


def test_create_schedule_batch_requires_tiktok_id(test_db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    pid = services.add_manual_product({"name": "Tanpa ID"}, [], db_path=test_db_path)
    # produk id is 1 in fresh db
    _make_video(tmp_path, 1)
    with pytest.raises(ValidationError):
        services.create_schedule_batch(product_id=pid, slot_count=2, db_path=test_db_path)


def test_create_schedule_batch_requires_video(test_db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    pid = services.add_manual_product(
        {"name": "Ada ID", "tiktok_product_id": "123"}, [], db_path=test_db_path
    )
    with pytest.raises(ValidationError):
        services.create_schedule_batch(product_id=pid, slot_count=2, db_path=test_db_path)


def test_create_schedule_batch_creates_slots(test_db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    # avoid real ffmpeg
    monkeypatch.setattr(
        tiktok_uploader,
        "create_video_variation",
        lambda inp, out, idx: __import__("shutil").copy2(inp, out) or out,
    )
    pid = services.add_manual_product(
        {"name": "Produk Jadwal", "tiktok_product_id": "1737767276926698984"},
        [],
        db_path=test_db_path,
    )
    _make_video(tmp_path, 1)

    res = services.create_schedule_batch(
        product_id=pid,
        slot_count=3,
        start_time="2030-01-01 10:00",
        interval_hours=4,
        db_path=test_db_path,
    )
    assert res["slot_count"] == 3
    assert res["tiktok_product_id"] == "1737767276926698984"
    posts = services.list_scheduled_posts(product_id=pid, db_path=test_db_path)
    assert len(posts) == 3
    assert all(p["status"] == "pending" for p in posts)
    assert [p["scheduled_time"] for p in posts] == [
        "2030-01-01 10:00",
        "2030-01-01 14:00",
        "2030-01-01 18:00",
    ]


def test_execute_scheduled_post_fails_without_session(test_db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    monkeypatch.setattr(tiktok_uploader, "SESSION_FILE", tmp_path / "no_session.json")
    monkeypatch.setattr(
        tiktok_uploader,
        "create_video_variation",
        lambda inp, out, idx: __import__("shutil").copy2(inp, out) or out,
    )
    pid = services.add_manual_product(
        {"name": "Post Fail", "tiktok_product_id": "555"}, [], db_path=test_db_path
    )
    _make_video(tmp_path, 1)
    services.create_schedule_batch(product_id=pid, slot_count=2, start_time="2030-01-01 10:00", db_path=test_db_path)
    posts = services.list_scheduled_posts(product_id=pid, db_path=test_db_path)
    with pytest.raises(UploadError):
        services.execute_scheduled_post(posts[0]["id"], db_path=test_db_path)
    updated = services.get_scheduled_post(posts[0]["id"], db_path=test_db_path)
    assert updated["status"] == "failed"
