from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import flow_runner


def test_format_flow_prompt_text_dict():
    raw_prompt = {
        "subject": "Minimalist stainless steel tumbler bottle",
        "environment": "Modern wooden table near morning window",
        "motion": "Slow smooth pan left",
        "camera": "Eye-level close-up",
        "lighting": "Natural morning soft sunlight",
        "style": "Photorealistic commercial",
    }
    res = flow_runner.format_flow_prompt_text(raw_prompt)
    assert "Minimalist stainless steel tumbler bottle" in res
    assert "Modern wooden table" in res
    assert "100% faceless" in res


def test_build_scene_args_product_photo(tmp_path, monkeypatch):
    monkeypatch.setattr(flow_runner.config, "IMAGES_DIR", tmp_path)
    prod_dir = tmp_path / "14"
    prod_dir.mkdir(parents=True)
    fake_img = prod_dir / "01.jpg"
    fake_img.write_text("fake image content")

    scene = {
        "scene_no": 1,
        "duration_sec": 5,
        "visual_type": "product_photo",
        "reference_image": "01.jpg",
        "flow_prompt": {"subject": "Coffee mug hero shot"},
    }

    cmd = flow_runner.build_scene_args(scene, product_id=14, folder_name="test_folder")
    assert "flow-ingredients-to-video" in cmd
    assert "--image" in cmd
    assert str(fake_img) in cmd
    assert "--duration" in cmd
    assert "5" in cmd


def test_build_scene_args_ai_clip():
    scene = {
        "scene_no": 2,
        "duration_sec": 6,
        "visual_type": "ai_clip",
        "reference_image": None,
        "flow_prompt": {"subject": "Pouring hot coffee into mug with steam"},
    }

    cmd = flow_runner.build_scene_args(scene, product_id=14, folder_name="test_folder")
    assert "flow-text-to-video" in cmd
    assert "--image" not in cmd
    assert "--duration" in cmd
    assert "6" in cmd


def test_build_scene_args_with_chained_image(tmp_path):
    chained_frame = tmp_path / "last_frame_s1.jpg"
    chained_frame.write_text("frame data")

    scene = {
        "scene_no": 2,
        "duration_sec": 6,
        "visual_type": "ai_clip",
        "reference_image": None,
        "flow_prompt": {"subject": "Hand picking up product"},
    }

    cmd = flow_runner.build_scene_args(
        scene,
        product_id=14,
        folder_name="test_folder",
        chained_image_path=chained_frame,
    )
    assert "flow-ingredients-to-video" in cmd
    assert "--image" in cmd
    assert str(chained_frame) in cmd


def test_check_flow_status_success():
    fake_json = json.dumps({
        "extensionConnected": True,
        "loggedIn": True,
        "grokVisible": True,
        "plan": "free",
        "usage": {"video": 2, "image": 5},
    })
    mock_proc = MagicMock()
    mock_proc.stdout = fake_json
    mock_proc.returncode = 0

    with patch("subprocess.run", return_value=mock_proc):
        st = flow_runner.check_flow_status()
        assert st["installed"] is True
        assert st["connected"] is True
        assert st["logged_in"] is True
        assert st["ready"] is True


def test_build_scene_args_fallback_to_next_image_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(flow_runner.config, "IMAGES_DIR", tmp_path)
    prod_dir = tmp_path / "1"
    prod_dir.mkdir(parents=True)
    img2 = prod_dir / "02.jpg"
    img2.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 50)

    scene = {
        "scene_no": 1,
        "duration_sec": 5,
        "visual_type": "product_photo",
        "reference_image": "01.jpg",
        "flow_prompt": {"subject": "Hero shot"},
    }
    cmd = flow_runner.build_scene_args(scene, product_id=1, folder_name="test_folder")
    assert "flow-ingredients-to-video" in cmd
    assert str(img2) in cmd


def test_build_scene_args_fallback_to_next_image_when_corrupt(tmp_path, monkeypatch):
    monkeypatch.setattr(flow_runner.config, "IMAGES_DIR", tmp_path)
    prod_dir = tmp_path / "1"
    prod_dir.mkdir(parents=True)
    (prod_dir / "01.jpg").write_text("dummy image")
    img2 = prod_dir / "02.jpg"
    img2.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 50)

    scene = {
        "scene_no": 1,
        "duration_sec": 5,
        "visual_type": "product_photo",
        "reference_image": "01.jpg",
        "flow_prompt": {"subject": "Hero shot"},
    }
    cmd = flow_runner.build_scene_args(scene, product_id=1, folder_name="test_folder")
    assert "flow-ingredients-to-video" in cmd
    assert str(img2) in cmd


