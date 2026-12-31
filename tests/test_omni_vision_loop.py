from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from factory.config import FactoryConfig, VoiceRegistry
from factory.eval_multimodal import (
    DASHSCOPE_COMPAT_BASE_URL,
    DEFAULT_OMNI_MODEL,
    call_independent_eval_vlm,
    compare_asr_with_srt,
    detect_eval_asr_backend,
    detect_eval_vlm_backend,
    review_scene_frame_with_vlm,
    transcribe_mp4_audio,
)
from factory.video_eval import evaluate_project
from tests.test_video_eval_v1 import (
    _build_project_fixture,
    _check_map,
    _make_video_mp4,
    _write_narration_wav,
)


def _make_cfg(tmp: Path, env: dict[str, str]) -> FactoryConfig:
    return FactoryConfig(
        root_dir=tmp,
        env=dict(env),
        registry=VoiceRegistry(tmp / "voices" / "profiles.json"),
    )


def _make_png_bytes(width: int = 1600, height: int = 900, color: str = "#1c2833") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


class TestOmniBackendDetection(unittest.TestCase):
    def test_vlm_auto_prefers_dashscope_omni_over_bl_cli_and_respects_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)

            # 1. DASHSCOPE_API_KEY in .env beats bl_cli even when `bl` is installed
            cfg_dash = _make_cfg(
                tdir,
                {
                    "LLM_MODE": "openai_compat",
                    "LLM_BASE_URL": "https://api.deepseek.com/v1",
                    "LLM_MODEL": "deepseek-chat",
                    "DASHSCOPE_API_KEY": "sk-dash-live-test",
                },
            )
            with patch("factory.eval_multimodal.shutil.which", return_value="/usr/local/bin/bl"):
                det = detect_eval_vlm_backend(cfg_dash)
            self.assertTrue(det["configured"])
            self.assertEqual(det["backend"], "openai_compat")
            self.assertEqual(det["base_url"], DASHSCOPE_COMPAT_BASE_URL)
            self.assertEqual(det["model"], DEFAULT_OMNI_MODEL)
            self.assertEqual(det["key_source"], "DASHSCOPE_API_KEY")
            self.assertTrue(det["isolated"])
            self.assertIn("qwen3.8-omni-flash", det["reason"])

            # 2. EVAL_VLM_MODE=off disables VLM even when DASHSCOPE_API_KEY is present
            cfg_off = _make_cfg(
                tdir,
                {
                    "EVAL_VLM_MODE": "off",
                    "DASHSCOPE_API_KEY": "sk-dash-live-test",
                },
            )
            det_off = detect_eval_vlm_backend(cfg_off)
            self.assertFalse(det_off["configured"])
            self.assertEqual(det_off["backend"], "none")
            self.assertEqual(det_off["mode"], "off")

            # 3. Explicit EVAL_VLM_* overrides DASHSCOPE_API_KEY
            cfg_explicit = _make_cfg(
                tdir,
                {
                    "DASHSCOPE_API_KEY": "sk-dash-live-test",
                    "EVAL_VLM_API_KEY": "sk-custom-vlm",
                    "EVAL_VLM_BASE_URL": "https://custom-vlm.example.com/v1",
                    "EVAL_VLM_MODEL": "gpt-4o-mini",
                },
            )
            det_exp = detect_eval_vlm_backend(cfg_explicit)
            self.assertTrue(det_exp["configured"])
            self.assertEqual(det_exp["backend"], "openai_compat")
            self.assertEqual(det_exp["base_url"], "https://custom-vlm.example.com/v1")
            self.assertEqual(det_exp["model"], "gpt-4o-mini")
            self.assertEqual(det_exp["key_source"], "EVAL_VLM_API_KEY")
            self.assertTrue(det_exp["isolated"])

            # 4. Empty FactoryConfig does not leak host env DASHSCOPE_API_KEY
            cfg_empty = _make_cfg(tdir, {})
            with (
                patch("factory.eval_multimodal.shutil.which", return_value=None),
                patch.dict(os.environ, {"DASHSCOPE_API_KEY": "sk-host-leak"}, clear=False),
            ):
                det_empty = detect_eval_vlm_backend(cfg_empty)
            self.assertFalse(det_empty["configured"])
            self.assertEqual(det_empty["backend"], "none")

            # 5. Same DashScope model as generator sets isolated=False
            cfg_same = _make_cfg(
                tdir,
                {
                    "LLM_BASE_URL": DASHSCOPE_COMPAT_BASE_URL,
                    "LLM_MODEL": DEFAULT_OMNI_MODEL,
                    "DASHSCOPE_API_KEY": "sk-dash-live-test",
                },
            )
            det_same = detect_eval_vlm_backend(cfg_same)
            self.assertTrue(det_same["configured"])
            self.assertFalse(det_same["isolated"])

    def test_asr_auto_prefers_dashscope_omni_audio_over_bl_cli_and_respects_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)

            # 1. DASHSCOPE_API_KEY -> omni_audio prioritized over bl_cli when local whisper absent
            cfg_dash = _make_cfg(tdir, {"DASHSCOPE_API_KEY": "sk-dash-asr"})
            with (
                patch("factory.eval_multimodal._detect_local_whisper_engine", return_value=None),
                patch("factory.eval_multimodal.shutil.which", return_value="/usr/local/bin/bl"),
            ):
                det = detect_eval_asr_backend(cfg_dash)
            self.assertTrue(det["configured"])
            self.assertEqual(det["backend"], "omni_audio")
            self.assertEqual(det["base_url"], DASHSCOPE_COMPAT_BASE_URL)
            self.assertEqual(det["model"], DEFAULT_OMNI_MODEL)
            self.assertEqual(det["key_source"], "DASHSCOPE_API_KEY")

            # 2. Local whisper still takes priority over omni_audio in auto mode
            with patch("factory.eval_multimodal._detect_local_whisper_engine", return_value="faster_whisper"):
                det_local = detect_eval_asr_backend(cfg_dash)
            self.assertTrue(det_local["configured"])
            self.assertEqual(det_local["backend"], "local_whisper")

            # 3. Explicit EVAL_ASR_* takes highest priority
            cfg_exp = _make_cfg(
                tdir,
                {
                    "DASHSCOPE_API_KEY": "sk-dash-asr",
                    "EVAL_ASR_API_KEY": "sk-whisper-api",
                    "EVAL_ASR_BASE_URL": "https://asr.example.com/v1",
                    "EVAL_ASR_MODEL": "whisper-1",
                },
            )
            with patch("factory.eval_multimodal._detect_local_whisper_engine", return_value="faster_whisper"):
                det_exp = detect_eval_asr_backend(cfg_exp)
            self.assertEqual(det_exp["backend"], "openai_compat")
            self.assertEqual(det_exp["model"], "whisper-1")

            # 4. EVAL_ASR_MODE=off disables ASR cleanly
            cfg_off = _make_cfg(tdir, {"EVAL_ASR_MODE": "off", "DASHSCOPE_API_KEY": "sk-dash-asr"})
            det_off = detect_eval_asr_backend(cfg_off)
            self.assertFalse(det_off["configured"])
            self.assertEqual(det_off["backend"], "none")


