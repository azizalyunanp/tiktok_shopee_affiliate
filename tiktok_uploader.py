from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright, Page

import config
from models import UploadError

logger = logging.getLogger(__name__)

SESSION_FILE = Path(".tiktok_session.json")
TIKTOK_STUDIO_UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?from=creator_center&tab=video"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def has_audio_stream(video_path: Path | str) -> bool:
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_name",
                "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
            ],
            capture_output=True, text=True, timeout=10,
        )
        return bool(res.stdout.strip())
    except Exception:
        return False


def create_video_variation(input_path: Path | str, output_path: Path | str, slot_index: int) -> Path:
    """
    Variasi video unik per slot (hash/MD5 beda) via ffmpeg:
    micro speed shift + metadata comment. Kualitas visual praktis sama.
    """
    inp = Path(input_path).resolve()
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    if not inp.exists():
        raise FileNotFoundError(f"File video sumber tidak ditemukan: {inp}")

    speed_factors = [1.0, 1.01, 0.99, 1.015, 0.985]
    factor = speed_factors[slot_index % len(speed_factors)]
    has_audio = has_audio_stream(inp)

    cmd = ["ffmpeg", "-y", "-i", str(inp), "-vf", f"setpts={1.0 / factor:.4f}*PTS"]
    if has_audio:
        cmd.extend(["-filter:a", f"atempo={factor:.4f}"])
    cmd.extend([
        "-metadata", f"comment=slot_{slot_index}_{int(time.time())}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
    ])
    if has_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "128k"])
    cmd.append(str(out))

    logger.info("Membuat variasi video slot %d: %s -> %s", slot_index, inp.name, out.name)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not out.exists():
        logger.warning("ffmpeg variasi gagal, pakai file asli: %s", proc.stderr[-300:])
        shutil.copy2(inp, out)

    return out


def check_tiktok_login_status(session_path: Path | str | None = None) -> dict[str, Any]:
    target = Path(session_path) if session_path else SESSION_FILE
    if not target.exists() or target.stat().st_size < 20:
        return {
            "logged_in": False,
            "session_file": str(target),
            "cookies_count": 0,
            "message": "File sesi .tiktok_session.json belum ada atau kosong.",
        }

    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        cookies = data.get("cookies", [])
        cookie_names = {c.get("name") for c in cookies}
        has_session_id = "sessionid" in cookie_names or "sid_guard" in cookie_names
        return {
            "logged_in": has_session_id,
            "session_file": str(target),
            "cookies_count": len(cookies),
            "has_session_id": has_session_id,
            "message": (
                "Sesi TikTok aktif dan siap digunakan."
                if has_session_id
                else "Sesi tidak memiliki cookie login aktif."
            ),
        }
    except Exception as e:
        return {
            "logged_in": False,
            "session_file": str(target),
            "cookies_count": 0,
            "message": f"Format file sesi tidak valid: {e}",
        }


def _new_context(p: Any, storage_state: Path | str | None = None) -> Any:
    browser = p.chromium.launch(
        headless=config.TIKTOK_HEADLESS,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-setuid-sandbox",
        ],
    )
    kwargs: dict[str, Any] = {
        "user_agent": USER_AGENT,
        "locale": "id-ID",
        "timezone_id": "Asia/Jakarta",
        "viewport": {"width": 1366, "height": 900},
    }
    if storage_state:
        kwargs["storage_state"] = str(storage_state)

    try:
        return browser, browser.new_context(**kwargs)
    except Exception as e:
        # File sesi bisa sedang ditulis proses lain; lanjut tanpa sesi daripada gagal total.
        logger.warning("Gagal memuat storage_state (%s), lanjut tanpa sesi lama.", e)
        kwargs.pop("storage_state", None)
        return browser, browser.new_context(**kwargs)


def _save_state(context: Any, target: Path) -> None:
    """Simpan storage_state secara atomik supaya pembaca lain tidak melihat file setengah jadi."""
    tmp = target.with_name(target.name + ".tmp")
    try:
        context.storage_state(path=str(tmp))
        os.replace(tmp, target)
    except Exception as e:
        logger.warning("Gagal menyimpan sesi TikTok: %s", e)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _session_ids(target: Path) -> set[str]:
    """Nilai cookie login yang sudah ada di file sesi (untuk deteksi login baru)."""
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return {c.get("value") for c in data.get("cookies", []) if c.get("name") in ("sessionid", "sid_guard")}
    except Exception:
        return set()