def test_burn_scene_text_builds_drawtext_cmd(tmp_path):
    src = tmp_path / "scene_01.mp4"
    src.write_bytes(b"fake mp4")
    out = tmp_path / "burned_01.mp4"

    def fake_run(cmd, **kwargs):
        out.write_bytes(b"burned mp4")
        m = MagicMock()
        m.returncode = 0
        return m

    with patch("subprocess.run", side_effect=fake_run) as mock_run:
        res = flow_runner.burn_scene_text(src, "Bahan Katun Adem & Nyaman", out)
        assert res == out
        assert out.exists()
        cmd = mock_run.call_args[0][0]
        assert "ffmpeg" in cmd[0]
        vf_arg = cmd[cmd.index("-vf") + 1]
        assert "drawtext=" in vf_arg
        assert "y=h*0.76-text_h/2" in vf_arg


def test_merge_scene_videos_respects_flow_burn_text(tmp_path, monkeypatch):
    s1 = tmp_path / "s1.mp4"
    s1.write_bytes(b"raw")
    out = tmp_path / "final.mp4"

    called = []

    def fake_burn(vp, txt, dst):
        called.append((vp, txt))
        dst.write_bytes(b"burned")
        return dst

    monkeypatch.setattr(flow_runner, "burn_scene_text", fake_burn)
    monkeypatch.setattr(flow_runner.config, "FLOW_BURN_TEXT", True)
    flow_runner.merge_scene_videos([s1], out, scene_texts=["Klik Keranjang Kuning"])
    assert len(called) == 1
    assert out.read_bytes() == b"burned"

    called.clear()
    monkeypatch.setattr(flow_runner.config, "FLOW_BURN_TEXT", False)
    flow_runner.merge_scene_videos([s1], out, scene_texts=["Klik Keranjang Kuning"])
    assert called == []
    assert out.read_bytes() == b"raw"


