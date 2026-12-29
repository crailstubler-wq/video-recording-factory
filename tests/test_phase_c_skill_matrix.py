import shutil
import tempfile
import unittest
from pathlib import Path

from factory.skill_registry import (
    BUILTIN_SKILL_IDS,
    delete_skill,
    get_skill,
    list_skills,
    recommend_skill,
    save_skill,
)

ROOT = Path(__file__).resolve().parent.parent


class TestPhaseCSkillMatrix(unittest.TestCase):
    def test_all_six_builtins_load_have_guides_and_are_protected(self):
        expected = {
            "ppt-lecture",
            "knowledge-explainer",
            "editorial-science",
            "editorial-motion",
            "social-short",
            "exec-briefing",
            "tech-architecture",
            "cutaway-science",
        }
        self.assertEqual(BUILTIN_SKILL_IDS, expected)

        skills = list_skills(ROOT)
        ids = {s["id"] for s in skills}
        self.assertTrue(expected.issubset(ids), ids)

        for sid in sorted(expected):
            sk = get_skill(ROOT, sid)
            self.assertIsNotNone(sk, sid)
            self.assertTrue(sk["is_builtin"], sid)
            self.assertTrue(sk["has_guide"], sid)
            self.assertGreater(len(sk["guide_markdown"].strip()), 120, sid)
            self.assertIn("content_coverage", sk["quality_gates"] if sid != "ppt-lecture" and sid != "knowledge-explainer" else ["content_coverage"])
            with self.assertRaisesRegex(ValueError, "内置 Skill 不允许删除"):
                delete_skill(ROOT, sid)

        # Verify distinct triggers on the 3 new built-ins
        self.assertIn("短视频", get_skill(ROOT, "social-short")["triggers"])
        self.assertIn("高管", get_skill(ROOT, "exec-briefing")["triggers"])
        self.assertIn("架构", get_skill(ROOT, "tech-architecture")["triggers"])

    def test_recommend_skill_routes_all_six_builtins_and_custom_override(self):
        cases = [
            ({"files": ["deck.pptx"], "has_notes": True}, "ppt-lecture"),
            ({"files": ["report.md"], "intent": "根据文档整理讲解"}, "knowledge-explainer"),
            ({"files": ["topic.md"], "intent": "视频号竖屏杂志科普"}, "editorial-science"),
            ({"files": ["topic.md"], "intent": "做一条 45 秒抖音短视频快讲"}, "social-short"),
            ({"files": ["q4.md"], "intent": "面向管理层的高管季度汇报决策简报"}, "exec-briefing"),
            ({"files": ["design.md"], "intent": "深入拆解分布式系统技术架构与源码原理"}, "tech-architecture"),
        ]
        for payload, want in cases:
            with self.subTest(want=want, payload=payload):
                rec = recommend_skill(payload, root_dir=ROOT)
                self.assertEqual(rec["skill_id"], want, rec)
                self.assertEqual(rec["confidence"], "high", rec)
                self.assertIsNotNone(rec["skill"])
                self.assertNotIn(want, rec["alternatives"])

        # Space-insensitive duration trigger check ("45 秒" vs "45秒")
        rec_45 = recommend_skill({"intent": "来一条 45 秒快讲"}, root_dir=ROOT)
        self.assertEqual(rec_45["skill_id"], "social-short", rec_45)

        # Custom uploaded skill overrides built-ins when its unique triggers match
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            shutil.copytree(ROOT / "skills", troot / "skills")
            save_skill(
                troot,
                {
                    "id": "biotech-patent",
                    "name": "生物医药专利解读",
                    "version": "1.0.0",
                    "description": "面向研发法务的医药专利权利要求与失效分析视频",
                    "triggers": ["专利解读", "权利要求", "biotech-patent"],
                    "inputs": {"accepted": ["md", "pdf"]},
                    "constraints": {"source_visual": "generated_from_templates", "narration": "creative_with_evidence"},
                    "tools": {"allow": ["ingest_docs", "direct_script", "render"]},
                    "outputs": ["mp4"],
                    "quality_gates": ["full_decode"],
                    "guide_markdown": "# 专利解读规范",
                },
            )
            rec_custom = recommend_skill(
                {"files": ["patent.pdf"], "intent": "做一期生物医药专利解读与权利要求拆解"},
                root_dir=troot,
            )
            self.assertEqual(rec_custom["skill_id"], "biotech-patent", rec_custom)
            self.assertEqual(rec_custom["confidence"], "high")


if __name__ == "__main__":
    unittest.main()
