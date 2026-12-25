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


def test_create_schedule_batch_allows_missing_tiktok_id(test_db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    monkeypatch.setattr(
        tiktok_uploader,
        "create_video_variation",
        lambda inp, out, idx: __import__("shutil").copy2(inp, out) or out,
    )
    pid = services.add_manual_product({"name": "Setelan Anak Tanpa ID"}, [], db_path=test_db_path)
    _make_video(tmp_path, 1)
    res = services.create_schedule_batch(
        product_id=pid,
        slot_count=2,
        start_time="2030-01-01 10:00",
        db_path=test_db_path,
    )
    assert res["slot_count"] == 2
    posts = services.list_scheduled_posts(product_id=pid, db_path=test_db_path)
    assert len(posts) == 2
    assert posts[0]["tiktok_product_id"] is None


def test_build_showcase_search_query():
    assert tiktok_uploader._build_showcase_search_query("1738719561323480416", "Nama Produk") == "1738719561323480416"
    q = tiktok_uploader._build_showcase_search_query(None, "#1 PARFUM TERLARIS FYNE [ALPHA SERIES] Extrait 100Ml")
    assert q == "1 PARFUM TERLARIS FYNE ALPHA"
    assert tiktok_uploader._build_showcase_search_query(None, None) == ""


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
    assert all(p["status"] == "scheduled" for p in posts)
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


def test_check_tiktok_login_status_cdp(monkeypatch):
    import httpx

    monkeypatch.setattr(config, "TIKTOK_CHROME_CDP_URL", "http://127.0.0.1:9222")

    class FakeResp:
        status_code = 200

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: FakeResp())
    st_ok = tiktok_uploader.check_tiktok_login_status()
    assert st_ok["logged_in"] is True
    assert "9222" in st_ok["message"]

    def raise_err(*a, **kw):
        raise ConnectionError("refused")

    monkeypatch.setattr(httpx, "get", raise_err)
    st_fail = tiktok_uploader.check_tiktok_login_status()
    assert st_fail["logged_in"] is False
    assert "remote-debugging-port=9222" in st_fail["message"]


def test_build_showcase_search_query_strips_plus_and_url_encoding():
    q = tiktok_uploader._build_showcase_search_query(
        None,
        "MOANA+Blouse+Bordir+Rayon+Twill+Atasan+Wanita",
    )
    assert "+" not in q
    assert q == "MOANA Blouse Bordir Rayon Twill"


def test_month_number_supports_id_and_en():
    assert tiktok_uploader._month_number("Desember") == 12
    assert tiktok_uploader._month_number("December") == 12
    assert tiktok_uploader._month_number("Januari") == 1
    assert tiktok_uploader._month_number("January") == 1
    assert tiktok_uploader._month_number("Agustus") == 8
    assert tiktok_uploader._month_number("August") == 8


def test_normalize_schedule_dt_rounds_to_5min_and_min_20m():
    from datetime import datetime

    now = datetime(2026, 12, 1, 16, 12)
    # Past / too close -> bumped to >= 16:32 -> rounded to 16:35
    res_past = tiktok_uploader._normalize_schedule_dt(datetime(2026, 12, 1, 16, 20), now=now)
    assert res_past == datetime(2026, 12, 1, 16, 35)

    # Future non-multiple of 5 -> rounded up to 5-min step
    res_fut = tiktok_uploader._normalize_schedule_dt(datetime(2026, 12, 1, 18, 17), now=now)
    assert res_fut == datetime(2026, 12, 1, 18, 20)


def test_create_schedule_batch_defaults_link_title_to_keranjang_kuning(tmp_path, monkeypatch, test_db_path):
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    vdir = config.VIDEOS_DIR / "1" / "v1"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "final.mp4").write_bytes(b"video")

    monkeypatch.setattr(
        tiktok_uploader,
        "create_video_variation",
        lambda inp, out, idx: __import__("shutil").copy2(inp, out) or out,
    )
    pid = services.add_manual_product({"name": "MOANA+Blouse+Bordir"}, [], db_path=test_db_path)
    services.create_schedule_batch(
        product_id=pid,
        slot_count=1,
        start_time="2030-01-01 10:00",
        db_path=test_db_path,
    )
    posts = services.list_scheduled_posts(product_id=pid, db_path=test_db_path)
    assert posts[0]["tiktok_link_title"] == "Klik keranjang kuning"


