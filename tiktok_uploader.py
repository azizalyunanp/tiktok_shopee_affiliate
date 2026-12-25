from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta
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
    eq_shifts = [
        "eq=brightness=0.01:contrast=1.01:saturation=1.02",
        "eq=brightness=-0.01:contrast=1.02:saturation=0.99",
        "eq=brightness=0.015:contrast=0.99:saturation=1.03",
        "eq=brightness=-0.005:contrast=1.01:saturation=1.01",
    ]
    eq_filter = eq_shifts[slot_index % len(eq_shifts)]
    has_audio = has_audio_stream(inp)

    cmd = ["ffmpeg", "-y", "-i", str(inp), "-vf", f"setpts={1.0 / factor:.4f}*PTS,{eq_filter}"]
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
    cdp_url = getattr(config, "TIKTOK_CHROME_CDP_URL", "").strip()
    if cdp_url and session_path is None:
        import httpx

        try:
            r = httpx.get(f"{cdp_url.rstrip('/')}/json/version", timeout=2.0)
            if r.status_code == 200:
                return {
                    "logged_in": True,
                    "session_file": cdp_url,
                    "cookies_count": 1,
                    "has_session_id": True,
                    "message": f"Terhubung ke Chrome aktif ({cdp_url}).",
                }
        except Exception:
            pass
        return {
            "logged_in": False,
            "session_file": cdp_url,
            "cookies_count": 0,
            "has_session_id": False,
            "message": f"Chrome CDP ({cdp_url}) tidak terjangkau. Jalankan Chrome dengan --remote-debugging-port=9222.",
        }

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

    try:
        if page.locator(".react-joyride__overlay").count() > 0:
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            joy_btn = page.locator(".react-joyride__tooltip button").last
            if joy_btn.count() > 0 and joy_btn.is_visible():
                joy_btn.click()
                page.wait_for_timeout(400)
            if page.locator(".react-joyride__overlay").count() > 0:
                page.evaluate(
                    "document.querySelectorAll('.react-joyride__overlay, .react-joyride__portal').forEach(e => e.remove())"
                )
    except Exception:
        pass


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


def _build_showcase_search_query(tiktok_product_id: str | None, search_query: str | None) -> str:
    from urllib.parse import unquote_plus

    pid = (tiktok_product_id or "").strip()
    if pid:
        return pid
    decoded = unquote_plus((search_query or "").strip())
    raw = re.sub(r"[^0-9A-Za-zÀ-ÿ\s&\-]", " ", decoded)
    words = [w for w in raw.split() if w]
    if not words:
        return ""
    return " ".join(words[:5])[:45].strip()