def launch_tiktok_login(session_path: Path | str | None = None, timeout_seconds: int = 600) -> bool:
    """
    Buka jendela Chromium untuk login TikTok dan BIARKAN TERBUKA sampai pengguna menutupnya.
    Sesi disimpan setiap kali cookie berubah, jadi tidak ada tab yang menutup sendiri.
    """
    target = Path(session_path) if session_path else SESSION_FILE
    login_url = "https://www.tiktok.com/login"
    old_ids = _session_ids(target)

    logger.info("Membuka jendela login TikTok: %s", login_url)
    try:
        with sync_playwright() as p:
            browser, context = _new_context(p, target if target.exists() else None)
            page = context.new_page()
            try:
                page.goto(login_url, wait_until="domcontentloaded", timeout=45000)
            except Exception as nav_err:
                logger.warning("Navigasi login TikTok: %s", nav_err)

            start = time.time()
            last_sig: Any = None
            new_login = False
            while time.time() - start < timeout_seconds:
                try:
                    if page.is_closed():
                        break
                    cookies = context.cookies()
                except Exception:
                    # Jendela ditutup pengguna -> koneksi putus.
                    break

                ids = {c.get("value") for c in cookies if c.get("name") in ("sessionid", "sid_guard")}
                if ids - old_ids:
                    new_login = True

                sig = tuple(sorted((c.get("name", ""), str(c.get("value", ""))[:12]) for c in cookies))
                if sig != last_sig:
                    last_sig = sig
                    _save_state(context, target)
                time.sleep(2)

            try:
                still_open = browser.is_connected()
            except Exception:
                still_open = False
            if still_open:
                _save_state(context, target)
                try:
                    browser.close()
                except Exception:
                    pass

            logger.info("Jendela login TikTok ditutup. Login baru: %s", new_login)
            return new_login or bool(_session_ids(target))
    except Exception as e:
        logger.error("Gagal saat login TikTok: %s", e)
        return False


def _dismiss_onboarding(page: Page) -> None:
    for label in ("Mengerti", "Got it"):
        btn = page.locator(f'button:has-text("{label}")').first
        try:
            if btn.is_visible(timeout=1500):
                btn.click()
                page.wait_for_timeout(800)
                return
        except Exception:
            continue


def _set_caption(page: Page, caption: str) -> None:
    """Isi caption ke editor Draft.js TikTok Studio."""
    editor = page.locator('div[contenteditable="true"]').first
    editor.wait_for(state="visible", timeout=20000)
    editor.click()
    page.wait_for_timeout(400)
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.wait_for_timeout(200)

    lines = caption.split("\n")
    for i, line in enumerate(lines):
        if line.strip():
            page.keyboard.type(line, delay=8)
        if i < len(lines) - 1:
            page.keyboard.press("Shift+Enter")
        page.wait_for_timeout(80)
    page.wait_for_timeout(500)


def _link_showcase_product(page: Page, tiktok_product_id: str, link_title: str | None = None) -> bool:
    """
    Tautkan produk Showcase (keranjang kuning) lewat Product ID.
    Alur terverifikasi: kartu "Tambah tautan" -> tombol "Tambah" -> modal
    "Tambah tautan" (Jenis tautan: Produk) -> "Berikutnya" -> modal
    "Tambah tautan produk" (tab "Produk etalase") -> pilih produk -> Berikutnya.
    """
    logger.info("Menautkan Showcase Product ID: %s", tiktok_product_id)
    try:
        add_btn = page.locator('button:text-is("Tambah")').last
        add_btn.wait_for(state="visible", timeout=15000)
        add_btn.click()
        page.wait_for_timeout(2500)

        # Modal 1: pilih jenis tautan (Produk sudah default) -> Berikutnya
        next_btn = page.locator('button:has-text("Berikutnya"), button:has-text("Next")').first
        next_btn.wait_for(state="visible", timeout=10000)
        next_btn.click()
        page.wait_for_timeout(3500)

        modal = page.locator(".TUXModal-overlay").last
        modal.wait_for(state="visible", timeout=10000)

        body_text = modal.inner_text()

        if "Tidak ada produk" in body_text or "No products" in body_text:
            logger.warning("Etalase TikTok kosong — produk tidak bisa ditautkan otomatis.")
            close_btn = modal.locator('button:has-text("Batal"), button:has-text("Cancel")').first
            if close_btn.count():
                close_btn.click()
            return False

        # Input pencarian produk (muncul bila etalase berisi produk)
        search = modal.locator(
            'input[placeholder*="Cari"], input[placeholder*="Search"], input[type="search"], input[type="text"]'
        ).first
        if search.count():
            search.click()
            page.keyboard.press("Control+A")
            search.fill(tiktok_product_id)
            page.wait_for_timeout(2500)

        # Pilih baris produk yang cocok
        row = modal.locator(
            f'tr:has-text("{tiktok_product_id}"), [class*="row"]:has-text("{tiktok_product_id}")'
        ).first
        if not row.count():
            row = modal.locator('tr, [class*="ProductItem"], [class*="product-item"]').first

        if not row.count():
            logger.warning("Produk %s tidak ditemukan di etalase.", tiktok_product_id)
            close_btn = modal.locator('button:has-text("Batal")').first
            if close_btn.count():
                close_btn.click()
            return False

        # Klik checkbox/radio atau baris produk
        picker = row.locator('input[type="checkbox"], input[type="radio"]').first
        if picker.count():
            picker.check(force=True)
        else:
            row.click()
        page.wait_for_timeout(1200)

        # Judul link (maks 30 karakter) bila diminta
        if link_title:
            title_input = modal.locator('input[maxlength]').first
            if title_input.count():
                try:
                    title_input.fill(link_title.strip()[:30])
                    page.wait_for_timeout(400)
                except Exception:
                    pass

        confirm = modal.locator(
            'button:has-text("Berikutnya"), button:has-text("Tambah"), button:has-text("Konfirmasi"), '
            'button:has-text("Selesai"), button:has-text("Next"), button:has-text("Add")'
        ).last
        if confirm.count():
            confirm.click()
            page.wait_for_timeout(2500)

        logger.info("Produk Showcase %s ditautkan.", tiktok_product_id)
        return True
    except Exception as e:
        logger.warning("Gagal menautkan Showcase product: %s", e)
        return False