def test_create_video_variation_adds_eq_filter(tmp_path, monkeypatch):
    inp = tmp_path / "in.mp4"
    out = tmp_path / "out.mp4"
    inp.write_bytes(b"v")
    monkeypatch.setattr(tiktok_uploader, "has_audio_stream", lambda p: False)

    cmds = []

    class FakeProc:
        returncode = 0
        stderr = ""

    def fake_run(cmd, **kw):
        cmds.append(cmd)
        out.write_bytes(b"v2")
        return FakeProc()

    monkeypatch.setattr(tiktok_uploader.subprocess, "run", fake_run)
    tiktok_uploader.create_video_variation(inp, out, slot_index=1)
    assert any("eq=brightness=" in part for part in cmds[0])


def test_schedule_trigger_regexes_match_new_tux_ui():
    assert tiktok_uploader._DATE_TRIGGER_RE.search("Dec 13, 2026")
    assert tiktok_uploader._DATE_TRIGGER_RE.search("13 Des 2026")
    assert tiktok_uploader._DATE_TRIGGER_RE.search("2026-12-13")
    assert not tiktok_uploader._DATE_TRIGGER_RE.search("(GMT+7) Local Time")

    assert tiktok_uploader._TIME_TRIGGER_RE.match("00:50")
    assert tiktok_uploader._TIME_TRIGGER_RE.match(" 07:30 ")
    assert not tiktok_uploader._TIME_TRIGGER_RE.match("Dec 13, 2026")
    assert not tiktok_uploader._TIME_TRIGGER_RE.match("(GMT+7) Local Time")


def test_enable_ai_disclosure_supports_role_switch_and_hidden_checkbox():
    class FakeSwitch:
        def __init__(self, checked: bool = False):
            self.checked = checked
            self.clicked = 0

        def count(self) -> int:
            return 1

        def get_attribute(self, name: str) -> str:
            return "true" if (name == "aria-checked" and self.checked) else "false"

        def scroll_into_view_if_needed(self) -> None:
            pass

        def click(self, force: bool = False) -> None:
            self.clicked += 1
            self.checked = True

    class FakeEmpty:
        def count(self) -> int:
            return 0

        @property
        def first(self):
            return self

    class FakeContainer:
        def __init__(self, sw: FakeSwitch):
            self._sw = sw

        def count(self) -> int:
            return 1

        def locator(self, sel: str):
            if "switch" in sel:
                class Wrap:
                    def __init__(self, s):
                        self.first = s
                return Wrap(self._sw)
            return FakeEmpty()

    class FakeNode:
        def __init__(self, sw: FakeSwitch):
            self._sw = sw

        def is_visible(self) -> bool:
            return True

        def scroll_into_view_if_needed(self) -> None:
            pass

        def locator(self, sel: str):
            return FakeContainer(self._sw)

    class FakeLabels:
        def __init__(self, sw: FakeSwitch):
            self._sw = sw

        def count(self) -> int:
            return 1

        def nth(self, idx: int):
            return FakeNode(self._sw)

    class FakePage:
        def __init__(self, sw: FakeSwitch):
            self._sw = sw

        def wait_for_timeout(self, ms: int) -> None:
            pass

        def locator(self, sel: str):
            if "AI-generated" in sel:
                return FakeLabels(self._sw)
            class NoMore:
                def filter(self, **kw):
                    return FakeEmpty()
            return NoMore()

    sw = FakeSwitch(checked=False)
    assert tiktok_uploader._enable_ai_disclosure(FakePage(sw)) is True
    assert sw.clicked == 1
    assert sw.checked is True