def _link_showcase_product(
    page: Page,
    tiktok_product_id: str | None = None,
    link_title: str | None = None,
    search_query: str | None = None,
) -> bool:
    """
    Tautkan produk Showcase (keranjang kuning) lewat Product ID atau auto-search nama produk.
    Alur terverifikasi (ID & EN): kartu "Tambah tautan"/"Add link" -> "Tambah"/"Add" ->
    modal 1 ("Berikutnya"/"Next") -> modal "Tambah tautan produk"/"Add product links" ->
    cari produk -> klik .TUXRadioStandalone -> "Berikutnya"/"Next" ->
    modal 2 (opsional isi judul <=30 char) -> "Tambah"/"Add".
    """
    query = _build_showcase_search_query(tiktok_product_id, search_query)
    if not query:
        logger.warning("Tidak ada Product ID maupun nama produk untuk ditautkan ke Showcase.")
        return False

    logger.info("Menautkan Showcase produk (query=%r)", query)
    try:
        _dismiss_onboarding(page)
        add_btn = page.get_by_role("button", name=re.compile(r"^(Tambah|Add)$")).last
        add_btn.wait_for(state="visible", timeout=15000)
        add_btn.scroll_into_view_if_needed()
        add_btn.click()
        page.wait_for_timeout(2000)

        # Modal 1: pilih jenis tautan (Produk sudah default) -> Berikutnya / Next
        next_btn = page.get_by_role("button", name=re.compile(r"^(Berikutnya|Next)$")).first
        next_btn.wait_for(state="visible", timeout=10000)
        next_btn.click()
        page.wait_for_timeout(3000)

        modal = page.locator(".TUXModal-overlay").last
        modal.wait_for(state="visible", timeout=10000)
        body_text = modal.inner_text()

        if "Tidak ada produk" in body_text or "No products" in body_text:
            logger.warning("Etalase TikTok kosong — produk tidak bisa ditautkan otomatis.")
            close_btn = modal.get_by_role("button", name=re.compile(r"^(Batal|Cancel)$")).last
            if close_btn.count():
                close_btn.click()
            return False

        # Input pencarian produk (ID atau nama produk)
        search = modal.locator(
            'input[placeholder*="Cari"], input[placeholder*="Search"], input[type="search"], input[type="text"]'
        ).first
        if search.count():
            search.click()
            page.keyboard.press("Control+A")
            search.fill(query)
            search.press("Enter")
            page.wait_for_timeout(2500)

        # Pilih baris produk yang cocok (prioritas Product ID, lalu query kata, lalu baris pertama)
        row = modal.locator(f'tr:has-text("{query}")').first
        if not row.count():
            row = modal.locator("tr:has(input[type='radio']), [class*='ProductItem'], [class*='product-item']").first

        if not row.count():
            logger.warning("Produk %r tidak ditemukan di etalase.", query)
            close_btn = modal.get_by_role("button", name=re.compile(r"^(Batal|Cancel)$")).last
            if close_btn.count():
                close_btn.click()
            return False

        # Klik wrapper .TUXRadioStandalone agar React onChange aktif dan tombol Next menyala
        radio_wrap = row.locator(".TUXRadioStandalone").first
        if radio_wrap.count():
            radio_wrap.click()
        else:
            picker = row.locator('input[type="radio"], input[type="checkbox"]').first
            if picker.count():
                picker.click(force=True)
            else:
                row.click()
        page.wait_for_timeout(800)

        next_step = modal.get_by_role("button", name=re.compile(r"^(Berikutnya|Next)$")).last
        if next_step.count() and not next_step.is_disabled():
            next_step.click()
            page.wait_for_timeout(2000)
        else:
            logger.warning("Tombol Next/Berikutnya masih nonaktif setelah memilih baris produk.")
            close_btn = modal.get_by_role("button", name=re.compile(r"^(Batal|Cancel)$")).last
            if close_btn.count():
                close_btn.click()
            return False

        # Modal Step 2: konfirmasi judul tautan (maks 30 char) & klik Tambah / Add
        modal2 = page.locator(".TUXModal-overlay").last
        effective_title = re.sub(r"[^0-9A-Za-zÀ-ÿ\s&\-\.,!]", " ", (link_title or "").strip())
        effective_title = " ".join(effective_title.split())[:30].strip() or "Klik keranjang kuning"
        title_input = modal2.locator('input[type="text"], input:not([type])').first
        if title_input.count():
            try:
                title_input.click()
                page.keyboard.press("Control+A")
                title_input.fill(effective_title)
                page.wait_for_timeout(400)
            except Exception:
                pass

        confirm = modal2.get_by_role(
            "button", name=re.compile(r"^(Tambah|Add|Konfirmasi|Selesai|Confirm)$")
        ).last
        if confirm.count():
            confirm.click()
            page.wait_for_timeout(2000)

        logger.info("Produk Showcase (%r) berhasil ditautkan.", query)
        return True
    except Exception as e:
        logger.warning("Gagal menautkan Showcase product: %s", e)
        return False


def _pick_when_to_post(page: Page, mode: str) -> None:
    """Pilih radio 'Sekarang'/'Now' atau 'Jadwalkan'/'Schedule' (input tersembunyi, harus klik label)."""
    label_regex = r"(Jadwalkan|Schedule)" if mode == "schedule" else r"(Sekarang|Now)"
    value = "schedule" if mode == "schedule" else "post_now"
    radio = page.locator(f'input[name="postSchedule"][value="{value}"]').first
    if radio.count() and radio.is_checked():
        return

    lab = page.locator("label").filter(has_text=re.compile(label_regex, re.I)).first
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
MONTHS_EN = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]


