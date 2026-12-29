import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.web.server import create_app

ROOT = Path(__file__).resolve().parent.parent

SAMPLE_PLAN_JSON = json.dumps(
    {
        "title": "网闸单心跳线为什么是行业标准？",
        "subtitle": "2+1 物理隔离与立体高可用拆解",
        "hook": "只插一根心跳线不是偷工减料，而是六大厂商 100% 统一的最优工程解。",
        "audience": "评审专家与运维团队",
        "scenes": [
            {
                "id": "s01",
                "title": "只插一根线，是偷工减料吗？",
                "motion_tone": "light",
                "visual_metaphor": "双网闸机箱间连一根红线，四周弹出质疑气泡后反转亮出绿标。",
                "spoken_lines": ["看到两台网闸之间只插了一根心跳线。", "恰恰相反，全行业都只插一根。"],
                "evidence": [{"source": "inputs/report.md", "section": "概述", "excerpt": "六大厂商均采用单心跳直连"}],
            },
            {
                "id": "s02",
                "title": "千兆通道，只用了 0.002%",
                "motion_tone": "dark",
                "visual_metaphor": "暗场千兆粗管道里飘过一粒极小蓝点脉冲，特写标出 0.002%。",
                "spoken_lines": ["日常心跳流量不到零点零二兆。", "占千兆口还不到百分之零点零零二。"],
                "evidence": [{"source": "inputs/report.md", "section": "带宽", "excerpt": "心跳流量小于0.02Mbps"}],
            },
        ],
    },
    ensure_ascii=False,
)

REVISED_PLAN_JSON = json.dumps(
    {
        "title": "网闸单心跳线为什么是行业标准？",
        "subtitle": "结合央行 2025 规范的权威拆解",
        "hook": "只插一根心跳线不是偷工减料，央行 2025 规范同样以此为基线。",
        "audience": "评审专家与运维团队",
        "scenes": [
            {
                "id": "s01",
                "title": "只插一根线，是偷工减料吗？",
                "motion_tone": "light",
                "visual_metaphor": "双网闸机箱间连一根红线，四周弹出质疑气泡后反转亮出央行与六大厂商背书。",
                "spoken_lines": ["看到两台网闸之间只插了一根心跳线。", "连央行规范都只要求单硬件心跳线。"],
                "evidence": [{"source": "inputs/report.md", "section": "概述", "excerpt": "六大厂商均采用单心跳直连"}],
            },
        ],
    },
    ensure_ascii=False,
)

SAMPLE_MOTION_REPLY = json.dumps(
    {
        "motion_concept": "双机箱单心跳线与反转绿标",
        "motion_tone": "light",
        "motion_code": (
            'M.headline("只插一根线，", "是偷工减料吗？");\n'
            'const p1 = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);\n'
            'const p2 = M.clamp(M.spring(M.t - M.beat(1).start, "bouncy"), 0, 1);\n'
            'M.path([[M.safeLeft + 60, M.cy], [M.safeRight - 60, M.cy]], p1, { color: M.C.accent, width: 10, dot: true });\n'
            'if (p2 > 0.05) M.pill(M.cx, M.cy + 140, "100% 行业标准", { bg: M.C.green, alpha: p2 });\n'
        ),
    },
    ensure_ascii=False,
)