def test_create_schedule_batch_avoids_used_videos_and_syncs_caption_per_version(tmp_path, monkeypatch, test_db_path):
    import json
    import db

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    pid = services.add_manual_product({"name": "Produk Multi VO"}, [], db_path=test_db_path)

    with db.db_session(test_db_path) as conn:
        for ver in (1, 2, 3):
            vdir = config.VIDEOS_DIR / str(pid) / f"v{ver}"
            vdir.mkdir(parents=True, exist_ok=True)
            (vdir / "final.mp4").write_bytes(f"video-{ver}".encode())
            plan = {
                "hook": f"Hook Versi {ver}",
                "caption": f"Caption khusus VO {ver}",
                "cta": "Cek keranjang kuning!",
                "hashtags": [f"#tag{ver}"],
            }
            conn.execute(
                """
                INSERT INTO video_prompts (product_id, version, style, duration, model, plan_json, created_at)
                VALUES (?, ?, 'santai', 24, 'test', ?, '2030-01-01T00:00:00')
                """,
                (pid, ver, json.dumps(plan)),
            )

    # Batch 1: ambil 1 slot -> harus ambil v1 + caption v1
    b1 = services.create_schedule_batch(pid, slot_count=1, start_time="2030-01-01 08:00", db_path=test_db_path)
    assert b1["slots"][0]["video_path"].endswith("v1/final.mp4")
    assert "Caption khusus VO 1" in b1["slots"][0]["caption"]

    # Batch 2: ambil 2 slot lagi -> harus prioritaskan v2 & v3 (hindari duplikat v1)
    b2 = services.create_schedule_batch(pid, slot_count=2, start_time="2030-01-01 12:00", db_path=test_db_path)
    assert b2["slots"][0]["video_path"].endswith("v2/final.mp4")
    assert "Caption khusus VO 2" in b2["slots"][0]["caption"]
    assert b2["slots"][1]["video_path"].endswith("v3/final.mp4")
    assert "Caption khusus VO 3" in b2["slots"][1]["caption"]


def test_recover_stale_posting_and_update_scheduled_post(tmp_path, monkeypatch, test_db_path):
    import db

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    pid = services.add_manual_product({"name": "Produk Edit"}, [], db_path=test_db_path)
    for ver in (1, 2):
        vdir = config.VIDEOS_DIR / str(pid) / f"v{ver}"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "final.mp4").write_bytes(f"v{ver}".encode())

    b = services.create_schedule_batch(pid, slot_count=1, start_time="2030-01-01 10:00", db_path=test_db_path)
    post_id = b["slots"][0]["id"]

    with db.db_session(test_db_path) as conn:
        conn.execute("UPDATE scheduled_posts SET status = 'uploading' WHERE id = ?", (post_id,))

    assert services.recover_stale_posting_schedules(db_path=test_db_path) == 1
    recovered = services.get_scheduled_post(post_id, db_path=test_db_path)
    assert recovered["status"] == "scheduled"

    v2_path = str(config.VIDEOS_DIR / str(pid) / "v2" / "final.mp4")
    updated = services.update_scheduled_post(
        post_id=post_id,
        scheduled_time="2030-01-02 19:30",
        caption="Caption baru hasil edit",
        video_path=v2_path,
        db_path=test_db_path,
    )
    assert updated["scheduled_time"] == "2030-01-02 19:30"
    assert updated["caption"] == "Caption baru hasil edit"
    assert updated["video_path"] == v2_path


def test_auto_prepare_and_schedule_fills_shortage_and_continues_on_failure(tmp_path, monkeypatch, test_db_path):
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")

    p1 = services.add_manual_product({"name": "Produk Punya 1 Video"}, [], db_path=test_db_path)
    p2 = services.add_manual_product({"name": "Produk Gagal Render"}, [], db_path=test_db_path)

    v1_dir = config.VIDEOS_DIR / str(p1) / "v1"
    v1_dir.mkdir(parents=True, exist_ok=True)
    (v1_dir / "final.mp4").write_bytes(b"v1")

    gen_calls = []
    render_calls = []

    def fake_generate(pid, **kw):
        gen_calls.append(pid)
        return len(gen_calls) + 1

    def fake_render(pid, version=None, **kw):
        if pid == p2:
            raise RuntimeError("Flow timeout")
        render_calls.append((pid, version))
        vdir = config.VIDEOS_DIR / str(pid) / f"v{version}"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "final.mp4").write_bytes(f"v{version}".encode())
        return {"final_mp4": str(vdir / "final.mp4")}

    monkeypatch.setattr(services, "generate_prompt", fake_generate)
    monkeypatch.setattr(services, "render_flow", fake_render)

    res = services.auto_prepare_and_schedule(
        product_ids=[p1, p2],
        slots_per_product=3,
        start_time="2035-04-01 08:00",
        interval_hours=4.0,
        db_path=test_db_path,
    )
    assert res["total_products"] == 2
    assert res["succeeded_products"] == 1
    assert len(res["failed_products"]) == 1
    assert res["failed_products"][0]["product_id"] == p2
    # p1 sudah punya 1 video, minta 3 -> hanya generate & render 2 kekurangan
    assert gen_calls.count(p1) == 2
    assert len(render_calls) == 2
    assert res["total_slots"] == 3

    # Jalankan lagi untuk p1 (sudah punya 3 video) -> tidak perlu generate/render ulang
    gen_calls.clear()
    render_calls.clear()
    res2 = services.auto_prepare_and_schedule(
        product_ids=[p1],
        slots_per_product=3,
        start_time="2035-04-02 08:00",
        interval_hours=4.0,
        db_path=test_db_path,
    )
    assert res2["generated_prompts"] == 0
    assert res2["rendered_videos"] == 0
    assert res2["total_slots"] == 3