def _month_number(month_text: str) -> int:
    clean = month_text.strip().lower()
    for idx, (m_id, m_en) in enumerate(zip(MONTHS_ID, MONTHS_EN), start=1):
        if clean in (m_id.lower(), m_en.lower(), m_en[:3].lower()):
            return idx
    raise ValueError(f"Nama bulan tidak dikenal: {month_text!r}")


_DATE_TRIGGER_RE = re.compile(
    r"(?:"
    r"(?:Jan|Feb|Mar|Apr|May|Mei|Jun|Jul|Aug|Agu|Sep|Oct|Okt|Nov|Dec|Des)[a-z]*\s+\d{1,2},?\s+20\d{2}"
    r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Mei|Jun|Jul|Aug|Agu|Sep|Oct|Okt|Nov|Dec|Des)[a-z]*\s+20\d{2}"
    r"|20\d{2}-\d{2}-\d{2}"
    r")",
    re.I,
)
_TIME_TRIGGER_RE = re.compile(r"^\s*\d{1,2}:\d{2}\s*$")


def _get_schedule_container(page: Page) -> Any:
    picker = page.locator(".scheduled-picker").first
    if picker.count():
        return picker
    when_sec = page.locator('input[name="postSchedule"]').first.locator(
        "xpath=ancestor::div[contains(., 'When to post') or contains(., 'Waktu posting')][1]"
    )
    if when_sec.count():
        return when_sec
    return page


def _click_schedule_date_trigger(page: Page, picker: Any) -> None:
    inputs = picker.locator("input.TUXTextInputCore-input")
    if inputs.count() >= 2 and inputs.nth(1).is_visible():
        inputs.nth(1).scroll_into_view_if_needed()
        inputs.nth(1).click()
        return

    for scope in (picker, page):
        btn = scope.locator('button, [role="button"], [role="combobox"]').filter(
            has_text=_DATE_TRIGGER_RE
        ).first
        if btn.count() and btn.is_visible():
            btn.scroll_into_view_if_needed()
            btn.click()
            return

    if inputs.count() >= 1 and inputs.first.is_visible():
        inputs.first.scroll_into_view_if_needed()
        inputs.first.click()
        return

    raise UploadError("Trigger kalender jadwal TikTok Studio tidak ditemukan.")


def _click_schedule_time_trigger(page: Page, picker: Any) -> None:
    for scope in (picker, page):
        btn = scope.locator('button, [role="button"], [role="combobox"]').filter(
            has_text=_TIME_TRIGGER_RE
        ).first
        if btn.count() and btn.is_visible():
            btn.scroll_into_view_if_needed()
            btn.click()
            return

    inputs = picker.locator("input.TUXTextInputCore-input")
    if inputs.count() >= 1 and inputs.nth(0).is_visible():
        inputs.nth(0).scroll_into_view_if_needed()
        inputs.nth(0).click()
        return

    raise UploadError("Trigger pemilih jam jadwal TikTok Studio tidak ditemukan.")


