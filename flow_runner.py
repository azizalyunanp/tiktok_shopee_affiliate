from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import textwrap
import time
from pathlib import Path
from typing import Any, Callable

import httpx

import config
from models import GenerationError, ValidationError
import services

logger = logging.getLogger(__name__)


def check_flow_status() -> dict[str, Any]:
    """Cek status koneksi Google Flow Connector."""
    cmd = ["flow-auto", "status", "--site", "flow", "--json"]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
        )
        stdout = proc.stdout.strip()
        # Cari objek JSON di dalam output
        start = stdout.find("{")
        end = stdout.rfind("}")
        if start != -1 and end != -1 and end > start:
            data = json.loads(stdout[start : end + 1])
            is_connected = bool(data.get("extensionConnected"))
            is_logged_in = bool(data.get("loggedIn"))
            is_tab_visible = bool(data.get("grokVisible"))
            paused_reason = data.get("pausedReason")

            return {
                "installed": True,
                "connected": is_connected,
                "logged_in": is_logged_in,
                "tab_visible": is_tab_visible,
                "paused_reason": paused_reason,
                "plan": data.get("plan", "free"),
                "usage": data.get("usage", {}),
                "limits": data.get("limits", {}),
                "ready": is_connected and is_logged_in,
                "raw": data,
            }
    except FileNotFoundError:
        return {
            "installed": False,
            "connected": False,
            "logged_in": False,
            "tab_visible": False,
            "ready": False,
            "error": "flow-auto CLI belum terpasang di sistem PATH.",
        }
    except Exception as e:
        logger.warning("Error saat cek status flow-auto: %s", e)
        return {
            "installed": True,
            "connected": False,
            "logged_in": False,
            "tab_visible": False,
            "ready": False,
            "error": str(e),
        }

    return {
        "installed": True,
        "connected": False,
        "logged_in": False,
        "tab_visible": False,
        "ready": False,
        "error": "Gagal membaca output status dari flow-auto.",
    }


def format_flow_prompt_text(flow_prompt: Any) -> str:
    """Ubah objek flow_prompt menjadi teks deskripsi terstruktur untuk Google Flow / Veo."""
    if isinstance(flow_prompt, str):
        return flow_prompt.strip()

    if not isinstance(flow_prompt, dict):
        return str(flow_prompt)

    parts: list[str] = []
    ref_instr = flow_prompt.get("reference_image_instruction")
    if ref_instr:
        parts.append(str(ref_instr))

    subject = flow_prompt.get("subject")
    if subject:
        parts.append(str(subject))

    env = flow_prompt.get("environment")
    if env:
        parts.append(f"Setting: {env}")

    motion = flow_prompt.get("motion")
    if motion:
        parts.append(f"Motion: {motion}")

    camera = flow_prompt.get("camera")
    if camera:
        parts.append(f"Camera: {camera}")

    lighting = flow_prompt.get("lighting")
    if lighting:
        parts.append(f"Lighting: {lighting}")

    style = flow_prompt.get("style")
    if style:
        parts.append(f"Style: {style}")

    parts.append(
        "100% faceless, no human faces visible, clear view of physical product only, "
        "no external promo banners, no infographic text, no marketing badges or collage boxes from reference image, "
        "no fingers obscuring label, cinematic 9:16 vertical video."
    )
    return ". ".join(p.rstrip(". ") for p in parts if p)


_ELEVENLABS_CREDITS_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def estimate_voiceover_credits(plan: dict[str, Any]) -> int:
    """Hitung estimasi credit ElevenLabs (1 karakter = 1 credit) dari naskah voiceover semua scene."""
    if not isinstance(plan, dict) or not plan.get("has_voiceover"):
        return 0
    total = 0
    for sc in plan.get("scenes") or []:
        if isinstance(sc, dict):
            vo = " ".join(str(sc.get("voiceover") or "").split())
            total += len(vo)
    if total == 0 and plan.get("voiceover_full"):
        total = len(" ".join(str(plan.get("voiceover_full") or "").split()))
    return total


def get_elevenlabs_credits(force_refresh: bool = False) -> dict[str, Any]:
    """Ambil sisa credit akun ElevenLabs (cache 30 detik agar UI tetap cepat)."""
    now = time.monotonic()
    cached = _ELEVENLABS_CREDITS_CACHE.get("data")
    if not force_refresh and cached is not None and (now - float(_ELEVENLABS_CREDITS_CACHE.get("ts", 0.0))) < 30.0:
        return cached

    try:
        api_key = config.get_elevenlabs_api_key()
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    try:
        resp = httpx.get(
            "https://api.elevenlabs.io/v1/user/subscription",
            headers={"xi-api-key": api_key},
            timeout=10,
        )
        if resp.status_code != 200:
            return {"ok": False, "error": f"HTTP {resp.status_code}"}
        d = resp.json()
        used = int(d.get("character_count") or 0)
        limit = int(d.get("character_limit") or 0)
        res = {
            "ok": True,
            "tier": str(d.get("tier") or "free"),
            "used": used,
            "limit": limit,
            "remaining": max(0, limit - used),
        }
        _ELEVENLABS_CREDITS_CACHE["ts"] = now
        _ELEVENLABS_CREDITS_CACHE["data"] = res
        return res
    except Exception as e:
        return {"ok": False, "error": str(e)}