def test_verify_published_posts_updates_posted_failed_and_retries(tmp_path, monkeypatch, test_db_path):
    import db

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    pid = services.add_manual_product({"name": "Produk Verifikasi"}, [], db_path=test_db_path)
    vdir = config.VIDEOS_DIR / str(pid) / "v1"
    vdir.mkdir(parents=True, exist_ok=True)
    vfile = vdir / "final.mp4"
    vfile.write_bytes(b"v1")

    with db.db_session(test_db_path) as conn:
        # 1. uploaded_scheduled lewat jam -> cocok di TikTok Studio -> jadi posted + metrics
        c1 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
            VALUES (?, 'b1', 1, '2020-01-01 10:00', 'Caption sukses tayang unik', ?, 'schedule', 'uploaded_scheduled', '2020-01-01T00:00:00')
            """,
            (pid, str(vfile)),
        )
        p_ok = int(c1.lastrowid)
        # 2. uploaded_scheduled masa depan -> tidak dicek
        c2 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
            VALUES (?, 'b1', 2, '2099-01-01 10:00', 'Caption masa depan', ?, 'schedule', 'uploaded_scheduled', '2020-01-01T00:00:00')
            """,
            (pid, str(vfile)),
        )
        p_future = int(c2.lastrowid)
        # 3. uploaded_scheduled lewat >60 menit dan hilang -> failed
        c3 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, created_at)
            VALUES (?, 'b1', 3, '2020-01-01 12:00', 'Caption hilang entah kemana', ?, 'schedule', 'uploaded_scheduled', '2020-01-01T00:00:00')
            """,
            (pid, str(vfile)),
        )
        p_missing = int(c3.lastrowid)
        # 4. failed dengan retry_count=0 -> dicoba ulang 1x jika sesi aktif
        c4 = conn.execute(
            """
            INSERT INTO scheduled_posts (product_id, batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status, retry_count, created_at)
            VALUES (?, 'b1', 4, '2099-01-02 12:00', 'Caption perlu retry', ?, 'schedule', 'failed', 0, '2020-01-01T00:00:00')
            """,
            (pid, str(vfile)),
        )
        p_retry = int(c4.lastrowid)

    monkeypatch.setattr(
        tiktok_uploader,
        "fetch_tiktok_studio_posts",
        lambda: [
            {
                "tiktok_video_id": "741234567890",
                "caption": "Caption sukses tayang unik #affiliate",
                "status": "posted",
                "views": 1250,
            }
        ],
    )
    monkeypatch.setattr(
        tiktok_uploader,
        "check_tiktok_login_status",
        lambda: {"logged_in": True},
    )
    monkeypatch.setattr(
        tiktok_uploader,
        "upload_to_tiktok_studio",
        lambda **kw: {"status": "uploaded_scheduled", "message": "Retry sukses", "ai_label_ok": True},
    )

    res = services.verify_published_posts(db_path=test_db_path)
    assert res["verified_posted"] == 1
    assert res["marked_failed"] == 1
    assert res["retried"] == 1

    ok_post = services.get_scheduled_post(p_ok, db_path=test_db_path)
    assert ok_post["status"] == "posted"
    assert ok_post["tiktok_video_id"] == "741234567890"
    assert ok_post["posted_at"] is not None

    assert services.get_scheduled_post(p_future, db_path=test_db_path)["status"] == "uploaded_scheduled"
    assert services.get_scheduled_post(p_missing, db_path=test_db_path)["status"] == "failed"
    retry_post = services.get_scheduled_post(p_retry, db_path=test_db_path)
    assert retry_post["status"] == "uploaded_scheduled"
    assert retry_post["ai_label_applied"] is True

    with db.db_session(test_db_path) as conn:
        metrics = conn.execute("SELECT views FROM post_metrics WHERE post_id = ?", (p_ok,)).fetchall()
    assert len(metrics) == 1
    assert metrics[0]["views"] == 1250