def _fill_schedule_date(page: Page, dt: datetime) -> None:
    """Buka kalender TikTok, geser ke bulan target, klik tanggal yang valid."""
    picker = _get_schedule_container(page)
    _click_schedule_date_trigger(page, picker)

    panel = page.locator(".DatePicker__panel, .calendar-wrapper").first
    panel.wait_for(state="visible", timeout=10000)
    page.wait_for_timeout(500)

    is_new_ui = page.locator(".DatePicker__panel").count() > 0
    if is_new_ui:
        cal = page.locator(".DatePicker__panel").first
        for _ in range(14):
            month = cal.locator(".DatePicker__titleMonth").first.inner_text().strip()
            year = cal.locator(".DatePicker__titleYear").first.inner_text().strip()
            cur_month_num = _month_number(month)
            if cur_month_num == dt.month and year == str(dt.year):
                break
            forward = (dt.year, dt.month) > (int(year), cur_month_num)
            nav_sel = 'button[aria-label="Next month"]' if forward else 'button[aria-label="Previous month"]'
            nav_btn = cal.locator(nav_sel).first
            if not nav_btn.count():
                navs = cal.locator(".DatePicker__nav")
                nav_btn = navs.nth(navs.count() - 1 if forward else 0)
            nav_btn.click()
            page.wait_for_timeout(400)

        days = cal.locator('button.DatePicker__day[data-outside="false"]:not([disabled])')
        for i in range(days.count()):
            day_btn = days.nth(i)
            if day_btn.inner_text().strip() == str(dt.day):
                day_btn.click()
                page.wait_for_timeout(500)
                return
        logger.warning("Tanggal %s tidak bisa dipilih di DatePicker TikTok.", dt.date())
        return

    cal = page.locator(".calendar-wrapper").first
    for _ in range(14):
        month = cal.locator(".month-title").first.inner_text().strip()
        year = cal.locator(".year-title").first.inner_text().strip()
        cur_month_num = _month_number(month)
        if cur_month_num == dt.month and year == str(dt.year):
            break
        arrows = cal.locator(".month-header-wrapper .arrow")
        forward = (dt.year, dt.month) > (int(year), cur_month_num)
        arrows.nth(arrows.count() - 1 if forward else 0).click()
        page.wait_for_timeout(500)

    cells = cal.locator(".day-span-container")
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
    """Buka time picker TikTok, klik jam lalu menit (kelipatan 5)."""
    picker = _get_schedule_container(page)
    _click_schedule_time_trigger(page, picker)

    panel = page.locator('.TimePicker__panel, .tiktok-timepicker-option-list, [role="listbox"]').first
    panel.wait_for(state="visible", timeout=10000)
    page.wait_for_timeout(500)

    lists = page.locator(".tiktok-timepicker-option-list")
    item_sel = ".tiktok-timepicker-option-item"
    if lists.count() == 0:
        lists = page.locator('.TimePicker__panel [role="listbox"], [role="listbox"]')
        item_sel = '[role="option"]:not([data-disabled="true"])'

    if lists.count() == 1:
        target_full = f"{dt.hour:02d}:{dt.minute:02d}"
        items = lists.first.locator(item_sel)
        for j in range(items.count()):
            item = items.nth(j)
            if item.inner_text().strip() == target_full:
                item.scroll_into_view_if_needed()
                item.click()
                page.wait_for_timeout(400)
                break
    else:
        for idx, target in ((0, f"{dt.hour:02d}"), (1, f"{dt.minute:02d}")):
            if lists.count() <= idx:
                continue
            items = lists.nth(idx).locator(item_sel)
            for j in range(items.count()):
                item = items.nth(j)
                if item.inner_text().strip() == target:
                    item.scroll_into_view_if_needed()
                    item.click()
                    page.wait_for_timeout(400)
                    break

    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    # Klik luar picker bila dropdown masih terbuka
    try:
        if lists.count() and lists.first.is_visible():
            page.locator("body").click(position={"x": 10, "y": 10})
            page.wait_for_timeout(300)
    except Exception:
        pass


def _normalize_schedule_dt(dt: datetime, now: datetime | None = None) -> datetime:
    """Pastikan jadwal minimal +20 menit dari sekarang dan menit dibulatkan ke kelipatan 5."""
    ref = now or datetime.now()
    min_dt = ref + timedelta(minutes=20)
    target = dt if dt >= min_dt else min_dt
    rem = target.minute % 5
    if rem:
        target = target + timedelta(minutes=(5 - rem))
    return target.replace(second=0, microsecond=0)