class TestOmniAudioTranscriptionAndVideoEval(unittest.TestCase):
    def test_transcribe_mp4_audio_omni_audio_single_and_chunked_and_video_eval_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            pdir = _build_project_fixture(
                tdir,
                slug="omni_asr_proj",
                duration_s=4.0,
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            mp4_path = pdir / "output" / "omni_asr_proj.mp4"
            cfg = _make_cfg(tdir, {"DASHSCOPE_API_KEY": "sk-dash-audio-key"})

            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "reasoning_content": "先听一下数字30%和100、70分钟",
                            "content": "系统吞吐量提升30%，效率明显改善。总耗时从100分钟下降到70分钟。",
                        }
                    }
                ]
            }

            with (
                patch("factory.eval_multimodal._detect_local_whisper_engine", return_value=None),
                patch("factory.eval_multimodal.httpx.post", return_value=mock_resp) as m_post,
            ):
                asr_res = transcribe_mp4_audio(mp4_path, config=cfg, work_dir=pdir / "work")

            self.assertTrue(asr_res["available"], asr_res)
            self.assertEqual(asr_res["status"], "PASS")
            self.assertEqual(asr_res["backend"], "omni_audio")
            self.assertEqual(asr_res["model"], DEFAULT_OMNI_MODEL)
            self.assertIn("70分钟", asr_res["text"])
            self.assertEqual(len(asr_res["segments"]), 1)
            self.assertAlmostEqual(asr_res["segments"][0]["start_s"], 0.0, delta=0.05)
            self.assertAlmostEqual(asr_res["segments"][0]["end_s"], 4.0, delta=0.2)

            # Verify exact DashScope OpenAI-compatible input_audio payload
            call_args = m_post.call_args
            self.assertEqual(call_args.args[0], f"{DASHSCOPE_COMPAT_BASE_URL}/chat/completions")
            self.assertEqual(call_args.kwargs["headers"]["Authorization"], "Bearer sk-dash-audio-key")
            payload = call_args.kwargs["json"]
            self.assertEqual(payload["model"], DEFAULT_OMNI_MODEL)
            self.assertGreaterEqual(payload["max_tokens"], 800)
            parts = payload["messages"][0]["content"]
            audio_part = next(p for p in parts if p.get("type") == "input_audio")
            self.assertEqual(audio_part["input_audio"]["format"], "wav")
            self.assertTrue(audio_part["input_audio"]["data"].startswith("data:audio/wav;base64,"))

            # Verify compare_asr_with_srt passes cleanly
            cues = [
                {"start_s": 0.1, "end_s": 1.9, "text": "系统吞吐量提升 30%，效率明显改善。"},
                {"start_s": 2.1, "end_s": 3.9, "text": "总耗时从 100 分钟下降到 70 分钟。"},
            ]
            cmp_res = compare_asr_with_srt(asr_res, cues)
            self.assertEqual(cmp_res["status"], "PASS", cmp_res)
            self.assertEqual(cmp_res["missing_numbers"], [])

            # End-to-end through evaluate_project(..., enable_asr=True)
            with (
                patch("factory.eval_multimodal._detect_local_whisper_engine", return_value=None),
                patch("factory.eval_multimodal.httpx.post", return_value=mock_resp),
            ):
                rep = evaluate_project(pdir, config=cfg, enable_asr=True, enable_ocr=False)

            cmap = _check_map(rep)
            sem = cmap["speech_semantics_review"]
            self.assertEqual(sem["status"], "PASS", sem)
            self.assertEqual(sem["metrics"]["asr_backend"], "omni_audio")
            self.assertEqual(sem["metrics"]["asr_model"], DEFAULT_OMNI_MODEL)
            self.assertEqual(rep["coverage"]["speech_semantics"], "ASR_VERIFIED")

            # Discrepancy path -> REVIEW in speech_semantics_review & coverage
            bad_resp = MagicMock()
            bad_resp.status_code = 200
            bad_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": "系统吞吐量提升30%，效率明显改善。总耗时从100分钟下降到95分钟。"
                        }
                    }
                ]
            }
            with (
                patch("factory.eval_multimodal._detect_local_whisper_engine", return_value=None),
                patch("factory.eval_multimodal.httpx.post", return_value=bad_resp),
            ):
                rep_rev = evaluate_project(pdir, config=cfg, enable_asr=True, enable_ocr=False)
            cmap_rev = _check_map(rep_rev)
            self.assertEqual(cmap_rev["speech_semantics_review"]["status"], "REVIEW")
            self.assertEqual(cmap_rev["speech_semantics_review"]["metrics"]["asr_backend"], "omni_audio")
            self.assertEqual(cmap_rev["speech_semantics_review"]["metrics"]["asr_model"], DEFAULT_OMNI_MODEL)
            self.assertEqual(rep_rev["coverage"]["speech_semantics"], "REVIEW")

    def test_omni_audio_splits_over_30s_into_multiple_chunks_and_handles_http_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            wav35 = _write_narration_wav(tdir / "long35.wav", duration_s=35.0)
            mp435 = _make_video_mp4(tdir / "long35.mp4", duration_s=35.0, width=160, height=90, fps=5, audio_wav=wav35)
            cfg = _make_cfg(tdir, {"DASHSCOPE_API_KEY": "sk-dash-chunk"})

            r1 = MagicMock(status_code=200)
            r1.json.return_value = {"choices": [{"message": {"content": "前半段三十分钟测试。"}}]}
            r2 = MagicMock(status_code=200)
            r2.json.return_value = {"choices": [{"message": {"content": "后半段五秒收尾。"}}]}

            with (
                patch("factory.eval_multimodal._detect_local_whisper_engine", return_value=None),
                patch("factory.eval_multimodal.httpx.post", side_effect=[r1, r2]) as m_post,
            ):
                res = transcribe_mp4_audio(mp435, config=cfg, work_dir=tdir)

            self.assertTrue(res["available"], res)
            self.assertEqual(m_post.call_count, 2)
            self.assertEqual(len(res["segments"]), 2)
            self.assertEqual(res["segments"][0]["start_s"], 0.0)
            self.assertEqual(res["segments"][0]["end_s"], 30.0)
            self.assertEqual(res["segments"][1]["start_s"], 30.0)
            self.assertGreater(res["segments"][1]["end_s"], 34.0)
            self.assertIn("前半段三十分钟测试。", res["text"])
            self.assertIn("后半段五秒收尾。", res["text"])

            # HTTP 500 -> graceful UNVERIFIED
            r_err = MagicMock(status_code=500, text="Internal Server Error")
            with (
                patch("factory.eval_multimodal._detect_local_whisper_engine", return_value=None),
                patch("factory.eval_multimodal.httpx.post", return_value=r_err),
            ):
                res_err = transcribe_mp4_audio(mp435, config=cfg, work_dir=tdir)
            self.assertFalse(res_err["available"])
            self.assertEqual(res_err["status"], "UNVERIFIED")
            self.assertIn("500", res_err["error"])


