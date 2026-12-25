import json
import math
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from factory.ai_director import _sanitize_ai_scenes, generate_ai_script_from_inputs
from factory.config import FactoryConfig
from factory.doc_digest import (
    build_structured_source_digest,
    check_numeric_grounding,
    extract_numeric_claims,
)
from factory.qa import run_qa_checks
from factory.schema import TimelineManifest, VideoScript, save_script


def _make_qa_fixture(root: Path, duration_sec: int = 1):
    output_dir = root / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = output_dir / f"{root.name}.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=160x90:rate=30:duration={duration_sec}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=48000:duration={duration_sec}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            str(mp4_path),
        ],
        check=True,
    )
    total_ms = duration_sec * 1000
    manifest = TimelineManifest.model_validate(
        {
            "fps": 30,
            "width": 160,
            "height": 90,
            "total_samples": duration_sec * 24000,
            "total_duration_ms": total_ms,
            "total_frames": duration_sec * 30,
            "scenes": [
                {
                    "scene_id": "s01",
                    "scene_index": 0,
                    "start_sample": 0,
                    "end_sample": duration_sec * 24000,
                    "start_ms": 0,
                    "end_ms": total_ms,
                    "duration_ms": total_ms,
                    "frame_count": duration_sec * 30,
                    "audio_path": "work/scenes_audio/s01.wav",
                    "beats": [
                        {
                            "beat_id": "b01",
                            "beat_index": 0,
                            "local_start_ms": 100,
                            "local_end_ms": total_ms - 100,
                            "anim_end_ms": min(total_ms - 100, 580),
                        }
                    ],
                    "subtitles": [
                        {
                            "index": 1,
                            "text": "测试字幕",
                            "local_start_ms": 100,
                            "local_end_ms": total_ms - 100,
                            "global_start_ms": 100,
                            "global_end_ms": total_ms - 100,
                        }
                    ],
                }
            ],
        }
    )
    srt_path = output_dir / f"{root.name}.srt"
    srt_path.write_text(f"1\n00:00:00,100 --> 00:00:00,{total_ms - 100:03d}\n测试字幕\n", encoding="utf-8")
    return mp4_path, manifest, srt_path