def extract_last_frame(video_path: Path, output_image_path: Path) -> Path:
    """Ekstrak frame terakhir dari video mp4 menggunakan ffmpeg untuk dijadikan start frame scene berikutnya."""
    output_image_path.parent.mkdir(parents=True, exist_ok=True)
    # -sseof -0.5 mengambil frame 0.5 detik sebelum video selesai
    cmd = [
        "ffmpeg",
        "-y",
        "-sseof",
        "-0.5",
        "-i",
        str(video_path),
        "-update",
        "1",
        "-q:v",
        "2",
        str(output_image_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode == 0 and output_image_path.exists() and output_image_path.stat().st_size > 0:
        return output_image_path
    
    # Fallback jika -sseof gagal: ambil frame pertama atau frame biasa
    cmd_fallback = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-vframes",
        "1",
        "-q:v",
        "2",
        str(output_image_path),
    ]
    proc2 = subprocess.run(cmd_fallback, capture_output=True, text=True, timeout=30)
    if proc2.returncode == 0 and output_image_path.exists() and output_image_path.stat().st_size > 0:
        return output_image_path

    raise GenerationError(f"Gagal mengekstrak last frame dari video: {video_path}")


_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def _has_image_magic(path: Path) -> bool:
    try:
        header = path.open("rb").read(12)
    except OSError:
        return False
    return (
        header[:3] == b"\xff\xd8\xff"
        or header[:8] == b"\x89PNG\r\n\x1a\n"
        or (header[:4] == b"RIFF" and header[8:12] == b"WEBP")
        or header[:6] in (b"GIF87a", b"GIF89a")
    )


_NECK_DOWN_HINTS = (
    "neck-down",
    "neck down",
    "leher-ke-bawah",
    "leher ke bawah",
    "torso-to-knees",
    "torso to knees",
    "shoulders down",
    "shoulders-down",
    "bahu ke bawah",
    "from the neck",
    "dari leher",
    "below chin",
    "below the chin",
    "di bawah dagu",
)


def _needs_neck_down_crop(flow_prompt: Any) -> bool:
    """Deteksi apakah prompt menginstruksikan framing neck-down (foto referensi bermodel)."""
    text = format_flow_prompt_text(flow_prompt).lower()
    return any(hint in text for hint in _NECK_DOWN_HINTS)


def _crop_neck_down_image(src_path: Path, product_id: int, top_ratio: float = 0.28) -> Path:
    """Potong bagian atas (kepala/wajah) lalu sesuaikan rasio ke 9:16 agar Flow tidak outpaint wajah."""
    cache_dir = config.VIDEOS_DIR / str(product_id) / "_ref_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_path = cache_dir / f"{src_path.stem}_neckdown_916{src_path.suffix}"
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path

    keep_ratio = max(0.4, min(0.95, 1.0 - top_ratio))
    vf = (
        f"crop=iw:ih*{keep_ratio:.2f}:0:ih*{top_ratio:.2f},"
        "crop='min(iw,ih*9/16)':ih:(iw-out_w)/2:0"
    )
    cmd = ["ffmpeg", "-y", "-i", str(src_path), "-vf", vf, "-q:v", "2", str(out_path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0:
            logger.info("Auto-crop neck-down referensi %s -> %s", src_path.name, out_path.name)
            return out_path
        logger.warning("Gagal auto-crop neck-down %s: %s", src_path.name, (proc.stderr or "")[:200])
    except Exception as e:
        logger.warning("Error auto-crop neck-down %s: %s", src_path.name, e)
    return src_path


def _resolve_reference_image(product_id: int, ref_img_name: str | None) -> Path | None:
    """Cari file gambar referensi yang valid; jika tidak ada/rusak, fallback ke gambar berikutnya (mis. 02.jpg)."""
    prod_dir = (config.IMAGES_DIR / str(product_id)).resolve()
    if not prod_dir.exists() or not prod_dir.is_dir():
        return None

    candidates = sorted(
        p for p in prod_dir.iterdir()
        if p.is_file() and p.suffix.lower() in _IMAGE_EXTS and p.stat().st_size > 0
    )
    if not candidates:
        return None

    if ref_img_name:
        primary = (prod_dir / ref_img_name).resolve()
        if primary.exists() and primary.is_file() and primary.stat().st_size > 0:
            if _has_image_magic(primary):
                return primary
            for c in candidates:
                if c != primary and _has_image_magic(c):
                    logger.warning("Gambar referensi %s tidak valid, fallback ke %s", primary.name, c.name)
                    return c
            return primary

    for c in candidates:
        if _has_image_magic(c):
            logger.warning("Gambar referensi %s tidak ditemukan, fallback ke %s", ref_img_name, c.name)
            return c

    logger.warning("Gambar referensi %s tidak ditemukan, fallback ke %s", ref_img_name, candidates[0].name)
    return candidates[0]


def build_scene_args(
    scene: dict[str, Any],
    product_id: int,
    folder_name: str,
    model: str = "omni-flash",
    chained_image_path: Path | None = None,
    hero_image_path: Path | None = None,
    hero_asset_name: str | None = None,
) -> list[str]:
    """Bangun argumen baris perintah flow-auto generate create untuk satu scene."""
    scene_no = scene.get("scene_no", 1)
    duration = scene.get("duration_sec", 6)
    # Clamp duration untuk omni-flash (3-15)
    duration = max(3, min(15, duration))

    vis_type = scene.get("visual_type", "ai_clip")
    ref_img_name = scene.get("reference_image")

    prompt_text = format_flow_prompt_text(scene.get("flow_prompt", ""))

    ref_img_path: Path | None = chained_image_path
    if not ref_img_path and vis_type == "product_photo":
        ref_img_path = _resolve_reference_image(product_id, ref_img_name)
        if ref_img_path and _needs_neck_down_crop(scene.get("flow_prompt", "")):
            ref_img_path = _crop_neck_down_image(ref_img_path, product_id)

    if ref_img_path:
        # Gunakan flow-ingredients-to-video alih-alih flow-frame-to-video
        # agar tidak gagal mencari slot start/end frame pada antarmuka Flow model terbaru
        mode = "flow-ingredients-to-video"
        if hero_asset_name and (chained_image_path is None or chained_image_path == hero_image_path):
            image_args = ["--asset", hero_asset_name]
        else:
            image_args = ["--image", str(ref_img_path)]
            if (
                chained_image_path is not None
                and hero_image_path is not None
                and hero_image_path != chained_image_path
            ):
                if hero_asset_name:
                    image_args.extend(["--asset", hero_asset_name])
                else:
                    image_args.append(str(hero_image_path))
        cmd = [
            "flow-auto",
            "generate",
            "create",
            mode,
            "--prompt",
            prompt_text,
            *image_args,
            "--model",
            model,
            "--aspect-ratio",
            "9:16",
            "--resolution",
            "720p",
            "--duration",
            str(duration),
            "--outputs",
            "1",
            "--index",
            str(scene_no),
            "--folder",
            folder_name,
        ]
    else:
        mode = "flow-text-to-video"
        cmd = [
            "flow-auto",
            "generate",
            "create",
            mode,
            "--prompt",
            prompt_text,
            "--model",
            model,
            "--aspect-ratio",
            "9:16",
            "--resolution",
            "720p",
            "--duration",
            str(duration),
            "--outputs",
            "1",
            "--index",
            str(scene_no),
            "--folder",
            folder_name,
        ]

    return cmd


_FONT_CANDIDATES = (
    Path("/usr/share/fonts/noto/NotoSans-Bold.ttf"),
    Path("/usr/share/fonts/liberation/LiberationSans-Bold.ttf"),
    Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
)


def _escape_ffmpeg_path(p: Path) -> str:
    return str(p).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def burn_scene_text(video_path: Path, text: str, output_path: Path) -> Path:
    """Bakar teks on_screen_text ke klip video via ffmpeg drawtext (posisi aman di atas Keranjang Kuning)."""
    cleaned = " ".join(text.split())
    if not cleaned:
        shutil.copy2(video_path, output_path)
        return output_path

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wrapped = textwrap.fill(cleaned, width=28)
    text_file = output_path.with_suffix(".txt")
    text_file.write_text(wrapped, encoding="utf-8")

    font_opt = ""
    for fp in _FONT_CANDIDATES:
        if fp.exists():
            font_opt = f"fontfile='{_escape_ffmpeg_path(fp)}':"
            break

    vf = (
        f"drawtext={font_opt}"
        f"textfile='{_escape_ffmpeg_path(text_file)}':"
        "text_align=center:fontcolor=white:fontsize=h*0.032:"
        "box=1:boxcolor=black@0.6:boxborderw=12:"
        "x=(w-text_w)/2:y=h*0.76-text_h/2:line_spacing=8"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "20",
        "-c:a",
        "copy",
        str(output_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            return output_path
        raise GenerationError(f"ffmpeg drawtext gagal: {proc.stderr.strip()}")
    finally:
        text_file.unlink(missing_ok=True)


def burn_timed_texts(
    video_path: Path,
    timed_items: list[tuple[float, float, str]],
    output_path: Path,
) -> Path:
    """Bakar beberapa on_screen_text bergantian sesuai rentang waktu (start, end, text) dalam 1 pass."""
    clean_items = [(s, e, " ".join(t.split())) for s, e, t in timed_items if " ".join(t.split())]
    if not clean_items:
        shutil.copy2(video_path, output_path)
        return output_path

    output_path.parent.mkdir(parents=True, exist_ok=True)
    font_opt = ""
    for fp in _FONT_CANDIDATES:
        if fp.exists():
            font_opt = f"fontfile='{_escape_ffmpeg_path(fp)}':"
            break

    tmp_files: list[Path] = []
    filters: list[str] = []
    try:
        for i, (start_s, end_s, txt) in enumerate(clean_items):
            tf = output_path.with_name(f"{output_path.stem}_t{i}.txt")
            tf.write_text(textwrap.fill(txt, width=28), encoding="utf-8")
            tmp_files.append(tf)
            filters.append(
                f"drawtext={font_opt}"
                f"textfile='{_escape_ffmpeg_path(tf)}':"
                "text_align=center:fontcolor=white:fontsize=h*0.032:"
                "box=1:boxcolor=black@0.6:boxborderw=12:"
                "x=(w-text_w)/2:y=h*0.76-text_h/2:line_spacing=8:"
                f"enable='between(t,{start_s:.2f},{end_s:.2f})'"
            )

        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-vf",
            ",".join(filters),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-c:a",
            "copy",
            str(output_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            return output_path
        raise GenerationError(f"ffmpeg timed drawtext gagal: {proc.stderr.strip()}")
    finally:
        for tf in tmp_files:
            tf.unlink(missing_ok=True)


def _get_cached_staged_asset(product_id: int) -> str | None:
    """Baca Flow label asset dari staging hero yang sudah pernah di-generate di project."""
    asset_file = config.VIDEOS_DIR / str(product_id) / "staged_hero_asset.txt"
    if not asset_file.exists():
        return None
    label = asset_file.read_text(encoding="utf-8").strip()
    return label or None


def _lookup_flow_asset_label(job_id: str | None = None, file_path: Path | None = None) -> str | None:
    """Ambil Flow label asset dari `flow-auto generate list --json`."""
    try:
        proc = subprocess.run(
            ["flow-auto", "generate", "list", "--json"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        raw = proc.stdout
        idx = raw.find("[")
        if idx < 0:
            return None
        items = json.loads(raw[idx:])
        target_name = file_path.name if file_path else None
        for it in items:
            if not isinstance(it, dict):
                continue
            if job_id and it.get("id") != job_id:
                continue
            files = it.get("files") or []
            for f in files:
                if not isinstance(f, dict):
                    continue
                lbl = str(f.get("label") or "").strip()
                if not lbl:
                    continue
                if job_id or (target_name and str(f.get("path") or "").endswith(target_name)):
                    return lbl
    except Exception as e:
        logger.debug("Gagal membaca Flow label asset: %s", e)
    return None


def stage_hero_image(
    hero_path: Path,
    product_id: int,
    version: int,
    scene1_prompt: Any,
    folder_name: str,
    downloads_dir: Path,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Tahap 1 (2-Stage): bersihkan & posisikan produk rapi di 9:16 via flow-image-to-image (nano-banana-2)."""
    product_dir = config.VIDEOS_DIR / str(product_id)
    product_dir.mkdir(parents=True, exist_ok=True)
    target_dir = product_dir / f"v{version}"
    target_dir.mkdir(parents=True, exist_ok=True)
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        cached = product_dir / f"staged_hero{ext}"
        if cached.exists() and cached.stat().st_size > 0:
            return cached
        legacy_cached = target_dir / f"staged_hero{ext}"
        if legacy_cached.exists() and legacy_cached.stat().st_size > 0:
            shutil.copy2(legacy_cached, cached)
            return cached

    subject = ""
    setting = ""
    if isinstance(scene1_prompt, dict):
        subject = str(scene1_prompt.get("subject") or "").strip()
        setting = str(scene1_prompt.get("environment") or "").strip()

    staging_prompt = (
        f"Isolate ONLY the physical product from the reference image ({subject or 'the product'}), "
        "preserving its exact shape, fabric/material texture, colors, print, and brand label on the product itself. "
        "Remove any store logo watermark in corners, promotional text, price badges, or collage frames. "
        "Stage the product neatly and naturally in a warm, lived-in luxury lifestyle 9:16 vertical aesthetic "
        f"({setting or 'warm veined marble or natural oak tabletop inside a cozy upscale room with soft warm ambient lamp glow and natural daylight, shallow depth of field bokeh background'}): "
        "if it is clothing/shirt/outerwear, match the natural presentation of the reference photo cleanly "
        "(if folded or flat-lay, spread it completely flat and smooth without messy wrinkles on a clean light wooden tabletop or warm neutral linen surface; "
        "if already on a hanger, display it neatly on a minimalist wooden hanger against a warm aesthetic bedroom backdrop; "
        "if worn by a person, frame cleanly neck-down without any head or face); "
        "if it is a bottle/skincare/homeware/gadget, place it upright on a warm marble or wooden surface with subtle tasteful lifestyle depth in the blurred background. "
        "Photorealistic 9:16 vertical editorial product photography, rich natural shadows, zero human faces."
    )

    msg = "Tahap 1/2: Menata ulang foto produk 9:16 yang bersih (nano-banana-2)..."
    logger.info(msg)
    if progress_cb:
        progress_cb(msg)

    before_imgs = set(downloads_dir.glob("*")) if downloads_dir.exists() else set()
    args = [
        "flow-auto",
        "generate",
        "create",
        "flow-image-to-image",
        "--prompt",
        staging_prompt,
        "--image",
        str(hero_path),
        "--model",
        "nano-banana-2",
        "--aspect-ratio",
        "9:16",
        "--outputs",
        "1",
        "--index",
        "99",
        "--folder",
        folder_name,
    ]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            logger.warning("Gagal submit staging image, pakai foto asli: %s", proc.stderr[:200])
            return hero_path

        wait_start = time.time()
        found_img: Path | None = None
        while time.time() - wait_start < 180:
            if downloads_dir.exists():
                imgs = sorted(
                    p for p in downloads_dir.iterdir()
                    if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and p.stat().st_size > 0
                )
                tagged = [p for p in imgs if p.name.startswith("99 -") or p.name.startswith("image_99")]
                if tagged:
                    found_img = tagged[-1]
                    break
                new_imgs = [p for p in imgs if p not in before_imgs]
                if new_imgs:
                    found_img = new_imgs[-1]
                    break
            time.sleep(3)

        if found_img:
            dest = product_dir / f"staged_hero{found_img.suffix.lower()}"
            shutil.copy2(found_img, dest)
            job_id = None
            for token in (proc.stdout or "").split():
                if len(token) == 36 and token.count("-") == 4:
                    job_id = token
                    break
            label = _lookup_flow_asset_label(job_id=job_id, file_path=found_img)
            if label:
                (product_dir / "staged_hero_asset.txt").write_text(label, encoding="utf-8")
                logger.info("Staging foto produk selesai: %s (asset Flow: %s)", dest.name, label)
            else:
                logger.info("Staging foto produk selesai: %s", dest.name)
            return dest
        logger.warning("Timeout staging foto produk, lanjut pakai foto asli.")
    except Exception as e:
        logger.warning("Error staging foto produk, lanjut pakai foto asli: %s", e)
    return hero_path


def build_single_clip_prompt(plan: dict[str, Any], duration_sec: int = 15) -> str:
    """Gabungkan plan multi-scene menjadi satu instruksi video utuh kontinu untuk omni-flash."""
    scenes = plan.get("scenes") or []
    s1_fp = scenes[0].get("flow_prompt", {}) if scenes else {}
    subject = s1_fp.get("subject", "") if isinstance(s1_fp, dict) else ""
    env = s1_fp.get("environment", "") if isinstance(s1_fp, dict) else ""
    lighting = s1_fp.get("lighting", "") if isinstance(s1_fp, dict) else ""
    style = s1_fp.get("style", "") if isinstance(s1_fp, dict) else ""
    dur = max(3, min(15, int(duration_sec or 15)))

    # Ambil variasi aksi & kamera dari scene-scene di plan agar tiap versi video tidak kembar
    action_beats: list[str] = []
    for sc in scenes[:4]:
        fp = sc.get("flow_prompt") if isinstance(sc, dict) else None
        if not isinstance(fp, dict):
            continue
        act = str(fp.get("action") or "").strip()
        cam = str(fp.get("camera") or "").strip()
        beat = ", ".join(p for p in (act, cam) if p)
        if beat and beat not in action_beats:
            action_beats.append(beat)

    if action_beats:
        beats_text = " -> ".join(action_beats[:3])
        motion_desc = (
            "Camera & Motion: Smooth continuous single-take 9:16 vertical UGC-luxury video in three seamless phases "
            f"inspired by: {beats_text}. "
            "Include a graceful hands-only presenter gesture (one forearm in a neat knit or shirt sleeve entering gently from the side to present, point toward, or lightly touch the product without covering the front label). "
            "Shallow depth of field with warm softly blurred interior background, steady fluid motion, no sudden cuts, no morphing of product details"
        )
    else:
        motion_desc = (
            "Camera & Motion: Smooth continuous single-take 9:16 vertical UGC-luxury video in three seamless phases — "
            "start with a gentle push-in revealing the full product on a warm aesthetic surface, "
            "continue with a graceful hands-only presenter gesture (one forearm in a neat sleeve entering from the side to present and highlight texture/details without blocking the label), "
            "and finish with a slow cinematic pull-back under warm ambient light and soft background bokeh. "
            "Steady fluid motion, no sudden cuts, no jerky jumps, no morphing of product details"
        )

    parts = [
        "Preserve the exact physical product, colors, print, and label from the staged reference image unchanged.",
        subject or "Product showcase.",
        f"Setting: {env}" if env else "Setting: Warm lived-in upscale interior with marble or natural wood surface and soft bokeh background.",
        f"Lighting: {lighting}" if lighting else "Lighting: Warm natural daylight blended with soft cozy interior lamp glow.",
        f"Style: {style}" if style else "Style: Aesthetic UGC TikTok affiliate commercial, realistic textures, shallow depth of field.",
        motion_desc,
        f"100% faceless (only wrist/forearm hand gesture allowed, zero faces or heads visible), no external promo banners, no infographic text, cinematic 720p 9:16 vertical video, generate {dur}s video",
    ]
    return ". ".join(p.rstrip(". ") for p in parts if p)


def synthesize_voiceover_elevenlabs(
    text: str,
    output_path: Path,
    voice_id: str | None = None,
    model_id: str | None = None,
) -> Path:
    """Generate audio MP3 voiceover Bahasa Indonesia via ElevenLabs TTS REST API."""
    cleaned = " ".join(text.split())
    if not cleaned:
        raise ValidationError("Teks voiceover kosong.")

    api_key = config.get_elevenlabs_api_key()
    vid = (voice_id or config.ELEVENLABS_VOICE_ID).strip()
    mid = (model_id or config.ELEVENLABS_MODEL_ID).strip()

    url = f"https://api.elevenlabs.io/v1/text-to-speech/{vid}"
    resp = httpx.post(
        url,
        params={"output_format": "mp3_44100_128"},
        headers={"xi-api-key": api_key, "Content-Type": "application/json"},
        json={
            "text": cleaned,
            "model_id": mid,
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
        },
        timeout=60,
    )
    if resp.status_code != 200:
        raise GenerationError(f"ElevenLabs TTS gagal ({resp.status_code}): {resp.text[:300]}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(resp.content)
    return output_path


def _normalize_indonesian_tts_text(text: str) -> str:
    """Rapikan singkatan umum agar pelafalan Indonesia pada Gemini TTS tetap natural."""
    out = " ".join(text.split())
    replacements = {
        r"\bBPOM\b": "Be Pom",
        r"\bSPF\b": "Es Pe Ef",
        r"\bUV\b": "Yu Vi",
        r"\bTWS\b": "Te We Es",
        r"\bLED\b": "El I Di",
    }
    for pat, repl in replacements.items():
        out = re.sub(pat, repl, out)
    return out


def synthesize_voiceover_gemini(
    text: str,
    output_path: Path,
    voice_name: str | None = None,
    model_id: str | None = None,
) -> Path:
    """Generate audio MP3 voiceover Bahasa Indonesia via Google AI Studio (Gemini TTS REST API)."""
    import base64

    cleaned = _normalize_indonesian_tts_text(text)
    if not cleaned:
        raise ValidationError("Teks voiceover kosong.")

    api_key = config.get_gemini_api_key()
    vname = (voice_name or config.GEMINI_TTS_VOICE).strip() or "Kore"
    mid = (model_id or config.GEMINI_TTS_MODEL).strip() or "gemini-2.5-flash-preview-tts"

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{mid}:generateContent"
    resp = httpx.post(
        url,
        params={"key": api_key},
        headers={"Content-Type": "application/json"},
        json={
            "contents": [
                {
                    "parts": [
                        {
                            "text": cleaned,
                        }
                    ]
                }
            ],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "languageCode": "id-ID",
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": vname},
                    }
                },
            },
        },
        timeout=60,
    )
    if resp.status_code != 200:
        raise GenerationError(f"Gemini TTS gagal ({resp.status_code}): {resp.text[:300]}")

    data = resp.json()
    try:
        part = data["candidates"][0]["content"]["parts"][0]["inlineData"]
        audio_bytes = base64.b64decode(part["data"])
        mime_type = str(part.get("mimeType") or "").lower()
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise GenerationError(f"Respons audio Gemini TTS tidak valid: {e}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if "mp3" in mime_type or "mpeg" in mime_type:
        output_path.write_bytes(audio_bytes)
        return output_path

    # Gemini TTS mengembalikan raw PCM s16le 24kHz mono -> konversi ke MP3
    pcm_path = output_path.with_suffix(".pcm")
    pcm_path.write_bytes(audio_bytes)
    try:
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "s16le",
            "-ar",
            "24000",
            "-ac",
            "1",
            "-i",
            str(pcm_path),
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(output_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            return output_path
        raise GenerationError(f"Konversi PCM Gemini TTS ke MP3 gagal: {proc.stderr.strip()}")
    finally:
        pcm_path.unlink(missing_ok=True)


def synthesize_voiceover(text: str, output_path: Path) -> Path:
    """Pilih penyedia TTS aktif (elevenlabs atau gemini) berdasarkan config."""
    if config.get_tts_provider() == "gemini":
        return synthesize_voiceover_gemini(text, output_path)
    return synthesize_voiceover_elevenlabs(text, output_path)


def _has_audio_stream(path: Path) -> bool:
    """Cek apakah file media memiliki audio stream via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a",
        "-show_entries",
        "stream=codec_type",
        "-of",
        "csv=p=0",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except Exception:
        return False


def _get_media_duration(path: Path) -> float:
    """Ambil durasi file video/audio dalam detik menggunakan ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if proc.returncode == 0:
        try:
            return float(proc.stdout.strip())
        except ValueError:
            pass
    return 0.0


def _get_video_fps(path: Path, default: int = 30) -> int:
    """Ambil FPS asli video via ffprobe agar merge tidak memicu judder konversi FPS."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=r_frame_rate",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if proc.returncode == 0 and proc.stdout.strip():
            raw = proc.stdout.strip().splitlines()[0]
            if "/" in raw:
                num, den = raw.split("/", 1)
                val = float(num) / max(1.0, float(den))
            else:
                val = float(raw)
            fps = int(round(val))
            if 12 <= fps <= 60:
                return fps
    except Exception:
        pass
    return default


def attach_voiceover_to_clip(video_path: Path, audio_path: Path, output_path: Path) -> Path:
    """Ganti audio klip video dengan voiceover tanpa memotong suara (perpanjang frame terakhir bila perlu)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    vid_dur = _get_media_duration(video_path)
    aud_dur = _get_media_duration(audio_path)

    af_parts: list[str] = []
    extra_pad = 0.0
    if vid_dur > 0 and aud_dur > vid_dur:
        if aud_dur <= vid_dur * 1.20:
            tempo = max(1.0, aud_dur / vid_dur)
            af_parts.append(f"atempo={tempo:.3f}")
        else:
            af_parts.append("atempo=1.150")
            extra_pad = max(0.0, (aud_dur / 1.15) - vid_dur + 0.15)
    af_parts.append("apad")

    cmd: list[str] = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
    ]
    if extra_pad > 0.05:
        cmd.extend(["-filter:v", f"tpad=stop_mode=clone:stop_duration={extra_pad:.3f}"])
        v_codec_args = ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p"]
    else:
        v_codec_args = ["-c:v", "copy"]

    cmd.extend([
        "-filter:a",
        ",".join(af_parts),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        *v_codec_args,
        "-c:a",
        "aac",
        "-ar",
        "44100",
        "-b:a",
        "128k",
        "-shortest",
        str(output_path),
    ])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
        return output_path
    raise GenerationError(f"ffmpeg attach voiceover gagal: {proc.stderr.strip()}")


def merge_scene_videos(
    video_paths: list[Path],
    output_path: Path,
    scene_texts: list[str | None] | None = None,
    scene_voiceovers: list[str | None] | None = None,
) -> Path:
    """Gabungkan beberapa klip video scene menjadi satu video final utuh (opsional burn teks & voiceover)."""
    if not video_paths:
        raise GenerationError("Tidak ada video yang dapat digabungkan.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    burned_dir = output_path.parent / "_burned_tmp"
    clips_to_merge: list[Path] = []

    tts_provider = config.get_tts_provider()
    use_voiceover = bool(scene_voiceovers and any((v or "").strip() for v in scene_voiceovers))
    if use_voiceover:
        try:
            if tts_provider == "gemini":
                config.get_gemini_api_key()
            else:
                config.get_elevenlabs_api_key()
        except ValueError as e:
            logger.warning("Mode voiceover dilewati: %s", e)
            use_voiceover = False

    try:
        need_tmp = (config.FLOW_BURN_TEXT and bool(scene_texts)) or use_voiceover
        if need_tmp:
            burned_dir.mkdir(parents=True, exist_ok=True)
            for idx, vp in enumerate(video_paths):
                cur_clip = vp
                if config.FLOW_BURN_TEXT and scene_texts:
                    txt = (scene_texts[idx] if idx < len(scene_texts) else "") or ""
                    if txt.strip():
                        burned_clip = burned_dir / f"burned_{idx:02d}.mp4"
                        try:
                            cur_clip = burn_scene_text(cur_clip, txt, burned_clip)
                        except Exception as e:
                            logger.warning("Gagal burn teks di scene #%s, pakai klip polos: %s", idx + 1, e)

                if use_voiceover and scene_voiceovers:
                    vo_txt = (scene_voiceovers[idx] if idx < len(scene_voiceovers) else "") or ""
                    if vo_txt.strip():
                        mp3_path = burned_dir / f"vo_{idx:02d}.mp3"
                        vo_clip = burned_dir / f"vo_{idx:02d}.mp4"
                        try:
                            synthesize_voiceover(vo_txt, mp3_path)
                            cur_clip = attach_voiceover_to_clip(cur_clip, mp3_path, vo_clip)
                        except Exception as e:
                            logger.warning("Gagal tambah voiceover di scene #%s: %s", idx + 1, e)

                clips_to_merge.append(cur_clip)
        else:
            clips_to_merge = list(video_paths)

        if len(clips_to_merge) == 1:
            shutil.copy2(clips_to_merge[0], output_path)
            return output_path

        # Gabungkan dengan ffmpeg xfade (crossfade 0.3s) + re-encode seragam agar transisi mulus
        has_audio_flags = [_has_audio_stream(vp) for vp in clips_to_merge]
        any_audio = any(has_audio_flags)
        durations = [max(0.8, _get_media_duration(vp) or 5.0) for vp in clips_to_merge]
        target_fps = _get_video_fps(clips_to_merge[0], default=30)
        fade = min(0.3, min(durations) * 0.4)

        filter_parts: list[str] = []
        ffmpeg_inputs: list[str] = []
        for idx, vp in enumerate(clips_to_merge):
            ffmpeg_inputs.extend(["-i", str(vp)])
            filter_parts.append(
                f"[{idx}:v]fps={target_fps},scale=720:1280:force_original_aspect_ratio=decrease,"
                f"pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setpts=PTS-STARTPTS[v{idx}]"
            )
            if any_audio:
                if has_audio_flags[idx]:
                    filter_parts.append(
                        f"[{idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,aresample=async=1,asetpts=PTS-STARTPTS[a{idx}]"
                    )
                else:
                    filter_parts.append(
                        f"anullsrc=channel_layout=stereo:sample_rate=44100:d={durations[idx]:.3f}[a{idx}]"
                    )

        n = len(clips_to_merge)
        cur_v = "v0"
        cur_a = "a0"
        offset = durations[0] - fade
        for idx in range(1, n):
            out_v = "vout" if idx == n - 1 else f"vx{idx}"
            filter_parts.append(
                f"[{cur_v}][v{idx}]xfade=transition=fade:duration={fade:.3f}:offset={max(0.1, offset):.3f}[{out_v}]"
            )
            cur_v = out_v
            if any_audio:
                out_a = "aout" if idx == n - 1 else f"ax{idx}"
                filter_parts.append(
                    f"[{cur_a}][a{idx}]acrossfade=d={fade:.3f}:c1=tri:c2=tri[{out_a}]"
                )
                cur_a = out_a
            offset += durations[idx] - fade

        filter_complex = ";".join(filter_parts)

        ffmpeg_cmd = [
            "ffmpeg",
            "-y",
            *ffmpeg_inputs,
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            *(["-map", "[aout]", "-c:a", "aac", "-b:a", "128k"] if any_audio else []),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
        try:
            proc = subprocess.run(ffmpeg_cmd, capture_output=True, text=True, timeout=240)
            if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
                return output_path
            logger.warning("ffmpeg xfade gagal: %s", proc.stderr.strip()[:300])
        except Exception as e:
            logger.warning("ffmpeg xfade error: %s", e)

        # Fallback: flow-auto merge
        cmd = ["flow-auto", "merge", "-o", str(output_path)] + [str(p) for p in clips_to_merge]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
                return output_path
        except Exception as e:
            logger.warning("flow-auto merge gagal: %s", e)

        raise GenerationError("Gagal menggabungkan file video klip scene.")
    finally:
        shutil.rmtree(burned_dir, ignore_errors=True)


def render_video_plan_flow(
    product_id: int,
    version: int | None = None,
    model: str = "omni-flash",
    db_path: Path | str | None = None,
    progress_cb: Callable[[str], None] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Kirim seluruh scene prompt plan ke Google Flow via Flow Connector CLI dengan rantai Last-Frame Anchor."""
    import time

    status = check_flow_status()
    if not status.get("installed"):
        raise GenerationError("CLI flow-auto belum terpasang. Jalankan 'npm install -g flow-connector-cli'.")

    if not status.get("connected"):
        raise GenerationError(
            "Ekstensi Flow Connector belum terhubung. Pastikan Chrome aktif dan tab https://flow.google.com terbuka."
        )

    prompt_rec = services.get_prompt(product_id, version=version, db_path=db_path)
    if not prompt_rec:
        raise ValidationError(f"Prompt plan untuk produk #{product_id} tidak ditemukan.")

    plan = prompt_rec.get("plan", {})
    scenes = plan.get("scenes", [])
    if not scenes:
        raise ValidationError("Prompt plan tidak memiliki daftar scene.")

    ver = prompt_rec["version"]
    folder_name = f"bot_affiliate_p{product_id}_v{ver}"
    target_dir = config.VIDEOS_DIR / str(product_id) / f"v{ver}"
    target_dir.mkdir(parents=True, exist_ok=True)
    frames_dir = target_dir / "extracted_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    downloads_dir = Path.home() / "Downloads" / folder_name

    if force:
        for old_mp4 in target_dir.glob("*.mp4"):
            old_mp4.unlink(missing_ok=True)
        for old_staged in target_dir.glob("staged_hero.*"):
            old_staged.unlink(missing_ok=True)
        for old_frame in frames_dir.glob("*.jpg"):
            old_frame.unlink(missing_ok=True)
        if downloads_dir.exists():
            for old_dl in downloads_dir.glob("*"):
                if old_dl.is_file():
                    old_dl.unlink(missing_ok=True)

    completed_scene_paths: list[Path] = []
    prev_last_frame: Path | None = None
    scene1_ref = scenes[0].get("reference_image") if scenes else None
    hero_image_path = _resolve_reference_image(product_id, scene1_ref)
    if hero_image_path and _needs_neck_down_crop(scenes[0].get("flow_prompt", "")):
        hero_image_path = _crop_neck_down_image(hero_image_path, product_id)

    use_single_clip = model == "omni-flash" and not (target_dir / "scene_02.mp4").exists()
    if hero_image_path and not (target_dir / "scene_01.mp4").exists():
        hero_image_path = stage_hero_image(
            hero_image_path,
            product_id=product_id,
            version=ver,
            scene1_prompt=scenes[0].get("flow_prompt", {}),
            folder_name=folder_name,
            downloads_dir=downloads_dir,
            progress_cb=progress_cb,
        )

    if use_single_clip:
        total_dur = max(3, min(15, int(plan.get("total_duration_sec") or 15)))
        scenes_to_render = [
            {
                "scene_no": 1,
                "duration_sec": total_dur,
                "visual_type": "product_photo" if hero_image_path else "ai_clip",
                "reference_image": scene1_ref,
                "flow_prompt": build_single_clip_prompt(plan, duration_sec=total_dur),
            }
        ]
    else:
        scenes_to_render = scenes

    for idx, sc in enumerate(scenes_to_render, start=1):
        scene_no = sc.get("scene_no", idx)
        dest_video = target_dir / f"scene_{scene_no:02d}.mp4"
        next_frame_path = frames_dir / f"last_frame_s{scene_no}.jpg"

        if dest_video.exists() and dest_video.stat().st_size > 0:
            msg = f"Scene #{scene_no} sudah ada ({dest_video.name}), skip render (resume)..."
            logger.info(msg)
            if progress_cb:
                progress_cb(msg)
            completed_scene_paths.append(dest_video)
            try:
                prev_last_frame = extract_last_frame(dest_video, next_frame_path)
            except Exception as e:
                logger.warning("Gagal ekstrak last frame Scene #%s saat resume: %s", scene_no, e)
                prev_last_frame = None
            continue

        chain_img = prev_last_frame if idx > 1 else (hero_image_path if use_single_clip else None)
        msg = (
            f"Memproses Scene #{scene_no} (Last-Frame Anchor + Hero {scene1_ref or 'utama'})..."
            if chain_img
            else f"Memproses Scene #{scene_no} (Hero {scene1_ref or 'utama'})..."
        )
        logger.info(msg)
        if progress_cb:
            progress_cb(msg)

        # 1. Bangun argumen untuk scene ini (Scene 2-N selalu gabung last_frame sebelumnya + foto hero utama)
        hero_asset = _get_cached_staged_asset(product_id) if hero_image_path and hero_image_path.name.startswith("staged_hero") else None
        args = build_scene_args(
            scene=sc,
            product_id=product_id,
            folder_name=folder_name,
            model=model,
            chained_image_path=chain_img,
            hero_image_path=hero_image_path if (idx > 1 or use_single_clip) else None,
            hero_asset_name=hero_asset,
        )

        # 2. Submit job scene
        proc = subprocess.run(args, capture_output=True, text=True)
        if proc.returncode != 0:
            raise GenerationError(f"Gagal submit Scene #{scene_no} ke Flow: {proc.stderr}")

        out = proc.stdout.strip()
        job_id = None
        for part in out.split():
            if len(part) == 36 and part.count("-") == 4:
                job_id = part
                break

        # 3. Tunggu hingga file video untuk scene ini terunduh di ~/Downloads/<folder_name>
        wait_start = time.time()
        timeout_scene = 360  # 6 menit per scene
        found_clip: Path | None = None

        while time.time() - wait_start < timeout_scene:
            if downloads_dir.exists():
                all_mp4s = sorted(downloads_dir.glob("*.mp4"))
                # Cari file dengan prefix indeks scene_no
                candidates = [
                    f for f in all_mp4s
                    if f.name.startswith(f"{scene_no} -") or f.name.startswith(f"{scene_no:02d} -") or f.name.startswith(f"scene_{scene_no}")
                ]
                if candidates:
                    found_clip = candidates[-1]
                    break
                elif len(all_mp4s) >= idx:
                    # Fallback ke file urutan download
                    found_clip = all_mp4s[idx - 1]
                    break

            # Cek jika job gagal di queue
            if job_id:
                chk = subprocess.run(["flow-auto", "generate", "get", job_id], capture_output=True, text=True)
                if "failed" in chk.stdout.lower():
                    raise GenerationError(f"Scene #{scene_no} gagal di-render di Flow: {chk.stdout.strip()}")

            time.sleep(4)

        if not found_clip:
            curr_status = check_flow_status()
            paused_msg = ""
            if curr_status.get("paused_reason"):
                paused_msg = f" Alasan antrean pause: {curr_status.get('paused_reason')}."
            elif not curr_status.get("tab_visible"):
                paused_msg = " Tab flow.google.com tersembunyi/diminimalkan di Chrome."

            raise GenerationError(
                f"Klip Scene #{scene_no} tidak terunduh dari Google Flow.{paused_msg} "
                "Pastikan jendela flow.google.com tetap terbuka dan terlihat di layar."
            )

        # 4. Salin video scene yang selesai ke folder data/videos/<product_id>/v<ver>/
        dest_video = target_dir / f"scene_{scene_no:02d}.mp4"
        shutil.copy2(found_clip, dest_video)
        completed_scene_paths.append(dest_video)

        # 5. Ekstrak frame terakhir dari video ini untuk dijadikan input awal scene berikutnya!
        next_frame_path = frames_dir / f"last_frame_s{scene_no}.jpg"
        try:
            prev_last_frame = extract_last_frame(dest_video, next_frame_path)
            logger.info("Frame terakhir Scene #%s berhasil diekstrak: %s", scene_no, prev_last_frame)
        except Exception as e:
            logger.warning("Gagal ekstrak last frame Scene #%s: %s (menggunakan foto asli jika scene selanjutnya photo)", scene_no, e)
            prev_last_frame = None

    if progress_cb:
        progress_cb("Seluruh scene selesai di-render. Menggabungkan klip final...")

    # 6. Gabungkan seluruh scene menjadi satu video final (+ burn on_screen_text & voiceover jika aktif)
    final_merged = target_dir / "final.mp4"
    has_vo = bool(plan.get("has_voiceover"))
    if use_single_clip and len(completed_scene_paths) == 1:
        single_clip = completed_scene_paths[0]
        tmp_dir = target_dir / "_single_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            cur_clip = single_clip
            if config.FLOW_BURN_TEXT:
                clip_dur = _get_media_duration(single_clip) or float(max(3, min(15, int(plan.get("total_duration_sec") or 15))))
                sum_planned = sum(max(1, int(s.get("duration_sec") or 4)) for s in scenes)
                timed_items: list[tuple[float, float, str]] = []
                cur_t = 0.0
                for s in scenes:
                    s_dur = max(1, int(s.get("duration_sec") or 4))
                    span = (s_dur / sum_planned) * clip_dur
                    txt = str(s.get("on_screen_text") or "").strip()
                    if txt:
                        timed_items.append((cur_t, min(clip_dur, cur_t + span), txt))
                    cur_t += span
                if timed_items:
                    burned_out = tmp_dir / "burned_single.mp4"
                    try:
                        cur_clip = burn_timed_texts(cur_clip, timed_items, burned_out)
                    except Exception as e:
                        logger.warning("Gagal burn timed text single-clip: %s", e)

            if has_vo:
                vo_full = " ".join(str(plan.get("voiceover_full") or "").split())
                if not vo_full:
                    vo_full = " ".join(str(s.get("voiceover") or "").strip() for s in scenes if s.get("voiceover"))
                if vo_full:
                    mp3_path = tmp_dir / "vo_full.mp3"
                    vo_out = tmp_dir / "vo_single.mp4"
                    try:
                        synthesize_voiceover(vo_full, mp3_path)
                        cur_clip = attach_voiceover_to_clip(cur_clip, mp3_path, vo_out)
                    except Exception as e:
                        logger.warning("Gagal pasang voiceover single-clip: %s", e)

            shutil.copy2(cur_clip, final_merged)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    else:
        scene_texts = [sc.get("on_screen_text") for sc in scenes]
        scene_voiceovers = [sc.get("voiceover") for sc in scenes] if has_vo else None
        try:
            merge_scene_videos(
                completed_scene_paths,
                final_merged,
                scene_texts=scene_texts,
                scene_voiceovers=scene_voiceovers,
            )
        except Exception as e:
            logger.warning("Gagal merge otomatis: %s", e)
            final_merged = completed_scene_paths[0]

    # 7. Update checklist status (centang klip & voiceover otomatis)
    services.toggle_checklist(product_id, "clips", True, db_path=db_path)
    has_tts_key = (
        bool(os.getenv("GEMINI_API_KEY", "").strip())
        if config.get_tts_provider() == "gemini"
        else bool(os.getenv("ELEVENLABS_API_KEY", "").strip())
    )
    if has_vo and has_tts_key:
        services.toggle_checklist(product_id, "voiceover", True, db_path=db_path)

    return {
        "product_id": product_id,
        "version": ver,
        "scene_count": len(completed_scene_paths),
        "scene_videos": [str(p) for p in completed_scene_paths],
        "final_video": str(final_merged),
        "status": "completed",
    }
