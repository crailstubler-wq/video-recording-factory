import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from factory.ai_director import generate_ai_script_from_inputs
from factory.ai_polish import (
    detect_polish_backend,
    polish_scene,
    polish_script,
    restore_polish_backup,
)
from factory.config import FactoryConfig
from factory.draft_gen import generate_draft_from_inputs
from factory.schema import VideoScript, load_script


class TestDraftGenAndAIPolish(unittest.TestCase):
    def setUp(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_", "LLM_", "DASHSCOPE_"))
        }
        self._env_patcher = patch.dict(os.environ, clean_env, clear=True)
        self._env_patcher.start()

    def tearDown(self) -> None:
        self._env_patcher.stop()

    def test_generate_draft_from_markdown_and_image_creates_valid_script_and_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "rag-guide"
            inputs = proj / "inputs"
            inputs.mkdir(parents=True)
            (inputs / "guide.md").write_text(
                "# 企业级 RAG 落地实战\n\n"
                "这是一份面向工程团队的检索增强架构指南，覆盖切片与评估。\n\n"
                "## 核心挑战\n"
                "- 检索召回率低：传统分块容易割裂上下文语义。\n"
                "- 幻觉难以溯源：缺少引用编号与可信度校验。\n"
                "- 延迟波动大：重排模型在高峰期容易形成瓶颈。\n\n"
                "## 系统架构\n"
                "我们采用离线多路索引与在线两阶段召回重排。\n"
                "所有文档在入库时统一清洗并保留段落元信息。\n",
                encoding="utf-8",
            )
            Image.new("RGB", (1280, 720), color=(30, 80, 150)).save(inputs / "arch.png")

            script = generate_draft_from_inputs(
                proj,
                tts_profile="draft",
                aspect_ratio="16:9",
                theme="tech-dark",
            )

            self.assertEqual(script.meta.title, "企业级 RAG 落地实战")
            self.assertEqual(script.meta.tts.profile, "draft")
            templates = [s.template for s in script.scenes]
            self.assertEqual(templates[0], "hero")
            self.assertEqual(templates[-1], "summary")
            self.assertIn("bullets", templates)
            self.assertIn("split_media", templates)

            split_scene = next(s for s in script.scenes if s.template == "split_media")
            self.assertEqual(split_scene.media_path, "inputs/arch.png")

            self.assertTrue((proj / "script.yaml").is_file())
            self.assertTrue((proj / "script_preview.md").is_file())
            reloaded = load_script(proj / "script.yaml")
            self.assertEqual(len(reloaded.scenes), len(script.scenes))

    def test_generate_draft_rejects_empty_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "empty_proj"
            (proj / "inputs").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "未找到"):
                generate_draft_from_inputs(proj)

    def _sample_script(self) -> VideoScript:
        return VideoScript.model_validate(
            {
                "meta": {"title": "PPT 讲解", "tts": {"profile": "draft"}},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "slide_deck",
                        "title": "架构总览",
                        "slide_image": "work/ppt_slides/slide_001.png",
                        "framing": "safe",
                        "beats": [
                            {
                                "id": "b01",
                                "spotlight": {"x": 10, "y": 20, "w": 50, "h": 40},
                                "lines": [
                                    {"text": "架构总览。核心模块一。核心模块二。", "tts_text": "旧读法"}
                                ],
                            }
                        ],
                    },
                    {
                        "id": "s02",
                        "template": "bullets",
                        "title": "核心优势",
                        "items": [{"title": "快", "detail": "硬件加速"}],
                        "beats": [
                            {
                                "id": "b01",
                                "reveal_index": 0,
                                "lines": [{"text": "硬件加速渲染很快。"}],
                            }
                        ],
                    },
                ],
            }
        )

    def test_polish_scene_via_openai_http_preserves_visual_fields_and_supports_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "LLM_API_KEY=sk-test-123\nLLM_BASE_URL=https://api.example.test/v1\nLLM_MODEL=qwen-plus\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            self.assertEqual(detect_polish_backend(cfg)["backend"], "openai_compat")

            proj = root / "projects" / "demo"
            proj.mkdir(parents=True)
            script = self._sample_script()

            fake_resp = MagicMock()
            fake_resp.status_code = 200
            fake_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "scenes": [
                                        {
                                            "id": "s01",
                                            "beats": [
                                                {
                                                    "id": "b01",
                                                    "lines": [
                                                        "我们先来看整体架构总览。",
                                                        "画面高亮区域展示了两个核心模块。",
                                                    ],
                                                }
                                            ],
                                        }
                                    ]
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

            with patch("factory.ai_polish.httpx.post", return_value=fake_resp) as mock_post:
                updated = polish_scene(script, "s01", style="lecture", config=cfg, project_dir=proj)
                self.assertTrue(mock_post.call_args.args[0].endswith("/chat/completions"))
                self.assertEqual(mock_post.call_args.kwargs["headers"]["Authorization"], "Bearer sk-test-123")

            # Visual fields remain untouched
            s1 = updated.scenes[0]
            self.assertEqual(s1.template, "slide_deck")
            self.assertEqual(s1.slide_image, "work/ppt_slides/slide_001.png")
            self.assertEqual(s1.beats[0].spotlight.w, 50)
            self.assertEqual([ln.text for ln in s1.beats[0].lines], [
                "我们先来看整体架构总览。",
                "画面高亮区域展示了两个核心模块。",
            ])
            # Stale tts_text cleared on modified line
            self.assertEqual(s1.beats[0].lines[0].tts_text, "")
            # Untouched scene 2 stays identical
            self.assertEqual(updated.scenes[1].beats[0].lines[0].text, "硬件加速渲染很快。")

            # Backup written and restorable
            backup = proj / "work" / "script_backup.yaml"
            self.assertTrue(backup.is_file())
            restored = restore_polish_backup(proj)
            self.assertEqual(restored.scenes[0].beats[0].lines[0].text, "架构总览。核心模块一。核心模块二。")

    def test_polish_script_falls_back_to_bl_cli_and_rejects_malformed_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = FactoryConfig.from_root(root)
            script = self._sample_script()

            payload_json = json.dumps(
                {
                    "scenes": [
                        {"id": "s01", "beats": [{"id": "b01", "lines": ["第一页口语化润色。"]}]},
                        {"id": "s02", "beats": [{"id": "b01", "lines": ["第二页口语化润色。"]}]},
                    ]
                },
                ensure_ascii=False,
            )
            bl_stdout = json.dumps({"content": f"```json\n{payload_json}\n```"}, ensure_ascii=False)
            ok_proc = subprocess.CompletedProcess(["bl"], 0, stdout=bl_stdout, stderr="")

            with patch("factory.ai_polish.shutil.which", return_value="/opt/homebrew/bin/bl"), \
                 patch("factory.ai_polish.subprocess.run", return_value=ok_proc) as mock_run:
                self.assertEqual(detect_polish_backend(cfg)["backend"], "bl_cli")
                polished = polish_script(script, style="podcast", config=cfg)
                self.assertEqual(mock_run.call_count, 1)

            self.assertEqual(polished.scenes[0].beats[0].lines[0].text, "第一页口语化润色。")
            self.assertEqual(polished.scenes[1].beats[0].reveal_index, 0)
            self.assertEqual(polished.scenes[1].beats[0].lines[0].text, "第二页口语化润色。")

            # Malformed response must raise ValueError without mutating original script
            bad_proc = subprocess.CompletedProcess(["bl"], 0, stdout="not json at all", stderr="")
            with patch("factory.ai_polish.shutil.which", return_value="/opt/homebrew/bin/bl"), \
                 patch("factory.ai_polish.subprocess.run", return_value=bad_proc):
                with self.assertRaises(ValueError):
                    polish_scene(script, "s01", style="brief", config=cfg)

            # No LLM_API_KEY and no bl CLI raises clear RuntimeError
            with patch("factory.ai_polish.shutil.which", return_value=None):
                self.assertEqual(detect_polish_backend(cfg)["backend"], "none")
                with self.assertRaisesRegex(RuntimeError, "LLM_API_KEY"):
                    polish_scene(script, "s01", style="lecture", config=cfg)

    def test_llm_mode_and_ai_director_multi_template_with_hallucinated_media_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("LLM_MODE=disabled\nLLM_API_KEY=sk-ignored\n", encoding="utf-8")
            cfg_disabled = FactoryConfig.from_root(root)
            self.assertEqual(detect_polish_backend(cfg_disabled)["backend"], "none")

            (root / ".env").write_text(
                "LLM_MODE=openai_compat\nLLM_API_KEY=sk-dir-test\nLLM_MODEL=qwen-plus\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            self.assertEqual(detect_polish_backend(cfg)["backend"], "openai_compat")

            proj = root / "projects" / "director-demo"
            inputs = proj / "inputs"
            inputs.mkdir(parents=True)
            (inputs / "plan.md").write_text("# 新架构改造\n\n从旧方案演进到流水线架构。", encoding="utf-8")
            Image.new("RGB", (800, 450), (40, 100, 180)).save(inputs / "arch.png")

            ai_payload = {
                "title": "新架构改造实战",
                "subtitle": "从单体到确定性流水线",
                "scenes": [
                    {
                        "id": "s01",
                        "template": "hero",
                        "tag": "ARCH",
                        "title": "新架构改造实战",
                        "beats": [{"id": "b01", "lines": ["大家好，今天拆解架构演进方案。"]}],
                    },
                    {
                        "id": "s02",
                        "template": "split_media",
                        "title": "核心架构图",
                        "media_path": "inputs/arch.png",
                        "media_side": "right",
                        "items": [{"title": "采样级对齐", "detail": "零漂移"}],
                        "beats": [{"id": "b01", "reveal_index": 0, "lines": ["右侧展示了核心数据流。"]}],
                    },
                    {
                        "id": "s03",
                        "template": "split_media",
                        "title": "幻觉图片路径应自动降级",
                        "media_path": "inputs/nonexistent.png",
                        "items": [{"title": "兜底安全", "detail": "降级为 bullets"}],
                        "beats": [{"id": "b01", "reveal_index": 0, "lines": ["无效配图路径会自动安全降级。"]}],
                    },
                    {
                        "id": "s04",
                        "template": "comparison",
                        "title": "新旧方案对比",
                        "left_title": "旧方案",
                        "right_title": "新方案",
                        "rows": [{"dimension": "同步精度", "left": "漂移数秒", "right": "采样级零漂移"}],
                        "beats": [{"id": "b01", "reveal_index": 0, "lines": ["对比可以看出同步精度大幅提升。"]}],
                    },
                ],
            }
            fake_resp = MagicMock(status_code=200)
            fake_resp.json.return_value = {
                "choices": [{"message": {"content": json.dumps(ai_payload, ensure_ascii=False)}}]
            }
            with patch("factory.ai_polish.httpx.post", return_value=fake_resp):
                script = generate_ai_script_from_inputs(
                    proj,
                    config=cfg,
                    brief="面向研发团队，强调对比优势",
                    tts_profile="draft",
                )

            self.assertEqual([s.template for s in script.scenes], ["hero", "split_media", "bullets", "comparison"])
            self.assertEqual(script.scenes[1].media_path, "inputs/arch.png")
            self.assertTrue((proj / "script.yaml").is_file())
            self.assertTrue((proj / "script_preview.md").is_file())


if __name__ == "__main__":
    unittest.main()