class TestReviewSceneFrameWithVlm(unittest.TestCase):
    def test_pass_reject_generic_cards_and_graceful_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            png_bytes = _make_png_bytes(1920, 1080)
            cfg = _make_cfg(
                tdir,
                {
                    "LLM_MODEL": "deepseek-chat",
                    "DASHSCOPE_API_KEY": "sk-dash-art-director",
                },
            )

            # 1. PASS: all scores >= 4 and not generic cards
            ok_resp = MagicMock(status_code=200)
            ok_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "reasoning_content": "构图清晰，视觉隐喻贴合",
                            "content": json.dumps(
                                {
                                    "content_fit": 5,
                                    "aesthetics": 4,
                                    "legibility": 5,
                                    "is_generic_cards": False,
                                    "summary": "巨型数字与右侧依据卡层次清晰，焦点明确。",
                                    "fix_instruction": "",
                                },
                                ensure_ascii=False,
                            ),
                        }
                    }
                ]
            }
            with patch("factory.eval_multimodal.httpx.post", return_value=ok_resp) as m_post:
                res_pass = review_scene_frame_with_vlm(
                    png_bytes,
                    config=cfg,
                    scene_title="吞吐量暴涨 30%",
                    visual_metaphor="左侧 130px 巨型数字配合右侧证据卡",
                    visual_archetype="stat_impact",
                    spoken_lines=["系统吞吐量提升 30%，耗时降至 70 分钟。"],
                    aspect_ratio="16:9",
                )

            self.assertTrue(res_pass["available"])
            self.assertTrue(res_pass["passed"])
            self.assertEqual(res_pass["status"], "PASS")
            self.assertEqual(res_pass["backend"], "openai_compat")
            self.assertEqual(res_pass["model"], DEFAULT_OMNI_MODEL)
            self.assertEqual(res_pass["scores"], {"content_fit": 5, "aesthetics": 4, "legibility": 5})
            self.assertFalse(res_pass["is_generic_cards"])
            self.assertEqual(res_pass["fix_instruction"], "")

            # Check request headers, max_tokens, and image payload
            req_kwargs = m_post.call_args.kwargs
            self.assertEqual(req_kwargs["headers"]["Authorization"], "Bearer sk-dash-art-director")
            self.assertEqual(req_kwargs["timeout"], 35.0)
            self.assertGreaterEqual(req_kwargs["json"]["max_tokens"], 1200)
            content_parts = req_kwargs["json"]["messages"][0]["content"]
            img_part = next(p for p in content_parts if p.get("type") == "image_url")
            self.assertTrue(img_part["image_url"]["url"].startswith("data:image/jpeg;base64,"))

            # 2. REJECT due to low aesthetics score (<4)
            low_score_resp = MagicMock(status_code=200)
            low_score_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "content_fit": 4,
                                    "aesthetics": 2,
                                    "legibility": 4,
                                    "is_generic_cards": False,
                                    "summary": "画面元素过散，缺乏主视觉焦点。",
                                    "fix_instruction": "将核心数字放大至 130px 置于左侧 45% 区域，右侧保留单张精简证据卡。",
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
            with patch("factory.eval_multimodal.httpx.post", return_value=low_score_resp):
                res_low = review_scene_frame_with_vlm(
                    png_bytes,
                    config=cfg,
                    scene_title="吞吐量暴涨 30%",
                    visual_metaphor="左侧巨型数字",
                    visual_archetype="stat_impact",
                    spoken_lines=["系统吞吐量提升 30%"],
                )
            self.assertTrue(res_low["available"])
            self.assertFalse(res_low["passed"])
            self.assertEqual(res_low["status"], "REVIEW")
            self.assertEqual(res_low["scores"]["aesthetics"], 2)
            self.assertIn("130px", res_low["fix_instruction"])

            # 3. REJECT due to is_generic_cards=True even when all scores >= 4
            cards_resp = MagicMock(status_code=200)
            cards_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "content_fit": 4,
                                    "aesthetics": 4,
                                    "legibility": 4,
                                    "is_generic_cards": True,
                                    "summary": "三张等宽圆角卡片横排，像套模板。",
                                    "fix_instruction": "去掉三连等宽圆角卡，改用单一大字报主隐喻。",
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
            with patch("factory.eval_multimodal.httpx.post", return_value=cards_resp):
                res_cards = review_scene_frame_with_vlm(
                    png_bytes,
                    config=cfg,
                    scene_title="反常识钩子",
                    visual_metaphor="巨型冲突大字报",
                    visual_archetype="hero_statement",
                    spoken_lines=["绝大多数人第一步就做错了。"],
                )
            self.assertTrue(res_cards["available"])
            self.assertFalse(res_cards["passed"])
            self.assertEqual(res_cards["status"], "REVIEW")
            self.assertTrue(res_cards["is_generic_cards"])
            self.assertIn("大字报", res_cards["fix_instruction"])

            # 4. Graceful UNVERIFIED fallback when EVAL_VLM_MODE=off
            cfg_off = _make_cfg(tdir, {"EVAL_VLM_MODE": "off", "DASHSCOPE_API_KEY": "sk-dash-art-director"})
            res_off = review_scene_frame_with_vlm(
                png_bytes,
                config=cfg_off,
                scene_title="关闭测试",
                visual_metaphor="测试",
                visual_archetype="hero_statement",
                spoken_lines=["测试"],
            )
            self.assertFalse(res_off["available"])
            self.assertTrue(res_off["passed"])
            self.assertEqual(res_off["status"], "UNVERIFIED")
            self.assertEqual(res_off["backend"], "none")
            self.assertEqual(res_off["scores"], {})
            self.assertEqual(res_off["fix_instruction"], "")

            # 5. Graceful UNVERIFIED fallback on network exception (never crashes!)
            with patch("factory.eval_multimodal.httpx.post", side_effect=RuntimeError("timeout")):
                res_err = review_scene_frame_with_vlm(
                    png_bytes,
                    config=cfg,
                    scene_title="网络异常测试",
                    visual_metaphor="测试",
                    visual_archetype="hero_statement",
                    spoken_lines=["测试"],
                )
            self.assertFalse(res_err["available"])
            self.assertTrue(res_err["passed"])
            self.assertEqual(res_err["status"], "UNVERIFIED")
            self.assertIn("timeout", res_err["error"])

    def test_call_independent_eval_vlm_uses_dashscope_key_and_handles_empty_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            sheet = tdir / "sheet_000.jpg"
            Image.new("RGB", (320, 180), "#223344").save(sheet, format="JPEG")
            cfg = _make_cfg(
                tdir,
                {
                    "LLM_MODEL": "deepseek-chat",
                    "DASHSCOPE_API_KEY": "sk-dash-eval-vlm",
                },
            )
            empty_resp = MagicMock(status_code=200)
            empty_resp.json.return_value = {
                "choices": [{"message": {"reasoning_content": "思考中...", "content": ""}}]
            }
            with patch("factory.eval_multimodal.httpx.post", return_value=empty_resp) as m_post:
                res = call_independent_eval_vlm(
                    cfg,
                    contact_sheets=[sheet],
                    srt_text="[0.0s-2.0s] 测试",
                    user_goal="测试",
                    script_summary="- s01: 第一幕",
                    coverage_note="仅 1Hz 截图",
                )
            self.assertEqual(m_post.call_args.kwargs["headers"]["Authorization"], "Bearer sk-dash-eval-vlm")
            self.assertGreaterEqual(m_post.call_args.kwargs["json"]["max_tokens"], 1200)
            self.assertFalse(res["available"])
            self.assertEqual(res["status"], "UNVERIFIED")
            self.assertTrue(res["error"])


if __name__ == "__main__":
    unittest.main()