class TestDirectorPlanWebWorkflow(unittest.TestCase):
    def test_parse_composite_voice_keys(self):
        from factory.director_plan import _parse_tts_spec

        v = _parse_tts_spec("volc:multi_male_m191_v3_uranus_bigtts")
        self.assertEqual(v["profile"], "pro")
        self.assertEqual(v["provider"], "volcengine")
        self.assertEqual(v["voice"], "multi_male_m191_v3_uranus_bigtts")
        self.assertEqual(v["resource_id"], "seed-tts-3.0")

        q = _parse_tts_spec("qwen:Ethan")
        self.assertEqual(q["profile"], "qwen")
        self.assertEqual(q["voice"], "Ethan")

        c = _parse_tts_spec("clone:my-voice")
        self.assertEqual(c["profile"], "my-voice")

    def test_generate_edit_revise_and_commit_director_plan_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / "stage", root / "stage")
            app = create_app(root_dir=root)
            client = app.test_client()

            # 1. Create doc project with 3:4 60fps editorial-motion defaults
            cr = client.post(
                "/api/projects",
                json={
                    "slug": "plan-demo",
                    "project_type": "markdown",
                    "theme": "editorial-motion",
                    "aspect_ratio": "3:4",
                    "fps": 60,
                },
            )
            self.assertEqual(cr.status_code, 201)
            client.post(
                "/api/projects/plan-demo/save-markdown",
                json={"filename": "report.md", "content": "# 网闸 HA\n六大厂商均采用单心跳直连，心跳流量小于0.02Mbps。"},
            )

            # 2. Gate 1 & 2: Generate Director Plan (sync for deterministic test)
            with patch("factory.director_plan._call_llm_text", return_value=SAMPLE_PLAN_JSON):
                r_gen = client.post("/api/projects/plan-demo/director-plan", json={"brief": "重点讲反常识", "async": False})
            self.assertEqual(r_gen.status_code, 200, r_gen.get_data(as_text=True))
            plan = r_gen.get_json()["plan"]
            self.assertEqual(len(plan["scenes"]), 2)
            self.assertEqual(plan["scenes"][1]["motion_tone"], "dark")

            # Verify project detail exposes director_plan cleanly for refresh recovery
            detail = client.get("/api/projects/plan-demo").get_json()
            self.assertIsNotNone(detail["director_plan"])
            self.assertEqual(detail["director_plan"]["title"], plan["title"])

            # 3. Direct user inline edit via PUT
            plan["hook"] = "手动微调后的核心钩子"
            r_put = client.put("/api/projects/plan-demo/director-plan", json={"plan": plan})
            self.assertEqual(r_put.status_code, 200)
            self.assertEqual(r_put.get_json()["plan"]["hook"], "手动微调后的核心钩子")

            # 4. Natural-language AI revision via POST /revise
            with patch("factory.director_plan._call_llm_text", return_value=REVISED_PLAN_JSON):
                r_rev = client.post(
                    "/api/projects/plan-demo/director-plan/revise",
                    json={"feedback": "精简成1幕，突出央行2025规范", "async": False},
                )
            self.assertEqual(r_rev.status_code, 200, r_rev.get_data(as_text=True))
            revised = r_rev.get_json()["plan"]
            self.assertEqual(len(revised["scenes"]), 1)
            self.assertIn("央行", revised["hook"])

            # 5. Gate 3 Commit: script.yaml + macOS offline TTS timeline + verified 60fps code_motion!
            with patch("factory.motion_coder._call_llm_text", return_value=SAMPLE_MOTION_REPLY):
                r_commit = client.post(
                    "/api/projects/plan-demo/director-plan/commit",
                    json={
                        "plan": revised,
                        "tts_profile": "draft",
                        "synthesize_audio": True,
                        "generate_code": True,
                        "verify_in_browser": True,
                        "async": False,
                    },
                )
            self.assertEqual(r_commit.status_code, 200, r_commit.get_data(as_text=True))
            body = r_commit.get_json()
            self.assertTrue(body["result"]["ok"])
            self.assertTrue(body["result"]["timeline_ready"])
            self.assertEqual(body["result"]["upgraded_count"], 1)
            sc0 = body["project"]["script"]["scenes"][0]
            self.assertEqual(sc0["template"], "code_motion")
            self.assertIn("M.headline", sc0["motion_code"])

            # 6. Verify async=True paths return 202 with top-level task id/status and succeed
            import time
            with patch("factory.director_plan._call_llm_text", return_value=SAMPLE_PLAN_JSON):
                r_async = client.post("/api/projects/plan-demo/director-plan", json={"brief": "异步策划", "async": True})
                self.assertEqual(r_async.status_code, 202, r_async.get_data(as_text=True))
                job_data = r_async.get_json()
                self.assertIn("id", job_data)
                self.assertIn("status", job_data)
                for _ in range(40):
                    st = client.get(f"/api/tasks/{job_data['id']}").get_json()
                    if st["status"] in ("succeeded", "failed"):
                        break
                    time.sleep(0.05)
                self.assertEqual(st["status"], "succeeded", st)


if __name__ == "__main__":
    unittest.main()