def _pick_when_to_post(page: Page, mode: str) -> None:
    """Pilih radio 'Sekarang' / 'Jadwalkan' (input tersembunyi, harus klik label)."""
    label_text = "Jadwalkan" if mode == "schedule" else "Sekarang"
    value = "schedule" if mode == "schedule" else "post_now"
    radio = page.locator(f'input[name="postSchedule"][value="{value}"]').first
    if radio.count() and radio.is_checked():
        return

    lab = page.locator(f'label:has-text("{label_text}")').first
    if lab.count():
        lab.click()
        page.wait_for_timeout(1500)
        return
    radio.click(force=True)
    page.wait_for_timeout(1500)


MONTHS_ID = [
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]


def _fill_schedule_date(page: Page, dt: datetime) -> None:
    """Buka kalender TikTok, geser ke bulan target, klik tanggal yang valid."""
    picker = page.locator(".scheduled-picker").first
    picker.locator("input.TUXTextInputCore-input").nth(1).click()
    picker.locator(".calendar-wrapper").first.wait_for(state="visible", timeout=10000)
    page.wait_for_timeout(600)

    for _ in range(14):
        month = picker.locator(".month-title").first.inner_text().strip()
        year = picker.locator(".year-title").first.inner_text().strip()
        if month == MONTHS_ID[dt.month - 1] and year == str(dt.year):
            break
        arrows = picker.locator(".month-header-wrapper .arrow")
        forward = (dt.year, dt.month) > (int(year), MONTHS_ID.index(month) + 1)
        arrows.nth(arrows.count() - 1 if forward else 0).click()
        page.wait_for_timeout(500)

    cells = picker.locator(".day-span-container")
    for i in range(cells.count()):
        cell = cells.nth(i)
        day = cell.locator(".day").first
        cls = day.get_attribute("class") or ""
        if day.inner_text().strip() == str(dt.day) and "valid" in cls:
            cell.click()
            page.wait_for_timeout(600)
            return
    logger.warning("Tanggal %s tidak bisa dipilih di kalender TikTok.", dt.date())


def _fill_schedule_time(page: Page, dt: datetime) -> None:
    """Buka time picker TikTok, klik jam lalu menit."""
    picker = page.locator(".scheduled-picker").first
    picker.locator("input.TUXTextInputCore-input").nth(0).click()
    page.wait_for_timeout(800)

    lists = picker.locator(".tiktok-timepicker-option-list")
    for idx, target in ((0, f"{dt.hour:02d}"), (1, f"{dt.minute:02d}")):
        if lists.count() <= idx:
            continue
        items = lists.nth(idx).locator(".tiktok-timepicker-option-item")
        for j in range(items.count()):
            if items.nth(j).inner_text().strip() == target:
                items.nth(j).click()
                page.wait_for_timeout(400)
                break
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)


