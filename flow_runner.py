from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import textwrap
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

    parts.append("100% faceless, no human faces visible, clear view of product, no fingers obscuring label, cinematic 9:16 vertical video.")
    return ". ".join(p.rstrip(". ") for p in parts if p)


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

    if ref_img_path:
        # Gunakan flow-ingredients-to-video alih-alih flow-frame-to-video
        # agar tidak gagal mencari slot start/end frame pada antarmuka Flow model terbaru
        mode = "flow-ingredients-to-video"
        cmd = [
            "flow-auto",
            "generate",
            "create",
            mode,
            "--prompt",
            prompt_text,
            "--image",
            str(ref_img_path),
            "--model",
            model,
            "--aspect-ratio",
            "9:16",
            "--duration",
            str(duration),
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
            "--duration",
            str(duration),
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
    wrapped = textwrap.fill(cleaned, width=24)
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
        "text_align=center:fontcolor=white:fontsize=h*0.036:"
        "box=1:boxcolor=black@0.6:boxborderw=14:"
        "x=(w-text_w)/2:y=h*0.68-text_h/2:line_spacing=8"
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


def attach_voiceover_to_clip(video_path: Path, audio_path: Path, output_path: Path) -> Path:
    """Ganti audio klip video dengan voiceover (auto-fit tempo max 1.35x jika audio lebih panjang)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    vid_dur = _get_media_duration(video_path)
    aud_dur = _get_media_duration(audio_path)

    af_parts: list[str] = []
    if vid_dur > 0 and aud_dur > vid_dur:
        tempo = min(1.35, max(1.0, aud_dur / vid_dur))
        af_parts.append(f"atempo={tempo:.3f}")
    af_parts.append("apad")

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
        "-filter:a",
        ",".join(af_parts),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-ar",
        "44100",
        "-b:a",
        "128k",
        "-shortest",
        str(output_path),
    ]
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

    use_voiceover = bool(scene_voiceovers and any((v or "").strip() for v in scene_voiceovers))
    if use_voiceover:
        try:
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
                            synthesize_voiceover_elevenlabs(vo_txt, mp3_path)
                            cur_clip = attach_voiceover_to_clip(cur_clip, mp3_path, vo_clip)
                        except Exception as e:
                            logger.warning("Gagal tambah voiceover di scene #%s: %s", idx + 1, e)

                clips_to_merge.append(cur_clip)
        else:
            clips_to_merge = list(video_paths)

        if len(clips_to_merge) == 1:
            shutil.copy2(clips_to_merge[0], output_path)
            return output_path

        # Coba gunakan flow-auto merge
        cmd = ["flow-auto", "merge", "-o", str(output_path)] + [str(p) for p in clips_to_merge]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
                return output_path
        except Exception as e:
            logger.warning("flow-auto merge gagal, mencoba ffmpeg langsung: %s", e)

        # Fallback ke ffmpeg concat filter
        concat_list = output_path.parent / "concat_list.txt"
        try:
            with open(concat_list, "w", encoding="utf-8") as f:
                for vp in clips_to_merge:
                    f.write(f"file '{vp.resolve()}'\n")

            ffmpeg_cmd = [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list),
                "-c",
                "copy",
                str(output_path),
            ]
            proc = subprocess.run(ffmpeg_cmd, capture_output=True, text=True, timeout=120)
            if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
                return output_path
        finally:
            concat_list.unlink(missing_ok=True)

        raise GenerationError("Gagal menggabungkan file video klip scene.")
    finally:
        shutil.rmtree(burned_dir, ignore_errors=True)


def render_video_plan_flow(
    product_id: int,
    version: int | None = None,
    model: str = "omni-flash",
    db_path: Path | str | None = None,
    progress_cb: Callable[[str], None] | None = None,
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

    completed_scene_paths: list[Path] = []
    prev_last_frame: Path | None = None

    for idx, sc in enumerate(scenes, start=1):
        scene_no = sc.get("scene_no", idx)
        msg = f"Memproses Scene #{scene_no} (100% konsisten via Last-Frame Anchor)..."
        logger.info(msg)
        if progress_cb:
            progress_cb(msg)

        # 1. Bangun argumen untuk scene ini (menggunakan prev_last_frame jika ada)
        args = build_scene_args(
            scene=sc,
            product_id=product_id,
            folder_name=folder_name,
            model=model,
            chained_image_path=prev_last_frame,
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
    scene_texts = [sc.get("on_screen_text") for sc in scenes]
    has_vo = bool(plan.get("has_voiceover"))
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
    if has_vo and os.getenv("ELEVENLABS_API_KEY", "").strip():
        services.toggle_checklist(product_id, "voiceover", True, db_path=db_path)

    return {
        "product_id": product_id,
        "version": ver,
        "scene_count": len(completed_scene_paths),
        "scene_videos": [str(p) for p in completed_scene_paths],
        "final_video": str(final_merged),
        "status": "completed",
    }
