from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from factory.config import FactoryConfig
from factory.eval_multimodal import (
    call_independent_eval_vlm,
    check_frame_number_sync,
    check_screen_number_sync,
    compare_asr_with_srt,
    detect_eval_asr_backend,
    detect_eval_vlm_backend,
    extract_numeric_tokens,
    transcribe_mp4_audio,
)
from factory.schema import VideoScript, save_script
from factory.video_eval import _generate_contact_sheets, evaluate_project
from tests.test_video_eval_v1 import _build_project_fixture, _check_map, _make_video_mp4, _write_narration_wav

A2_EVIDENCE_DIR = Path(
    "/Users/kunli/.gemini/antigravity-cli/brain/bbbf0f96-8754-41f9-9759-4b1700c13cd1/scratch/eval_pack/evidence"
)


def _make_mixed_motion_mp4(
    out_mp4: Path,
    *,
    moving_before_s: float = 2.0,
    static_s: float = 3.0,
    moving_after_s: float = 2.0,
    width: int = 640,
    height: int = 360,
    fps: int = 30,
    audio_wav: Path | None = None,
) -> Path:
    """Create a clip with moving -> static dwell -> moving segments."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    filter_complex = (
        f"[0:v]setpts=PTS-STARTPTS[v0];"
        f"[1:v]setpts=PTS-STARTPTS[v1];"
        f"[2:v]setpts=PTS-STARTPTS[v2];"
        f"[v0][v1][v2]concat=n=3:v=1:a=0[vout]"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={width}x{height}:rate={fps}:duration={moving_before_s}",
        "-f",
        "lavfi",
        "-i",
        f"smptebars=size={width}x{height}:rate={fps}:duration={static_s}",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={width}x{height}:rate={fps}:duration={moving_after_s}",
    ]
    if audio_wav is not None:
        cmd.extend(["-i", str(audio_wav)])
    cmd.extend(["-filter_complex", filter_complex, "-map", "[vout]"])
    if audio_wav is not None:
        cmd.extend(["-map", "3:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"])
    else:
        cmd.append("-an")
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    )
    subprocess.run(cmd, check=True)
    return out_mp4


class TestConfigEvalPrefix(unittest.TestCase):
    def test_factory_config_loads_eval_env_vars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(
                os.environ,
                {
                    "EVAL_VLM_MODE": "openai_compat",
                    "EVAL_VLM_MODEL": "qwen3-vl-plus",
                    "EVAL_ASR_MODE": "bl_cli",
                },
                clear=False,
            ):
                cfg = FactoryConfig.from_root(Path(tmp))
            self.assertEqual(cfg.get("EVAL_VLM_MODE"), "openai_compat")
            self.assertEqual(cfg.get("EVAL_VLM_MODEL"), "qwen3-vl-plus")
            self.assertEqual(cfg.get("EVAL_ASR_MODE"), "bl_cli")


class TestOfflineAppleVisionOcrNumberSync(unittest.TestCase):
    @unittest.skipUnless(
        (A2_EVIDENCE_DIR / "A2_13s.png").is_file(),
        "Real A2 evidence frames not present on disk",
    )
    def test_real_a2_13s_catches_100_mismatch_with_exact_bbox(self) -> None:
        res = check_frame_number_sync(
            A2_EVIDENCE_DIR / "A2_13s.png",
            "总耗时缩减到70分钟",
            timestamp_s=13.0,
            scene_id="s04",
        )
        self.assertTrue(res["mismatch"], res)
        self.assertEqual(res["conflicting_number"], "100")
        self.assertIn("70", res["spoken_numbers"])
        self.assertIn("70", res["evidence"])
        self.assertIn("100", res["evidence"])
        bbox = res["bbox_xywh"]
        self.assertIsNotNone(bbox)
        bx, by, bw, bh = bbox
        # Must lie inside expected main-display region [0.36, 0.17, 0.28, 0.27]
        self.assertGreaterEqual(bx, 0.36, bbox)
        self.assertGreaterEqual(by, 0.17, bbox)
        self.assertLessEqual(bx + bw, 0.36 + 0.28, bbox)
        self.assertLessEqual(by + bh, 0.17 + 0.27, bbox)

    @unittest.skipUnless(
        (A2_EVIDENCE_DIR / "A2_16s.png").is_file(),
        "Real A2 evidence frames not present on disk",
    )
    def test_real_a2_16s_matches_70_no_mismatch(self) -> None:
        res = check_frame_number_sync(
            A2_EVIDENCE_DIR / "A2_16s.png",
            "总耗时缩减到70分钟",
            timestamp_s=16.0,
            scene_id="s04",
        )
        self.assertFalse(res["mismatch"], res)
        self.assertIn("70", res["screen_numbers"])

    @unittest.skipUnless(
        (A2_EVIDENCE_DIR / "A2_18s.png").is_file(),
        "Real A2 evidence frames not present on disk",
    )
    def test_real_a2_18s_catches_100_mismatch_for_55(self) -> None:
        res = check_frame_number_sync(
            A2_EVIDENCE_DIR / "A2_18s.png",
            "总耗时变成55分钟",
            timestamp_s=18.0,
            scene_id="s04",
        )
        self.assertTrue(res["mismatch"], res)
        self.assertEqual(res["conflicting_number"], "100")
        self.assertIn("55", res["evidence"])
        self.assertIn("100", res["evidence"])
        bbox = res["bbox_xywh"]
        self.assertIsNotNone(bbox)
        bx, by, bw, bh = bbox
        self.assertGreaterEqual(bx, 0.36, bbox)
        self.assertGreaterEqual(by, 0.17, bbox)
        self.assertLessEqual(bx + bw, 0.36 + 0.28, bbox)
        self.assertLessEqual(by + bh, 0.17 + 0.27, bbox)

    @unittest.skipUnless(
        (A2_EVIDENCE_DIR / "A2_20s.png").is_file(),
        "Real A2 evidence frames not present on disk",
    )
    def test_real_a2_20s_matches_55_no_mismatch(self) -> None:
        res = check_frame_number_sync(
            A2_EVIDENCE_DIR / "A2_20s.png",
            "总耗时变成55分钟",
            timestamp_s=20.0,
            scene_id="s04",
        )
        self.assertFalse(res["mismatch"], res)
        self.assertIn("55", res["screen_numbers"])

    def test_extract_numeric_tokens_arabic_and_chinese(self) -> None:
        self.assertEqual(extract_numeric_tokens("总耗时缩减到70分钟"), ["70"])
        self.assertEqual(
            extract_numeric_tokens("两个 Agent并行，六十变三十，总时间变成七十。"),
            ["2", "60", "30", "70"],
        )
        self.assertEqual(extract_numeric_tokens("总耗时变成五十五分钟，提升了百分之三十"), ["55", "30%"])
        self.assertEqual(extract_numeric_tokens("原耗时一百分钟，十分稳定，一起来看"), ["100"])

    def test_check_screen_number_sync_with_mock_ocr_fn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            mp4 = _make_video_mp4(tdir / "num.mp4", duration_s=3.0)
            fake_blocks = [
                {"text": "AMDAHL / 1967", "bbox": {"x": 82.0, "y": 4.0, "w": 13.0, "h": 3.4}},
                {"text": "100", "bbox": {"x": 44.0, "y": 30.0, "w": 12.0, "h": 8.0}},
                {"text": "总耗时缩减到70分钟", "bbox": {"x": 20.0, "y": 90.0, "w": 60.0, "h": 5.0}},
            ]
            res = check_screen_number_sync(
                mp4,
                [{"start_s": 0.2, "end_s": 2.6, "text": "总耗时缩减到70分钟"}],
                timeline_scenes=[{"scene_id": "s04", "start_ms": 0, "end_ms": 3000}],
                ocr_fn=lambda _p: fake_blocks,
            )
            self.assertEqual(res["status"], "REVIEW")
            self.assertEqual(res["cues_checked"], 1)
            self.assertEqual(len(res["mismatches"]), 1)
            self.assertEqual(res["mismatches"][0]["conflicting_number"], "100")
            self.assertEqual(res["mismatches"][0]["scene_id"], "s04")


class TestLowMotionDenoising(unittest.TestCase):
    def test_short_3s_dwell_in_code_motion_is_denoised_while_5_5s_emits_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean_snap = [
                {
                    "t_ms": 500,
                    "telemetry": {
                        "width": 1080,
                        "height": 1440,
                        "usedHeadline": True,
                        "drawCount": 5,
                        "textBoxes": [],
                        "outOfBounds": [],
                    },
                }
            ]

            # Case 1: 2s moving + 3.0s reading dwell + 2s moving (= 7.0s total) in code_motion project
            pdir_short = _build_project_fixture(
                root,
                slug="dwell_3s",
                duration_s=7.0,
                layout_audit={
                    "s01": {"ok": True, "motion_xray_snapshots": clean_snap},
                    "s02": {"ok": True, "motion_xray_snapshots": clean_snap},
                },
            )
            _make_mixed_motion_mp4(
                pdir_short / "output" / "dwell_3s.mp4",
                moving_before_s=2.0,
                static_s=3.0,
                moving_after_s=2.0,
                audio_wav=pdir_short / "work" / "master_raw.wav",
            )
            rep_short = evaluate_project(pdir_short, enable_ocr=False)
            cmap_short = _check_map(rep_short)
            vm_short = cmap_short["visual_motion_4fps"]

            self.assertEqual(vm_short["status"], "PASS", vm_short)
            self.assertGreaterEqual(len(vm_short["metrics"]["low_motion_ranges_s"]), 1)
            self.assertGreaterEqual(len(vm_short["metrics"]["short_dwell_ranges_s"]), 1)
            self.assertEqual(vm_short["metrics"]["actionable_low_motion_ranges_s"], [])
            motion_issues_short = [i for i in rep_short["issues"] if i["check_id"] == "visual_motion_4fps"]
            self.assertEqual(motion_issues_short, [])

            # Case 2: 2s moving + 5.5s static + 1.5s moving (= 9.0s total) -> emits REVIEW issue!
            pdir_long = _build_project_fixture(
                root,
                slug="static_55s",
                duration_s=9.0,
                layout_audit={
                    "s01": {"ok": True, "motion_xray_snapshots": clean_snap},
                    "s02": {"ok": True, "motion_xray_snapshots": clean_snap},
                },
            )
            _make_mixed_motion_mp4(
                pdir_long / "output" / "static_55s.mp4",
                moving_before_s=2.0,
                static_s=5.5,
                moving_after_s=1.5,
                audio_wav=pdir_long / "work" / "master_raw.wav",
            )
            rep_long = evaluate_project(pdir_long, enable_ocr=False)
            cmap_long = _check_map(rep_long)
            vm_long = cmap_long["visual_motion_4fps"]

            self.assertEqual(vm_long["status"], "REVIEW", vm_long)
            self.assertGreaterEqual(len(vm_long["metrics"]["actionable_low_motion_ranges_s"]), 1)
            motion_issues_long = [i for i in rep_long["issues"] if i["check_id"] == "visual_motion_4fps"]
            self.assertGreaterEqual(len(motion_issues_long), 1)
            self.assertEqual(motion_issues_long[0]["severity"], "review")


class TestAsrComparisonAndIntegration(unittest.TestCase):
    def test_compare_asr_with_srt_exact_chinese_numerals_mismatch_and_unverified(self) -> None:
        cues = [
            {"start_s": 0.0, "end_s": 3.0, "text": "两个 Agent并行，总耗时缩减到七十分钟。"},
            {"start_s": 3.0, "end_s": 6.0, "text": "四个 Agent呢，总时间变成五十五分钟。"},
        ]

        # 1. Exact match with Chinese numerals normalized to Arabic digits
        res_ok = compare_asr_with_srt(
            {
                "available": True,
                "backend": "bl_cli",
                "text": "2个Agent并行，总耗时缩减到70分钟。4个Agent呢，总时间变成55分钟。",
                "segments": [],
            },
            cues,
        )
        self.assertEqual(res_ok["status"], "PASS", res_ok)
        self.assertEqual(res_ok["cer"], 0.0)
        self.assertEqual(res_ok["missing_numbers"], [])
        self.assertEqual(res_ok["issues"], [])

        # 2. Numeric mismatch caught
        res_bad_num = compare_asr_with_srt(
            {
                "available": True,
                "backend": "bl_cli",
                "text": "2个Agent并行，总耗时缩减到100分钟。4个Agent呢，总时间变成55分钟。",
                "segments": [],
            },
            cues,
        )
        self.assertEqual(res_bad_num["status"], "REVIEW", res_bad_num)
        self.assertIn("70", res_bad_num["missing_numbers"])
        self.assertGreaterEqual(len(res_bad_num["issues"]), 1)

        # 3. Missing/unavailable ASR backend -> UNVERIFIED
        res_unver = compare_asr_with_srt(
            {"available": False, "backend": "none", "text": "", "error": "ASR 未配置"},
            cues,
        )
        self.assertEqual(res_unver["status"], "UNVERIFIED")
        self.assertIsNone(res_unver["cer"])

    def test_evaluate_project_wires_independent_asr_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = _build_project_fixture(
                Path(tmp),
                slug="asr_wired",
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            fake_asr = {
                "available": True,
                "status": "PASS",
                "backend": "openai_compat",
                "model": "whisper-1",
                "text": "系统吞吐量提升30%，效率明显改善。总耗时从100分钟下降到70分钟。",
                "segments": [],
                "error": "",
            }
            with patch("factory.video_eval.transcribe_mp4_audio", return_value=fake_asr):
                rep = evaluate_project(pdir, enable_asr=True, enable_ocr=False)
            cmap = _check_map(rep)
            self.assertEqual(cmap["speech_semantics_review"]["status"], "PASS")
            self.assertEqual(cmap["speech_semantics_review"]["metrics"]["asr_backend"], "openai_compat")
            self.assertEqual(rep["coverage"]["speech_semantics"], "ASR_VERIFIED")

    def test_transcribe_mp4_audio_returns_unverified_when_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = FactoryConfig(
                root_dir=Path(tmp),
                env={"EVAL_ASR_MODE": "off"},
                registry=FactoryConfig.from_root(Path(tmp)).registry,
            )
            mp4 = _make_video_mp4(Path(tmp) / "a.mp4", duration_s=1.0)
            res = transcribe_mp4_audio(mp4, config=cfg)
            self.assertFalse(res["available"])
            self.assertEqual(res["status"], "UNVERIFIED")
            self.assertEqual(res["backend"], "none")


class TestIndependentVlmIsolation(unittest.TestCase):
    def test_detect_eval_vlm_backend_ignores_generator_llm_and_prefers_eval_vlm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_cfg = FactoryConfig.from_root(Path(tmp))

            # Generator LLM_* only (text DeepSeek), NO EVAL_VLM_*, NO bl CLI -> MUST return none!
            cfg_gen_only = FactoryConfig(
                root_dir=Path(tmp),
                env={
                    "LLM_MODE": "openai_compat",
                    "LLM_API_KEY": "sk-gen-deepseek",
                    "LLM_BASE_URL": "https://api.deepseek.com/v1",
                    "LLM_MODEL": "deepseek-chat",
                },
                registry=base_cfg.registry,
            )
            with (
                patch("factory.eval_multimodal.shutil.which", return_value=None),
                patch.dict(os.environ, {}, clear=True),
            ):
                det_none = detect_eval_vlm_backend(cfg_gen_only)
            self.assertEqual(det_none["backend"], "none")
            self.assertFalse(det_none["configured"])

            # Dedicated EVAL_VLM_* configured alongside LLM_* -> picks EVAL_VLM_* and isolated=True!
            cfg_isolated = FactoryConfig(
                root_dir=Path(tmp),
                env={
                    "LLM_MODE": "openai_compat",
                    "LLM_API_KEY": "sk-gen-deepseek",
                    "LLM_BASE_URL": "https://api.deepseek.com/v1",
                    "LLM_MODEL": "deepseek-chat",
                    "EVAL_VLM_MODE": "auto",
                    "EVAL_VLM_API_KEY": "sk-eval-vlm",
                    "EVAL_VLM_BASE_URL": "https://eval-vlm.example.com/v1",
                    "EVAL_VLM_MODEL": "qwen3-vl-plus",
                },
                registry=base_cfg.registry,
            )
            det_vlm = detect_eval_vlm_backend(cfg_isolated)
            self.assertEqual(det_vlm["backend"], "openai_compat")
            self.assertEqual(det_vlm["model"], "qwen3-vl-plus")
            self.assertEqual(det_vlm["base_url"], "https://eval-vlm.example.com/v1")
            self.assertTrue(det_vlm["isolated"])
            self.assertTrue(det_vlm["configured"])

    def test_call_independent_eval_vlm_success_and_graceful_http_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            sheet = tdir / "sheet_000.jpg"
            Image.new("RGB", (320, 180), "#223344").save(sheet, format="JPEG")
            cfg = FactoryConfig(
                root_dir=tdir,
                env={
                    "EVAL_VLM_MODE": "openai_compat",
                    "EVAL_VLM_API_KEY": "sk-eval-secret",
                    "EVAL_VLM_BASE_URL": "https://eval-vlm.example.com/v1",
                    "EVAL_VLM_MODEL": "qwen3-vl-plus",
                },
                registry=FactoryConfig.from_root(tdir).registry,
            )

            # 1. Success response
            ok_resp = MagicMock()
            ok_resp.status_code = 200
            ok_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "narrative_score_1_to_5": 4,
                                    "visual_score_1_to_5": 5,
                                    "summary": "画面清晰、节奏紧凑",
                                    "issues": [],
                                }
                            )
                        }
                    }
                ]
            }
            with patch("factory.eval_multimodal.httpx.post", return_value=ok_resp) as m_post:
                res_ok = call_independent_eval_vlm(
                    cfg,
                    contact_sheets=[sheet],
                    srt_text="[0.0s-3.0s] 测试字幕",
                    user_goal="测试视频",
                    script_summary="- s01: 第一幕",
                    coverage_note="仅 1Hz 截图",
                )
            self.assertTrue(res_ok["available"])
            self.assertEqual(res_ok["status"], "PASS")
            self.assertTrue(res_ok["isolated_from_generator"])
            self.assertEqual(res_ok["narrative_score_1_to_5"], 4)
            self.assertEqual(res_ok["visual_score_1_to_5"], 5)
            self.assertIn("eval-vlm.example.com", m_post.call_args.args[0])

            # 2. HTTP 401 -> graceful UNVERIFIED, NEVER crashes!
            err_resp = MagicMock()
            err_resp.status_code = 401
            err_resp.text = "Unauthorized"
            with patch("factory.eval_multimodal.httpx.post", return_value=err_resp):
                res_err = call_independent_eval_vlm(
                    cfg,
                    contact_sheets=[sheet],
                    srt_text="[0.0s-3.0s] 测试字幕",
                    user_goal="测试视频",
                    script_summary="- s01: 第一幕",
                    coverage_note="仅 1Hz 截图",
                )
            self.assertFalse(res_err["available"])
            self.assertEqual(res_err["status"], "UNVERIFIED")
            self.assertIn("401", res_err["error"])

    def test_detect_eval_asr_backend_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_cfg = FactoryConfig.from_root(Path(tmp))
            cfg_api = FactoryConfig(
                root_dir=Path(tmp),
                env={
                    "EVAL_ASR_MODE": "openai_compat",
                    "EVAL_ASR_API_KEY": "sk-asr",
                    "EVAL_ASR_BASE_URL": "https://asr.example.com/v1",
                    "EVAL_ASR_MODEL": "whisper-1",
                },
                registry=base_cfg.registry,
            )
            det = detect_eval_asr_backend(cfg_api)
            self.assertEqual(det["backend"], "openai_compat")
            self.assertTrue(det["configured"])
            self.assertEqual(det["model"], "whisper-1")


class TestIncrementalContactSheetReuse(unittest.TestCase):
    def test_untouched_sheet_pages_are_reused_without_rewriting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # 42s video -> 3 contact sheets: sheet_000 (0-20s), sheet_001 (20-40s), sheet_002 (40-42s)
            mp4 = _make_video_mp4(tdir / "long42.mp4", duration_s=42.0, width=320, height=180, fps=10)
            ev_dir = tdir / "evidence"

            # Full initial generation
            sheets1 = _generate_contact_sheets(
                mp4,
                ev_dir,
                timeline_scenes=[],
                case_id="reuse_test",
                duration_s=42.0,
            )
            self.assertEqual(len(sheets1), 3)
            s0 = ev_dir / "sheet_000.jpg"
            s1 = ev_dir / "sheet_001.jpg"
            s2 = ev_dir / "sheet_002.jpg"
            self.assertTrue(s0.is_file() and s1.is_file() and s2.is_file())

            # Stamp sentinel mtimes so we can assert exact reuse vs regeneration
            old_t = time.time() - 120.0
            for p in (s0, s1, s2):
                os.utime(p, (old_t, old_t))
            s0_mtime_before = s0.stat().st_mtime_ns
            s1_mtime_before = s1.stat().st_mtime_ns
            s2_mtime_before = s2.stat().st_mtime_ns

            # Only change range [22.0, 28.0] -> ONLY sheet_001 should be regenerated!
            sheets2 = _generate_contact_sheets(
                mp4,
                ev_dir,
                timeline_scenes=[],
                case_id="reuse_test",
                duration_s=42.0,
                changed_time_ranges=[(22.0, 28.0)],
            )
            self.assertEqual(len(sheets2), 3)
            self.assertEqual(s0.stat().st_mtime_ns, s0_mtime_before, "sheet_000 must be reused untouched")
            self.assertGreater(s1.stat().st_mtime_ns, s1_mtime_before, "sheet_001 must be regenerated")
            self.assertEqual(s2.stat().st_mtime_ns, s2_mtime_before, "sheet_002 must be reused untouched")


if __name__ == "__main__":
    unittest.main()