def test_synthesize_voiceover_elevenlabs_success(tmp_path, monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_123")
    out = tmp_path / "vo.mp3"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b"ID3fake_mp3_bytes"

    with patch("flow_runner.httpx.post", return_value=mock_resp) as mock_post:
        res = flow_runner.synthesize_voiceover_elevenlabs("Halo kak, cek keranjang kuning!", out)
        assert res == out
        assert out.read_bytes() == b"ID3fake_mp3_bytes"
        assert mock_post.call_args[1]["headers"]["xi-api-key"] == "sk_test_123"


def test_attach_voiceover_to_clip_applies_atempo_when_audio_longer(tmp_path, monkeypatch):
    vid = tmp_path / "clip.mp4"
    aud = tmp_path / "vo.mp3"
    out = tmp_path / "out.mp4"
    vid.write_bytes(b"v")
    aud.write_bytes(b"a")

    durs = iter([5.0, 6.0])
    monkeypatch.setattr(flow_runner, "_get_media_duration", lambda p: next(durs))

    def fake_run(cmd, **kwargs):
        out.write_bytes(b"merged")
        m = MagicMock()
        m.returncode = 0
        return m

    with patch("subprocess.run", side_effect=fake_run) as mock_run:
        res = flow_runner.attach_voiceover_to_clip(vid, aud, out)
        assert res == out
        cmd = mock_run.call_args[0][0]
        af = cmd[cmd.index("-filter:a") + 1]
        assert "atempo=1.200" in af
        assert "apad" in af


def test_merge_scene_videos_attaches_voiceover_when_key_set(tmp_path, monkeypatch):
    s1 = tmp_path / "s1.mp4"
    s1.write_bytes(b"raw")
    out = tmp_path / "final.mp4"

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_123")
    monkeypatch.setattr(flow_runner.config, "FLOW_BURN_TEXT", False)

    def fake_synth(txt, dst, **kwargs):
        dst.write_bytes(b"mp3")
        return dst

    def fake_attach(vp, mp3, dst):
        dst.write_bytes(b"with_vo")
        return dst

    monkeypatch.setattr(flow_runner, "synthesize_voiceover_elevenlabs", fake_synth)
    monkeypatch.setattr(flow_runner, "attach_voiceover_to_clip", fake_attach)

    flow_runner.merge_scene_videos([s1], out, scene_voiceovers=["Cek keranjang kuning sekarang!"])
    assert out.read_bytes() == b"with_vo"


def test_estimate_voiceover_credits_and_get_credits(monkeypatch):
    plan_off = {"has_voiceover": False, "scenes": [{"voiceover": "Halo dunia"}]}
    assert flow_runner.estimate_voiceover_credits(plan_off) == 0

    plan_on = {
        "has_voiceover": True,
        "scenes": [
            {"voiceover": "Halo   kak!"},  # 9 chars setelah normalisasi spasi
            {"voiceover": "Cek keranjang kuning."},  # 21 chars
        ],
    }
    assert flow_runner.estimate_voiceover_credits(plan_on) == 30

    flow_runner._ELEVENLABS_CREDITS_CACHE["ts"] = 0.0
    flow_runner._ELEVENLABS_CREDITS_CACHE["data"] = None
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_123")

    class FakeResp:
        status_code = 200

        def json(self):
            return {"tier": "free", "character_count": 5227, "character_limit": 10000}

    monkeypatch.setattr(flow_runner.httpx, "get", lambda *a, **kw: FakeResp())
    info = flow_runner.get_elevenlabs_credits(force_refresh=True)
    assert info["ok"] is True
    assert info["remaining"] == 4773
    assert info["limit"] == 10000


def test_format_flow_prompt_text_includes_reference_instruction():
    txt = flow_runner.format_flow_prompt_text({
        "reference_image_instruction": "Preserve exact white polo shirt and white collar.",
        "subject": "White polo zipper shirt with slate-blue chest band and black cargo shorts.",
        "camera": "Slow zoom in",
    })
    assert txt.startswith("Preserve exact white polo shirt and white collar.")
    assert "White polo zipper shirt" in txt
    assert "no external promo banners" in txt
    assert "no infographic text" in txt


def test_neck_down_crop_triggers_only_when_needed(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path
    import config

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")

    img_dir = config.IMAGES_DIR / "7"
    img_dir.mkdir(parents=True)
    orig = img_dir / "01.jpg"
    orig.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 50)

    assert flow_runner._needs_neck_down_crop({"camera": "Neck-down framing on burgundy blouse"}) is True
    assert flow_runner._needs_neck_down_crop({"subject": "Skincare bottle on marble vanity"}) is False

    # Flat-lay / bottle: pakai gambar asli tanpa crop
    args_bottle = flow_runner.build_scene_args(
        scene={
            "scene_no": 1,
            "duration_sec": 6,
            "visual_type": "product_photo",
            "reference_image": "01.jpg",
            "flow_prompt": {"subject": "Skincare bottle on marble vanity"},
        },
        product_id=7,
        folder_name="f7",
    )
    assert str(orig) in args_bottle

    # Model neck-down: panggil ffmpeg crop ke _ref_cache
    called = []

    def fake_run(cmd, **kwargs):
        called.append(cmd)
        out = Path(cmd[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\xff\xd8\xff\xe0cropped")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flow_runner.subprocess, "run", fake_run)
    args_model = flow_runner.build_scene_args(
        scene={
            "scene_no": 1,
            "duration_sec": 6,
            "visual_type": "product_photo",
            "reference_image": "01.jpg",
            "flow_prompt": {
                "reference_image_instruction": "Preserve burgundy peplum blouse, neck-down framing only.",
                "subject": "Burgundy blouse worn from shoulders down",
            },
        },
        product_id=7,
        folder_name="f7",
    )
    assert len(called) == 1
    assert "crop=iw:ih*0.72:0:ih*0.28,crop='min(iw,ih*9/16)':ih:(iw-out_w)/2:0" in called[0]
    expected_cropped = config.VIDEOS_DIR / "7" / "_ref_cache" / "01_neckdown_916.jpg"
    assert str(expected_cropped) in args_model


def test_attach_voiceover_extends_video_when_audio_much_longer(tmp_path, monkeypatch):
    import flow_runner

    vid = tmp_path / "clip.mp4"
    aud = tmp_path / "vo.mp3"
    out = tmp_path / "out.mp4"
    vid.write_bytes(b"v")
    aud.write_bytes(b"a")

    durs = {str(vid): 5.0, str(aud): 8.0}
    monkeypatch.setattr(flow_runner, "_get_media_duration", lambda p: durs[str(p)])

    captured_cmds = []

    class FakeProc:
        returncode = 0
        stderr = ""

    def fake_run(cmd, **kw):
        captured_cmds.append(cmd)
        out.write_bytes(b"merged")
        return FakeProc()

    monkeypatch.setattr(flow_runner.subprocess, "run", fake_run)
    flow_runner.attach_voiceover_to_clip(vid, aud, out)

    assert len(captured_cmds) == 1
    cmd_str = " ".join(captured_cmds[0])
    assert "tpad=stop_mode=clone:stop_duration=" in cmd_str
    assert "atempo=1.150" in cmd_str


def test_render_video_plan_flow_resumes_existing_scenes(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path
    import config
    import services

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    vdir = config.VIDEOS_DIR / "3" / "v1"
    vdir.mkdir(parents=True)
    (vdir / "scene_01.mp4").write_bytes(b"s1")
    (vdir / "scene_02.mp4").write_bytes(b"s2")

    dl_dir = tmp_path / "home" / "Downloads" / "bot_affiliate_p3_v1"
    dl_dir.mkdir(parents=True)

    monkeypatch.setattr(flow_runner, "check_flow_status", lambda: {"installed": True, "connected": True})
    monkeypatch.setattr(
        services,
        "get_prompt",
        lambda pid, version=None, db_path=None: {
            "version": 1,
            "plan": {
                "has_voiceover": False,
                "scenes": [
                    {"scene_no": 1, "visual_type": "product_photo", "reference_image": "01.jpg", "on_screen_text": "T1"},
                    {"scene_no": 2, "visual_type": "lifestyle", "on_screen_text": "T2"},
                    {"scene_no": 3, "visual_type": "lifestyle", "on_screen_text": "T3"},
                ],
            },
        },
    )
    monkeypatch.setattr(services, "toggle_checklist", lambda *a, **kw: None)

    extracted = []

    def fake_extract(vid, out_img):
        extracted.append(vid.name)
        out_img.parent.mkdir(parents=True, exist_ok=True)
        out_img.write_bytes(b"jpg")
        return out_img

    monkeypatch.setattr(flow_runner, "extract_last_frame", fake_extract)

    built_scenes = []

    def fake_build_args(scene, product_id, folder_name, model="omni-flash", chained_image_path=None, hero_image_path=None, hero_asset_name=None):
        built_scenes.append((
            scene["scene_no"],
            chained_image_path.name if chained_image_path else None,
            hero_image_path.name if hero_image_path else None,
        ))
        return ["flow-auto", "generate", "scene3"]

    monkeypatch.setattr(flow_runner, "build_scene_args", fake_build_args)

    def fake_subproc_run(cmd, **kw):
        (dl_dir / "scene_3.mp4").write_bytes(b"s3")
        return subprocess.CompletedProcess(cmd, 0, "00000000-0000-0000-0000-000000000003", "")

    monkeypatch.setattr(flow_runner.subprocess, "run", fake_subproc_run)

    merged_inputs = []

    def fake_merge(paths, out, **kw):
        merged_inputs.extend([p.name for p in paths])
        out.write_bytes(b"final")
        return out

    monkeypatch.setattr(flow_runner, "merge_scene_videos", fake_merge)

    res = flow_runner.render_video_plan_flow(product_id=3, version=1)
    assert res["status"] == "completed"
    assert built_scenes[0][0] == 3
    assert built_scenes[0][1] == "last_frame_s2.jpg"
    assert extracted == ["scene_01.mp4", "scene_02.mp4", "scene_03.mp4"]
    assert merged_inputs == ["scene_01.mp4", "scene_02.mp4", "scene_03.mp4"]


def test_build_scene_args_chains_last_frame_with_hero_image(tmp_path):
    last_frame = tmp_path / "last_frame_s1.jpg"
    hero = tmp_path / "01.jpg"
    last_frame.write_bytes(b"lf")
    hero.write_bytes(b"hero")

    cmd = flow_runner.build_scene_args(
        scene={"scene_no": 2, "duration_sec": 6, "visual_type": "lifestyle", "flow_prompt": {"subject": "Test"}},
        product_id=3,
        folder_name="bot_affiliate_p3_v1",
        chained_image_path=last_frame,
        hero_image_path=hero,
    )
    img_idx = cmd.index("--image")
    assert cmd[img_idx + 1] == str(last_frame)
    assert cmd[img_idx + 2] == str(hero)


def test_merge_scene_videos_uses_xfade_crossfade_for_multi_clips(tmp_path, monkeypatch):
    import subprocess

    s1 = tmp_path / "s1.mp4"
    s2 = tmp_path / "s2.mp4"
    out = tmp_path / "final.mp4"
    s1.write_bytes(b"v1")
    s2.write_bytes(b"v2")

    monkeypatch.setattr(flow_runner.config, "FLOW_BURN_TEXT", False)
    monkeypatch.setattr(flow_runner, "_has_audio_stream", lambda p: True)
    monkeypatch.setattr(flow_runner, "_get_media_duration", lambda p: 5.0)
    monkeypatch.setattr(flow_runner, "_get_video_fps", lambda p, default=30: 24)

    cmds = []

    def fake_run(cmd, **kw):
        cmds.append(cmd)
        out.write_bytes(b"merged_xfade")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flow_runner.subprocess, "run", fake_run)
    flow_runner.merge_scene_videos([s1, s2], out)

    assert len(cmds) == 1
    cmd_str = " ".join(cmds[0])
    assert "xfade=transition=fade:duration=0.300:offset=4.700" in cmd_str
    assert "acrossfade=d=0.300:c1=tri:c2=tri" in cmd_str
    assert "fps=24" in cmd_str
    assert out.read_bytes() == b"merged_xfade"


def test_render_video_plan_flow_force_clears_existing_clips(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path
    import config
    import services

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    monkeypatch.setattr(config, "FLOW_BURN_TEXT", False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    vdir = config.VIDEOS_DIR / "4" / "v2"
    vdir.mkdir(parents=True)
    (vdir / "scene_01.mp4").write_bytes(b"old1")
    (vdir / "final.mp4").write_bytes(b"old_final")

    dl_dir = tmp_path / "home" / "Downloads" / "bot_affiliate_p4_v2"
    dl_dir.mkdir(parents=True)
    (dl_dir / "scene_1.mp4").write_bytes(b"stale_dl")

    monkeypatch.setattr(flow_runner, "check_flow_status", lambda: {"installed": True, "connected": True})
    monkeypatch.setattr(
        services,
        "get_prompt",
        lambda pid, version=None, db_path=None: {
            "version": 2,
            "plan": {
                "has_voiceover": False,
                "scenes": [{"scene_no": 1, "visual_type": "product_photo", "reference_image": "01.jpg", "on_screen_text": "T1"}],
            },
        },
    )
    monkeypatch.setattr(services, "toggle_checklist", lambda *a, **kw: None)
    monkeypatch.setattr(flow_runner, "extract_last_frame", lambda vid, out: out)
    monkeypatch.setattr(flow_runner, "build_scene_args", lambda *a, **kw: ["flow-auto", "generate"])

    submitted = []

    def fake_subproc_run(cmd, **kw):
        submitted.append(cmd)
        (dl_dir / "scene_1.mp4").write_bytes(b"new_s1")
        return subprocess.CompletedProcess(cmd, 0, "00000000-0000-0000-0000-000000000001", "")

    monkeypatch.setattr(flow_runner.subprocess, "run", fake_subproc_run)
    monkeypatch.setattr(flow_runner, "merge_scene_videos", lambda paths, out, **kw: out.write_bytes(b"new_final") or out)

    res = flow_runner.render_video_plan_flow(product_id=4, version=2, force=True)
    assert res["status"] == "completed"
    assert len(submitted) == 1
    assert (vdir / "scene_01.mp4").read_bytes() == b"new_s1"


def test_synthesize_voiceover_gemini_normalizes_and_converts_pcm(tmp_path, monkeypatch):
    import base64
    import subprocess
    from pathlib import Path

    assert flow_runner._normalize_indonesian_tts_text("Sudah BPOM  dan SPF 50 UV!") == "Sudah Be Pom dan Es Pe Ef 50 Yu Vi!"

    monkeypatch.setenv("TTS_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "gem_test_key")
    monkeypatch.setattr(flow_runner.config, "GEMINI_TTS_VOICE", "Kore")

    captured_payloads = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "audio/L16;codec=pcm;rate=24000",
                                        "data": base64.b64encode(b"\x00\x01" * 16).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }

    def fake_post(url, params=None, headers=None, json=None, timeout=60):
        captured_payloads.append((url, params, json))
        return FakeResp()

    ffmpeg_cmds = []

    def fake_run(cmd, **kw):
        ffmpeg_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"ID3mp3data")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flow_runner.httpx, "post", fake_post)
    monkeypatch.setattr(flow_runner.subprocess, "run", fake_run)

    out = tmp_path / "vo.mp3"
    res = flow_runner.synthesize_voiceover("Cek BPOM sekarang!", out)

    assert res == out
    assert out.read_bytes() == b"ID3mp3data"
    assert len(captured_payloads) == 1
    assert captured_payloads[0][2]["contents"][0]["parts"][0]["text"] == "Cek Be Pom sekarang!"
    assert "Bacakan" not in captured_payloads[0][2]["contents"][0]["parts"][0]["text"]
    assert captured_payloads[0][2]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"
    assert len(ffmpeg_cmds) == 1
    assert "s16le" in ffmpeg_cmds[0]
    assert not out.with_suffix(".pcm").exists()


def test_burn_timed_texts_builds_between_filters(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    vid = tmp_path / "clip.mp4"
    out = tmp_path / "out.mp4"
    vid.write_bytes(b"v")

    cmds = []

    def fake_run(cmd, **kw):
        cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"burned")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flow_runner.subprocess, "run", fake_run)
    flow_runner.burn_timed_texts(
        vid,
        [(0.0, 3.5, "Hook Promo!"), (3.5, 8.0, "Klik Keranjang Kuning")],
        out,
    )
    assert len(cmds) == 1
    vf = cmds[0][cmds[0].index("-vf") + 1]
    assert "enable='between(t,0.00,3.50)'" in vf
    assert "enable='between(t,3.50,8.00)'" in vf
    assert out.read_bytes() == b"burned"


def test_stage_hero_image_and_omni_flash_single_clip_pipeline(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path
    import config
    import services

    monkeypatch.setattr(config, "IMAGES_DIR", tmp_path / "images")
    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    monkeypatch.setattr(config, "FLOW_BURN_TEXT", True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    img_dir = config.IMAGES_DIR / "9"
    img_dir.mkdir(parents=True)
    hero = img_dir / "01.jpg"
    hero.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 30)

    dl_dir = tmp_path / "home" / "Downloads" / "bot_affiliate_p9_v1"
    dl_dir.mkdir(parents=True)

    monkeypatch.setattr(flow_runner, "check_flow_status", lambda: {"installed": True, "connected": True})
    monkeypatch.setattr(
        services,
        "get_prompt",
        lambda pid, version=None, db_path=None: {
            "version": 1,
            "plan": {
                "total_duration_sec": 15,
                "has_voiceover": True,
                "voiceover_full": "Kaos santai lagi promo, cek keranjang kuning!",
                "scenes": [
                    {"scene_no": 1, "duration_sec": 4, "visual_type": "product_photo", "reference_image": "01.jpg", "on_screen_text": "Lagi Promo!", "flow_prompt": {"subject": "White sweatshirt"}},
                    {"scene_no": 2, "duration_sec": 6, "visual_type": "lifestyle", "on_screen_text": "Bahan Adem"},
                    {"scene_no": 3, "duration_sec": 5, "visual_type": "lifestyle", "on_screen_text": "Klik Keranjang Kuning"},
                ],
            },
        },
    )
    monkeypatch.setattr(services, "toggle_checklist", lambda *a, **kw: None)
    monkeypatch.setattr(flow_runner, "extract_last_frame", lambda vid, out: out)
    monkeypatch.setattr(flow_runner, "_get_media_duration", lambda p: 15.0)
    monkeypatch.setattr(flow_runner, "burn_timed_texts", lambda v, items, o: (o.write_bytes(b"timed"), o)[1])
    monkeypatch.setattr(flow_runner, "synthesize_voiceover", lambda txt, o: (o.write_bytes(b"mp3"), o)[1])
    monkeypatch.setattr(flow_runner, "attach_voiceover_to_clip", lambda v, a, o: (o.write_bytes(b"final_vo"), o)[1])

    cmds = []

    def fake_run(cmd, **kw):
        cmds.append(cmd)
        if "flow-image-to-image" in cmd:
            (dl_dir / "99 - staged.png").write_bytes(b"staged_png")
        elif "flow-ingredients-to-video" in cmd:
            (dl_dir / "1 - video.mp4").write_bytes(b"single_mp4")
        return subprocess.CompletedProcess(cmd, 0, "00000000-0000-0000-0000-000000000010", "")

    monkeypatch.setattr(flow_runner.subprocess, "run", fake_run)

    res = flow_runner.render_video_plan_flow(product_id=9, version=1, model="omni-flash")
    assert res["status"] == "completed"
    assert res["scene_count"] == 1
    assert any("flow-image-to-image" in c for c in cmds)
    vid_cmds = [c for c in cmds if "flow-ingredients-to-video" in c]
    assert len(vid_cmds) == 1
    assert vid_cmds[0][vid_cmds[0].index("--duration") + 1] == "15"
    assert vid_cmds[0][vid_cmds[0].index("--resolution") + 1] == "720p"
    assert "staged_hero.png" in vid_cmds[0][vid_cmds[0].index("--image") + 1]
    assert "generate 15s video" in vid_cmds[0][vid_cmds[0].index("--prompt") + 1]
    assert "three seamless phases" in vid_cmds[0][vid_cmds[0].index("--prompt") + 1]


def test_stage_hero_image_outputs_1_and_product_level_cache(tmp_path, monkeypatch):
    import types
    import config

    monkeypatch.setattr(config, "VIDEOS_DIR", tmp_path / "videos")
    hero = tmp_path / "hero.jpg"
    hero.write_bytes(b"\xff\xd8\xff\xe0jpg")
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()

    run_cmds = []

    def fake_run(cmd, **kw):
        run_cmds.append(cmd)
        (dl_dir / "99 - staged.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(flow_runner.subprocess, "run", fake_run)

    p1 = flow_runner.stage_hero_image(
        hero, product_id=10, version=1, scene1_prompt={}, folder_name="f", downloads_dir=dl_dir
    )
    p2 = flow_runner.stage_hero_image(
        hero, product_id=10, version=2, scene1_prompt={}, folder_name="f", downloads_dir=dl_dir
    )

    create_cmds = [c for c in run_cmds if "create" in c]
    assert len(create_cmds) == 1
    assert "--outputs" in create_cmds[0]
    assert create_cmds[0][create_cmds[0].index("--outputs") + 1] == "1"
    assert p1 == p2
    assert p1 == config.VIDEOS_DIR / "10" / "staged_hero.png"


def test_build_single_clip_prompt_uses_plan_beats_and_hands_only():
    plan_v1 = {
        "scenes": [
            {"flow_prompt": {"subject": "Glass jar set", "environment": "Warm marble table", "action": "Slow reveal of jars", "camera": "Gentle push-in"}},
            {"flow_prompt": {"action": "Hand gestures toward gold floral jar", "camera": "Smooth pan right"}},
        ]
    }
    plan_v2 = {
        "scenes": [
            {"flow_prompt": {"subject": "Glass jar set", "environment": "Warm marble table", "action": "Close-up lid crystal knob", "camera": "Macro orbit"}},
        ]
    }
    p1 = flow_runner.build_single_clip_prompt(plan_v1, duration_sec=15)
    p2 = flow_runner.build_single_clip_prompt(plan_v2, duration_sec=15)

    assert "hands-only presenter gesture" in p1
    assert "zero faces or heads visible" in p1
    assert "Hand gestures toward gold floral jar" in p1
    assert "Close-up lid crystal knob" in p2
    assert p1 != p2


def test_build_scene_args_reuses_flow_asset_instead_of_reuploading(tmp_path):
    staged = tmp_path / "staged_hero.jpg"
    staged.write_bytes(b"img")
    args = flow_runner.build_scene_args(
        scene={"scene_no": 1, "duration_sec": 15, "visual_type": "product_photo", "flow_prompt": "Test prompt"},
        product_id=8,
        folder_name="bot_affiliate_p8_v1",
        model="omni-flash",
        chained_image_path=staged,
        hero_image_path=staged,
        hero_asset_name="Food storage jars on tray",
    )
    assert "--asset" in args
    assert args[args.index("--asset") + 1] == "Food storage jars on tray"
    assert "--image" not in args