def _set_schedule_time(page: Page, scheduled_time: datetime | str) -> None:
    if isinstance(scheduled_time, str):
        dt = datetime.strptime(scheduled_time.replace("T", " ")[:16], "%Y-%m-%d %H:%M")
    else:
        dt = scheduled_time

    norm_dt = _normalize_schedule_dt(dt)
    if norm_dt != dt:
        logger.info("Menyesuaikan jadwal %s -> %s (min +20 menit & kelipatan 5 menit)", dt, norm_dt)
    dt = norm_dt

    logger.info("Set jadwal TikTok: %s %s", dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M"))
    _pick_when_to_post(page, "schedule")
    _fill_schedule_date(page, dt)
    _fill_schedule_time(page, dt)


def _enable_ai_disclosure(page: Page) -> bool:
    """
    Aktifkan label konten AI (AI-generated content) bila TikTok Studio menampilkannya.
    Mendukung komponen role="switch" maupun input[type="checkbox"] tersembunyi.
    """
    try:
        more_btn = page.locator(
            'button, [role="button"], span, div'
        ).filter(
            has_text=re.compile(
                r"^\s*(Tampilkan lebih banyak|Lihat selengkapnya|Show more|See more)\s*$",
                re.I,
            )
        ).first
        if more_btn.count() and more_btn.is_visible():
            more_btn.scroll_into_view_if_needed()
            more_btn.click(timeout=3000)
            page.wait_for_timeout(1200)
    except Exception:
        pass

    try:
        labels = page.locator(
            "text=/AI-generated|Konten buatan AI|Konten yang dihasilkan AI|dibuat dengan AI|konten AI/i"
        )
        for i in range(min(labels.count(), 5)):
            node = labels.nth(i)
            if not node.is_visible():
                continue
            try:
                node.scroll_into_view_if_needed()
            except Exception:
                pass
            container = node.locator(
                "xpath=ancestor::*[.//*[@role='switch'] or .//input[@type='checkbox']][1]"
            )
            if not container.count():
                continue

            sw = container.locator('[role="switch"]').first
            if sw.count():
                if (sw.get_attribute("aria-checked") or "").lower() == "true":
                    return True
                try:
                    sw.scroll_into_view_if_needed()
                except Exception:
                    pass
                sw.click(force=True)
                page.wait_for_timeout(800)
                if (sw.get_attribute("aria-checked") or "").lower() == "true":
                    logger.info("Label konten AI (switch) diaktifkan.")
                    return True

            cb = container.locator('input[type="checkbox"]').first
            if cb.count():
                if cb.is_checked():
                    return True
                try:
                    cb.check(force=True)
                except Exception:
                    pass
                page.wait_for_timeout(500)
                if not cb.is_checked():
                    try:
                        cb.locator("xpath=..").click(force=True)
                        page.wait_for_timeout(800)
                    except Exception:
                        pass
                if cb.is_checked():
                    logger.info("Label konten AI (checkbox) diaktifkan.")
                    return True
    except Exception as e:
        logger.warning("Toggle AI disclosure tidak tersedia/diaktifkan: %s", e)
    return False


def upload_to_tiktok_studio(
    video_path: Path | str,
    caption: str,
    tiktok_product_id: str | None = None,
    tiktok_link_title: str | None = None,
    product_name: str | None = None,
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

    cdp_url = getattr(config, "TIKTOK_CHROME_CDP_URL", "").strip()
    target_session = Path(session_path) if session_path else SESSION_FILE
    if not cdp_url and (not target_session.exists() or target_session.stat().st_size < 20):
        raise UploadError("Sesi TikTok belum login. Jalankan login TikTok terlebih dahulu.")

    if post_mode == "schedule" and not scheduled_time:
        raise UploadError("Mode schedule butuh waktu tayang.")

    logger.info("Upload TikTok Studio: %s (mode: %s, cdp: %s)", v_path.name, post_mode, cdp_url or "session_file")

    with sync_playwright() as p:
        if cdp_url:
            try:
                browser = p.chromium.connect_over_cdp(cdp_url)
            except Exception as e:
                raise UploadError(
                    f"Gagal konek ke Chrome CDP ({cdp_url}). Pastikan Chrome dibuka dengan --remote-debugging-port=9222. Detail: {e}"
                ) from e
            context = browser.contexts[0] if browser.contexts else browser.new_context()
        else:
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
            ai_label_ok = False
            if ai_label:
                ai_label_ok = _enable_ai_disclosure(page)
                if not ai_label_ok:
                    logger.warning("Label konten AI diminta aktif, namun toggle tidak ditemukan/gagal diaktifkan di UI TikTok Studio.")

            link_ok = False
            wanted_link = bool((tiktok_product_id or "").strip() or (product_name or "").strip())
            if wanted_link:
                link_ok = _link_showcase_product(
                    page,
                    tiktok_product_id=tiktok_product_id,
                    link_title=tiktok_link_title,
                    search_query=product_name,
                )

            effective_mode = post_mode
            if wanted_link and not link_ok and post_mode in ("schedule", "post"):
                logger.warning("Produk gagal ditautkan ke Showcase — fallback ke mode draft.")
                effective_mode = "draft"

            if effective_mode == "schedule":
                _set_schedule_time(page, scheduled_time)  # type: ignore[arg-type]
            elif effective_mode == "post":
                _pick_when_to_post(page, "post")

            submit_labels = {
                "schedule": ('button:has-text("Jadwal"), button:has-text("Schedule")', "uploaded_scheduled", "Video dijadwalkan di TikTok Studio."),
                "post": ('button:has-text("Posting"), button:text-is("Post")', "uploaded_scheduled", "Video dikirim ke TikTok Studio, menunggu verifikasi tayang."),
                "draft": ('button:has-text("Simpan draf"), button:has-text("Save draft")', "draft", "Video disimpan sebagai draf TikTok."),
            }
            selector, res_status, res_msg = submit_labels[effective_mode]
            submit = page.locator(selector).last
            submit.wait_for(state="visible", timeout=20000)
            if submit.is_disabled():
                page.wait_for_timeout(3000)
            if submit.is_disabled():
                raise UploadError(
                    f"Tombol {effective_mode} masih nonaktif di TikTok Studio (cek waktu jadwal min +15 menit atau proses upload video)."
                )
            submit.click()
            page.wait_for_timeout(2000)

            # Tangani modal konfirmasi jika muncul (mis. copyright/content check)
            confirm_modal_btn = page.locator(
                '.TUXModal-overlay button:has-text("Continue"), '
                '.TUXModal-overlay button:has-text("Lanjutkan"), '
                '.TUXModal-overlay button:has-text("Schedule"), '
                '.TUXModal-overlay button:has-text("Post now")'
            ).last
            if confirm_modal_btn.count() and confirm_modal_btn.is_visible():
                confirm_modal_btn.click()
                page.wait_for_timeout(2000)

            # Verifikasi benar-benar meninggalkan halaman /upload atau muncul konfirmasi sukses
            confirmed = False
            for _ in range(15):
                if "/upload" not in page.url:
                    confirmed = True
                    break
                ok_banner = page.locator(
                    'text=/scheduled|terjadwal|berhasil|uploaded|Manage your posts|Kelola postingan/i'
                ).first
                if ok_banner.count() and ok_banner.is_visible():
                    confirmed = True
                    break
                page.wait_for_timeout(1000)

            if not confirmed:
                err_hint = ""
                for err_sel in ('[role="alert"]', '.TUXToast', '[class*="error"]', '[class*="Error"]'):
                    loc = page.locator(err_sel).first
                    if loc.count() and loc.is_visible():
                        txt = loc.inner_text().strip()
                        if txt:
                            err_hint = txt[:200]
                            break
                raise UploadError(
                    f"Submit {effective_mode} tidak terkonfirmasi (masih di {page.url}). "
                    + (f"Pesan TikTok: {err_hint}" if err_hint else "Cek screenshot log untuk detail.")
                )

            if not cdp_url:
                _save_state(context, target_session)

            if wanted_link and not link_ok:
                res_msg += " (peringatan: produk tidak ditemukan/gagal ditautkan di Etalase — disimpan sebagai DRAFT agar tidak tayang tanpa keranjang kuning)"
            if ai_label:
                res_msg += (
                    " (Label konten AI: aktif)"
                    if ai_label_ok
                    else " (Label konten AI: tidak ditemukan di UI)"
                )

            return {
                "status": res_status,
                "message": res_msg,
                "video": v_path.name,
                "post_mode": effective_mode,
                "scheduled_time": str(scheduled_time) if scheduled_time else None,
                "product_linked": link_ok,
                "ai_label_ok": ai_label_ok,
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
            if cdp_url:
                try:
                    page.close()
                except Exception:
                    pass
            else:
                browser.close()


def _parse_views_count(raw: str | None) -> int | None:
    """Ubah teks views TikTok (mis. '1.2K', '3,4M', '520') menjadi integer."""
    if not raw:
        return None
    txt = str(raw).strip().upper().replace(",", "")
    if not txt or txt in ("-", "–", "—", "N/A"):
        return None
    mult = 1
    if txt.endswith("K"):
        mult = 1_000
        txt = txt[:-1]
    elif txt.endswith("M"):
        mult = 1_000_000
        txt = txt[:-1]
    elif txt.endswith("B"):
        mult = 1_000_000_000
        txt = txt[:-1]
    try:
        return int(float(txt) * mult)
    except ValueError:
        return None


def fetch_tiktok_studio_posts(
    session_path: Path | str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """
    Baca daftar video di halaman Content TikTok Studio untuk verifikasi status tayang & views.
    """
    from playwright.sync_api import sync_playwright

    cdp_url = getattr(config, "TIKTOK_CHROME_CDP_URL", "").strip()
    target_session = Path(session_path) if session_path else SESSION_FILE
    if not (cdp_url and session_path is None):
        status = check_tiktok_login_status(target_session)
        if not status.get("logged_in"):
            raise UploadError(f"Sesi TikTok belum siap: {status.get('message')}")

    with sync_playwright() as p:
        if cdp_url and session_path is None:
            browser = p.chromium.connect_over_cdp(cdp_url)
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = context.new_page()
        else:
            browser, context = _new_context(p, storage_state=target_session)
            page = context.new_page()

        try:
            page.goto(
                "https://www.tiktok.com/tiktokstudio/content",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            page.wait_for_timeout(4000)
            if "login" in page.url.lower():
                raise UploadError("Sesi TikTok terputus. Silakan login ulang.")

            _dismiss_onboarding(page)

            items: list[dict[str, Any]] = page.evaluate(
                """(maxItems) => {
                    const rows = Array.from(
                        document.querySelectorAll('table tbody tr, [data-e2e="post-item"], [class*="post-row"], [class*="PostRow"]')
                    ).slice(0, maxItems);
                    return rows.map((row) => {
                        const text = (row.innerText || '').trim();
                        const link = row.querySelector('a[href*="/video/"]');
                        let videoId = null;
                        if (link && link.getAttribute('href')) {
                            const m = link.getAttribute('href').match(/\\/video\\/(\\d+)/);
                            if (m) videoId = m[1];
                        }
                        const captionEl = row.querySelector('[class*="title"], [class*="caption"], [class*="desc"], a[href*="/video/"]');
                        const caption = captionEl ? (captionEl.innerText || '').trim() : text.split('\\n')[0] || '';
                        const lower = text.toLowerCase();
                        const isScheduled = lower.includes('scheduled') || lower.includes('terjadwal');
                        const isDraft = lower.includes('draft') || lower.includes('draf');
                        const viewsEl = row.querySelector('[data-e2e*="view"], [class*="view"]');
                        let viewsRaw = viewsEl ? (viewsEl.innerText || '').trim() : '';
                        if (!viewsRaw) {
                            const cells = Array.from(row.querySelectorAll('td'));
                            for (const c of cells) {
                                const ct = (c.innerText || '').trim();
                                if (/^\\d+(?:[.,]\\d+)?[KMB]?$/i.test(ct)) {
                                    viewsRaw = ct;
                                    break;
                                }
                            }
                        }
                        return {
                            tiktok_video_id: videoId,
                            caption: caption,
                            status: isDraft ? 'draft' : (isScheduled ? 'scheduled' : 'posted'),
                            views_raw: viewsRaw,
                        };
                    });
                }""",
                limit,
            )

            results: list[dict[str, Any]] = []
            for it in items or []:
                results.append(
                    {
                        "tiktok_video_id": it.get("tiktok_video_id"),
                        "caption": (it.get("caption") or "").strip(),
                        "status": it.get("status") or "posted",
                        "views": _parse_views_count(it.get("views_raw")),
                    }
                )
            return results
        except UploadError:
            raise
        except Exception as e:
            raise UploadError(f"Gagal membaca daftar konten TikTok Studio: {e}") from e
        finally:
            if cdp_url:
                try:
                    page.close()
                except Exception:
                    pass
            else:
                browser.close()
