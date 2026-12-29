import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from factory.schema import VideoScript, save_script

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / ".agents" / "skills" / "video-director-agent"
AUDIT_SCRIPT = SKILL_DIR / "scripts" / "audit_code_motion.py"


class TestVideoDirectorAgentSkill(unittest.TestCase):
    def test_skill_files_frontmatter_and_four_gates(self):
        skill_md = SKILL_DIR / "SKILL.md"
        ref_md = SKILL_DIR / "references" / "motion-toolkit-m.md"
        self.assertTrue(skill_md.is_file())
        self.assertTrue(ref_md.is_file())
        self.assertTrue(AUDIT_SCRIPT.is_file())

        text = skill_md.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: video-director-agent\n"))
        for marker in ("关口 ①", "关口 ②", "关口 ③", "关口 ④", "audit_code_motion.py", "video-verify"):
            self.assertIn(marker, text)

    def test_audit_script_passes_valid_scene_and_rejects_broken_scene(self):
        good_code = """
M.headline("测试主题：", "弹簧动态演示");
const p1 = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);
const p2 = M.clamp(M.spring(M.t - M.beat(1).start, "bouncy"), 0, 1);
M.path([[M.safeLeft + 40, M.cy], [M.safeRight - 40, M.cy - 180]], p1, { color: M.C.accent, width: 10, dot: true });
if (p2 > 0.02) {
  M.card(M.cx - 220, M.cy + 80, 440, 150, { radius: 20, fill: M.C.white, stroke: M.C.green, alpha: p2 });
  M.pill(M.cx, M.cy + 155, "第二拍动态校验通过", { bg: M.C.green, alpha: p2 });
}
""".strip()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pdir = tmp_path / "good_proj"
            out_dir = tmp_path / "out_good"
            pdir.mkdir()
            script = VideoScript.model_validate(
                {
                    "meta": {"title": "测试", "aspect_ratio": "3:4", "fps": 60, "theme": "editorial-motion"},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "code_motion",
                            "title": "测试主题：弹簧动态演示",
                            "motion_tone": "light",
                            "motion_code": good_code,
                            "beats": [
                                {"id": "b01", "lines": [{"text": "第一句口播测试。"}]},
                                {"id": "b02", "lines": [{"text": "第二句口播测试。"}]},
                            ],
                        }
                    ],
                }
            )
            save_script(script, pdir / "script.yaml")

            res = subprocess.run(
                [sys.executable, str(AUDIT_SCRIPT), "--project", str(pdir), "--out-dir", str(out_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            report = json.loads(res.stdout)
            self.assertTrue(report["ok"])
            self.assertTrue(Path(report["grid_image"]).is_file())
            self.assertTrue((out_dir / "s01_mid.png").is_file())
            self.assertTrue((out_dir / "s01_end.png").is_file())

            # Unsafe / forbidden code must exit non-zero
            bad_dir = tmp_path / "bad_proj"
            out_bad = tmp_path / "out_bad"
            bad_dir.mkdir()
            script.scenes[0].motion_code = "fetch('https://example.com');"
            save_script(script, bad_dir / "script.yaml")
            res_bad = subprocess.run(
                [sys.executable, str(AUDIT_SCRIPT), "--project", str(bad_dir), "--out-dir", str(out_bad)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_bad.returncode, 0)
            bad_report = json.loads(res_bad.stdout)
            self.assertFalse(bad_report["ok"])
            self.assertTrue(bad_report["scenes"][0]["errors"])


if __name__ == "__main__":
    unittest.main()