def _set_schedule_time(page: Page, scheduled_time: datetime | str) -> None:
    if isinstance(scheduled_time, str):
        dt = datetime.strptime(scheduled_time.replace("T", " ")[:16], "%Y-%m-%d %H:%M")
    else:
        dt = scheduled_time

    logger.info("Set jadwal TikTok: %s %s", dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M"))
    _pick_when_to_post(page, "schedule")
    _fill_schedule_date(page, dt)
    _fill_schedule_time(page, dt)


def _enable_ai_disclosure(page: Page) -> bool:
    """
    Aktifkan label konten AI bila TikTok Studio menampilkannya.
    Beberapa akun/region tidak punya toggle ini -> no-op.
    """
    try:
        page.locator('button:has-text("Tampilkan lebih banyak")').first.click(timeout=3000)
        page.wait_for_timeout(1200)
    except Exception:
        pass

    try:
        labels = page.locator('text=/AI-generated|dibuat dengan AI|konten AI|Konten yang dihasilkan AI/i')
        for i in range(min(labels.count(), 5)):
            node = labels.nth(i)
            if not node.is_visible():
                continue
            container = node.locator("xpath=ancestor::*[.//input[@type='checkbox']][1]")
            switch = container.locator('input[type="checkbox"]').first
            if not switch.count() or not switch.is_visible():
                continue
            if not switch.is_checked():
                switch.check(force=True)
                page.wait_for_timeout(1000)
                logger.info("Label konten AI diaktifkan.")
            return True
    except Exception as e:
        logger.warning("Toggle AI disclosure tidak tersedia/diaktifkan: %s", e)
    return False


def upload_to_tiktok_studio(
    video_path: Path | str,
    caption: str,
    tiktok_product_id: str | None = None,
    tiktok_link_title: str | None = None,
    post_mode: str = "schedule",
    scheduled_time: datetime | str | None = None,
    session_path: Path | str | None = None,
    headless: bool | None = None,
    ai_label: bool | None = None,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    """Upload + isi caption + tautkan Showcase + jadwalkan/post/simpan draf di TikTok Studio."""
    if headless is None:
        headless = config.TIKTOK_HEADLESS
    if ai_label is None:
        ai_label = config.TIKTOK_AI_LABEL
    v_path = Path(video_path).resolve()
    if not v_path.exists():
        raise UploadError(f"File video tidak ditemukan: {v_path}")

    target_session = Path(session_path) if session_path else SESSION_FILE
    if not target_session.exists() or target_session.stat().st_size < 20:
        raise UploadError("Sesi TikTok belum login. Jalankan login TikTok terlebih dahulu.")

    if post_mode == "schedule" and not scheduled_time:
        raise UploadError("Mode schedule butuh waktu tayang.")

    logger.info("Upload TikTok Studio: %s (mode: %s)", v_path.name, post_mode)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-setuid-sandbox"],
        )
        context = browser.new_context(
            storage_state=str(target_session),
            user_agent=USER_AGENT,
            locale="id-ID",
            timezone_id="Asia/Jakarta",
            viewport={"width": 1366, "height": 900},
        )
        page = context.new_page()

        try:
            page.goto(TIKTOK_STUDIO_UPLOAD_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)

            if "/login" in page.url:
                raise UploadError("Sesi login TikTok kadaluarsa. Login ulang lewat menu Jadwal Post.")

            file_input = page.locator('input[type="file"]').first
            file_input.wait_for(state="attached", timeout=20000)
            file_input.set_input_files(str(v_path))
            logger.info("Video %s dikirim ke form upload.", v_path.name)

            editor = page.locator('div[contenteditable="true"]').first
            editor.wait_for(state="visible", timeout=timeout_seconds * 1000)
            page.wait_for_timeout(3000)
            _dismiss_onboarding(page)

            _set_caption(page, caption)
            if ai_label:
                _enable_ai_disclosure(page)

            link_ok = False
            if tiktok_product_id:
                link_ok = _link_showcase_product(page, tiktok_product_id, tiktok_link_title)

            if post_mode == "schedule":
                _set_schedule_time(page, scheduled_time)  # type: ignore[arg-type]
            elif post_mode == "post":
                _pick_when_to_post(page, "post")

            submit_labels = {
                "schedule": ('button:has-text("Jadwal")', "scheduled", "Video dijadwalkan di TikTok Studio."),
                "post": ('button:has-text("Posting")', "posted", "Video diposting ke TikTok."),
                "draft": ('button:has-text("Simpan draf")', "draft", "Video disimpan sebagai draf TikTok."),
            }
            selector, res_status, res_msg = submit_labels[post_mode]
            submit = page.locator(selector).last
            submit.wait_for(state="visible", timeout=20000)
            submit.click()
            page.wait_for_timeout(6000)

            _save_state(context, target_session)

            if not link_ok and tiktok_product_id:
                res_msg += " (peringatan: produk Showcase tidak berhasil ditautkan otomatis)"

            return {
                "status": res_status,
                "message": res_msg,
                "video": v_path.name,
                "post_mode": post_mode,
                "scheduled_time": str(scheduled_time) if scheduled_time else None,
                "product_linked": link_ok,
            }

        except Exception as e:
            err_img = config.LOGS_DIR / f"tiktok_err_{int(time.time())}.png"
            try:
                page.screenshot(path=str(err_img))
                logger.error("Screenshot error: %s", err_img)
            except Exception:
                pass
            raise UploadError(f"Gagal memproses upload TikTok Studio: {e}") from e
        finally:
            browser.close()