class TestDocDigest(unittest.TestCase):
    def test_two_doc_digest_preserves_doc2_exception_and_headings_within_budget(self):
        doc1_parts = ["# 第一篇：长主报告"]
        for i in range(1, 70):
            filler_para = f"章节{i}常规背景介绍说明文字，用于模拟较长主文档中的铺垫段落内容。" * 10
            doc1_parts.append(f"## 章节 {i}\n{filler_para}")
            if i % 15 == 0:
                doc1_parts.append("内部常规版权页脚声明文字，请勿外传仅供内部学习参考。")
        doc1 = "\n\n".join(doc1_parts)
        self.assertGreater(len(doc1), 20000)

        doc2_exception = "例外：仅限企业版管理员在 2026 年前启用该开关，禁止对普通访客开放。"
        doc2 = (
            "# 第二篇：上线限制附录\n\n"
            + ("补充说明段落文字内容。" * 200)
            + "\n\n## 核心限制与例外\n\n"
            + doc2_exception
            + "\n\n| 指标 | 基线 | 目标 |\n| --- | --- | --- |\n| 成本下降 | 10% | 30% |\n"
        )
        self.assertGreaterEqual(len(doc2), 2000)

        digest = build_structured_source_digest(
            [("inputs/main.md", doc1), ("inputs/appendix.md", doc2)],
            max_chars=18000,
        )
        self.assertLessEqual(digest["digest_chars"], 18000)
        self.assertIn("inputs/main.md", digest["digest_text"])
        self.assertIn("inputs/appendix.md", digest["digest_text"])
        self.assertIn("# 第二篇：上线限制附录", digest["digest_text"])
        self.assertIn("## 核心限制与例外", digest["digest_text"])
        self.assertIn(doc2_exception, digest["digest_text"])
        self.assertIn("30%", digest["digest_text"])
        self.assertGreater(digest["coverage_by_source"]["inputs/appendix.md"], 0.8)
        self.assertGreater(digest["omitted_chars"], 0)
        # Boilerplate repeated line should appear at most once
        self.assertEqual(digest["digest_text"].count("内部常规版权页脚声明文字，请勿外传仅供内部学习参考。"), 1)

    def test_numeric_extraction_and_grounding_normalization(self):
        # Trivial ordinals must be skipped
        self.assertEqual(extract_numeric_claims("第 1 点，分 3 步走，有 2 种方案，第 100 页，编号 01，版本 v2.1.0。"), [])

        # Normalization checks: 30% / 30％ / 0.3, 1.2万 / 12000, 1,000 / 1000, 1000ms / 1s
        source_docs = [("inputs/spec.md", "本季度成本下降 0.3，服务用户 12,000 人，基础配额 1000，平均响应 1s，包体积 1GB。")]
        matched_script = [("s01/b01", "成本下降 30％，服务 1.2万 用户，配额 1,000，延迟 1000ms，大小 1024MB。")]
        res_ok = check_numeric_grounding(matched_script, source_docs)
        self.assertEqual(res_ok["status"], "grounded", res_ok)
        self.assertEqual(res_ok["ungrounded_count"], 0)
        self.assertEqual(res_ok["matched_count"], 5)

        # Fabricated 73% vs source 30% flagged; ordinals ignored
        bad_script = [("s02/b01", "第 1 点看数据：成本直接下降 73%，分 3 步落地，共 2 种模式。")]
        res_bad = check_numeric_grounding(bad_script, source_docs)
        self.assertEqual(res_bad["status"], "needs_review")
        self.assertEqual(res_bad["ungrounded_count"], 1)
        self.assertEqual(res_bad["ungrounded_claims"][0]["raw"], "73%")


class TestAIDirectorDigestAndEvidence(unittest.TestCase):
    def test_sanitize_evidence_and_new_templates(self):
        raw_scenes = [
            {
                "id": "s01",
                "template": "timeline",
                "title": "演进时间轴",
                "items": [{"value": "2024", "title": "起步", "detail": "验证可行性"}],
                "evidence": [
                    {"source": "inputs/report.md", "section": "历史", "page": 2, "excerpt": "2024 年启动"},
                    {"source": "inputs/hallucinated.md", "section": "伪造", "page": 9, "excerpt": "编造内容"},
                    {"source": "../secret.txt", "section": "越界", "page": None, "excerpt": "越界"},
                ],
                "beats": [{"id": "b01", "lines": ["回顾演进历程。"]}],
            },
            {
                "id": "s02",
                "template": "cause_chain",
                "title": "因果拆解",
                "items": [{"badge": "原因", "title": "上下文丢失", "detail": "末尾被截断"}],
                "beats": [{"id": "b01", "lines": ["再看因果链条。"]}],
            },
        ]
        cleaned = _sanitize_ai_scenes(raw_scenes, valid_images=set(), valid_sources={"inputs/report.md"})
        self.assertEqual([s["template"] for s in cleaned], ["timeline", "cause_chain"])
        self.assertEqual(len(cleaned[0]["evidence"]), 1)
        self.assertEqual(cleaned[0]["evidence"][0]["source"], "inputs/report.md")
        self.assertEqual(cleaned[0]["evidence"][0]["page"], 2)

    def test_generate_ai_script_uses_structured_digest_and_persists_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "projects" / "m2-dir"
            (pdir / "inputs").mkdir(parents=True)
            (pdir / "inputs" / "a_long.md").write_text("# 长报告\n\n" + ("常规内容填充段落。" * 2400), encoding="utf-8")
            (pdir / "inputs" / "b_short.md").write_text(
                "# 关键附录\n\n例外：仅限内网部署，成本下降 30%。",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            captured = []

            reply = json.dumps(
                {
                    "title": "多文档编导",
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "cause_chain",
                            "title": "约束与收益",
                            "items": [{"badge": "限制", "title": "仅限内网", "detail": "成本降 30%"}],
                            "evidence": [
                                {"source": "inputs/b_short.md", "section": "关键附录", "page": None, "excerpt": "仅限内网部署"},
                                {"source": "inputs/missing.md", "section": "幻觉", "page": 1, "excerpt": "不存在"},
                            ],
                            "beats": [{"id": "b01", "lines": ["仅限内网部署，成本下降 30%。"]}],
                        }
                    ],
                },
                ensure_ascii=False,
            )

            def _fake_llm(prompt, _cfg):
                captured.append(prompt)
                return reply

            with patch("factory.ai_director._call_llm_text", side_effect=_fake_llm):
                script = generate_ai_script_from_inputs(pdir, config=cfg, brief="总结全部文档")

            self.assertEqual(len(captured), 1)
            self.assertIn("例外：仅限内网部署，成本下降 30%。", captured[0])
            self.assertIn("timeline", captured[0])
            self.assertIn("cause_chain", captured[0])
            self.assertEqual(script.scenes[0].template, "cause_chain")
            self.assertEqual([e.source for e in script.scenes[0].evidence], ["inputs/b_short.md"])

            digest_file = pdir / "work" / "source_digest.json"
            self.assertTrue(digest_file.is_file())
            summary = json.loads(digest_file.read_text(encoding="utf-8"))
            self.assertIn("inputs/a_long.md", summary["coverage_by_source"])
            self.assertIn("inputs/b_short.md", summary["coverage_by_source"])
            self.assertGreaterEqual(summary["coverage_by_source"]["inputs/b_short.md"], 0.99)
            self.assertTrue(summary["warnings"])


class TestQAFactGrounding(unittest.TestCase):
    def test_qa_fact_grounding_review_warning_and_hard_fail_on_fake_citation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fg-proj"
            (root / "inputs").mkdir(parents=True)
            (root / "inputs" / "metrics.md").write_text("# 指标\n\n本季成本下降 30%。", encoding="utf-8")
            _mp4, manifest, srt = _make_qa_fixture(root, duration_sec=1)

            # 1. Valid citation + ungrounded 73% -> passed=True, status="needs_review"
            review_script = VideoScript.model_validate(
                {
                    "meta": {"title": "核验测试"},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "hero",
                            "title": "标题",
                            "evidence": [{"source": "inputs/metrics.md", "section": "指标", "excerpt": "成本下降 30%"}],
                            "beats": [{"id": "b01", "lines": [{"text": "第 1 点：成本暴降 73%，分 3 步完成，共 2 种模式。"}]}],
                        }
                    ],
                }
            )
            save_script(review_script, root / "script.yaml")
            r_warn = run_qa_checks(root, manifest, srt)
            fg = r_warn["checks"]["fact_grounding"]
            self.assertTrue(fg["passed"])
            self.assertEqual(fg["status"], "needs_review")
            self.assertEqual(fg["citations_verified"], 1)
            self.assertEqual([c["raw"] for c in fg["ungrounded_claims"]], ["73%"])
            self.assertTrue(r_warn["passed"], r_warn)

            # 2. Fake / missing citation -> hard fail
            bad_cite_script = VideoScript.model_validate(
                {
                    "meta": {"title": "假引用测试"},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "hero",
                            "title": "标题",
                            "evidence": [{"source": "inputs/fake.md", "section": "无"}],
                            "beats": [{"id": "b01", "lines": [{"text": "成本下降 30%。"}]}],
                        }
                    ],
                }
            )
            save_script(bad_cite_script, root / "script.yaml")
            r_fail = run_qa_checks(root, manifest, srt)
            self.assertFalse(r_fail["checks"]["fact_grounding"]["passed"])
            self.assertEqual(r_fail["checks"]["fact_grounding"]["status"], "citation_error")
            self.assertFalse(r_fail["passed"])


if __name__ == "__main__":
    unittest.main()
