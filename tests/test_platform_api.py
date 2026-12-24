import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from pptx import Presentation
from pptx.util import Inches

from factory.schema import VideoScript, save_script
from factory.tts.qwen import QWEN_TTS_PRESET_VOICES
from factory.web.jobs import BuildJobManager
from factory.web.server import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent


def _copy_stage(tmp_root: Path) -> None:
    shutil.copytree(REPO_ROOT / "stage", tmp_root / "stage")


def _make_sample_pptx_bytes() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    tb_title = slide.shapes.add_textbox(Inches(0.5), Inches(0.4), Inches(8.0), Inches(0.9))
    tb_title.text_frame.text = "平台架构总览"
    tb_body = slide.shapes.add_textbox(Inches(1.0), Inches(1.8), Inches(7.0), Inches(3.2))
    tb_body.text_frame.text = "核心指标：吞吐量提升 3 倍，延迟降低 60%。"
    slide.notes_slide.notes_text_frame.text = "这页重点讲解平台架构的核心吞吐量与延迟指标。"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _wait_task_done(client, task_id: str, timeout_sec: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_sec
    last = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/tasks/{task_id}")
        last = resp.get_json()
        if last.get("status") in ("succeeded", "failed", "cancelled"):
            return last
        time.sleep(0.03)
    return last


def _collect_sse_payloads(client, url: str) -> list[dict]:
    resp = client.get(url)
    body = resp.get_data(as_text=True)
    resp.close()
    payloads = []
    for chunk in body.split("\n\n"):
        for line in chunk.splitlines():
            if line.startswith("data: "):
                try:
                    payloads.append(json.loads(line[len("data: ") :]))
                except ValueError:
                    pass
    return payloads


class TestPlatformAPI(unittest.TestCase):
    def setUp(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_", "LLM_", "DASHSCOPE_", "QWEN_"))
        }
        self._env_patcher = patch.dict(os.environ, clean_env, clear=True)
        self._env_patcher.start()

    def tearDown(self) -> None:
        self._env_patcher.stop()

    def test_qwen_settings_voices_and_test_qwen_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            app = create_app(root_dir=root)
            client = app.test_client()

            with patch("factory.tts.qwen._read_bailian_config_key", return_value=""):
                get_res = client.get("/api/settings")
                self.assertEqual(get_res.status_code, 200)
                data = get_res.get_json()
                self.assertEqual(data["qwen_presets"], QWEN_TTS_PRESET_VOICES)
                self.assertFalse(data["qwen_key_detected"])
                self.assertEqual(data["qwen_key_source"], "")
                for key in ("DASHSCOPE_API_KEY", "QWEN_TTS_MODEL", "QWEN_TTS_VOICE", "QWEN_TTS_INSTRUCTION"):
                    self.assertIn(key, data["settings"])
                self.assertTrue(data["settings"]["DASHSCOPE_API_KEY"]["is_secret"])

                # Update Qwen settings & secret key
                put_res = client.put(
                    "/api/settings",
                    json={
                        "values": {
                            "DASHSCOPE_API_KEY": "sk-dashscope-secret-987654321",
                            "QWEN_TTS_MODEL": "qwen3-tts-instruct-flash",
                            "QWEN_TTS_VOICE": "Cherry",
                            "QWEN_TTS_INSTRUCTION": "请用温和清晰的讲师口吻",
                        }
                    },
                )
                self.assertEqual(put_res.status_code, 200)
                put_json = put_res.get_json()
                self.assertTrue(put_json["qwen_key_detected"])
                self.assertEqual(put_json["qwen_key_source"], "DASHSCOPE_API_KEY")
                self.assertTrue(put_json["settings"]["DASHSCOPE_API_KEY"]["configured"])
                self.assertNotIn("sk-dashscope-secret-987654321", json.dumps(put_json))
                self.assertEqual(put_json["settings"]["QWEN_TTS_MODEL"]["value"], "qwen3-tts-instruct-flash")
                self.assertEqual(put_json["settings"]["QWEN_TTS_VOICE"]["value"], "Cherry")
                self.assertEqual(
                    put_json["settings"]["QWEN_TTS_INSTRUCTION"]["value"],
                    "请用温和清晰的讲师口吻",
                )

                # GET /api/voices exposes qwen builtin with configured model & voice
                voices_res = client.get("/api/voices")
                self.assertEqual(voices_res.status_code, 200)
                builtins = voices_res.get_json()["builtins"]
                qwen_item = next((b for b in builtins if b.get("profile") == "qwen"), None)
                self.assertIsNotNone(qwen_item)
                self.assertEqual(qwen_item["provider"], "qwen")
                self.assertEqual(qwen_item["label"], "阿里千问语音（Qwen3-TTS / CosyVoice）")
                self.assertEqual(qwen_item["model"], "qwen3-tts-instruct-flash")
                self.assertEqual(qwen_item["voice"], "Cherry")
                self.assertTrue(qwen_item["configured"])

            # POST /api/voices/test-qwen delegates to test_qwen_tts_key and writes ops log
            fake_probe = {
                "granted": True,
                "status": 200,
                "message": "千问语音合成已连通（qwen3-tts-instruct-flash / Cherry）",
                "model": "qwen3-tts-instruct-flash",
                "voice": "Cherry",
                "key_source": "DASHSCOPE_API_KEY",
            }
            with patch("factory.web.server.test_qwen_tts_key", return_value=fake_probe) as mock_probe:
                probe_res = client.post("/api/voices/test-qwen", json={})
            self.assertEqual(probe_res.status_code, 200)
            self.assertEqual(probe_res.get_json(), fake_probe)
            mock_probe.assert_called_once()

            logs = client.get("/api/logs?module=tts").get_json()
            self.assertGreaterEqual(logs["total"], 1)
            self.assertIn("千问语音连通测试", logs["items"][0]["message"])
            self.assertIsNotNone(logs["items"][0]["duration_ms"])

    def test_async_ppt_ingest_highlight_only_polish_director_and_tasks_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            app = create_app(root_dir=root)
            client = app.test_client()

            # Create project
            self.assertEqual(client.post("/api/projects", json={"slug": "async-course"}).status_code, 201)

            # 1. Async PPT ingest (?async=1) -> 202 + progress 10->35->75->100
            pptx_bytes = _make_sample_pptx_bytes()
            with patch("factory.ppt_ingest.shutil.which", return_value=None):
                ing_res = client.post(
                    "/api/projects/async-course/ingest-ppt?async=1",
                    data={"files": (io.BytesIO(pptx_bytes), "course.pptx"), "tts_profile": "draft"},
                    content_type="multipart/form-data",
                )
                self.assertEqual(ing_res.status_code, 202, ing_res.get_json())
                ing_task = ing_res.get_json()
                self.assertEqual(ing_task["kind"], "ppt_ingest")
                self.assertEqual(ing_task["slug"], "async-course")

                sse_events = _collect_sse_payloads(client, f"/api/tasks/{ing_task['id']}/events")
                self.assertGreaterEqual(len(sse_events), 1)
                self.assertEqual(sse_events[-1]["status"], "succeeded")
                self.assertEqual(sse_events[-1]["progress_pct"], 100)

            done_ing = client.get(f"/api/tasks/{ing_task['id']}").get_json()
            self.assertEqual(done_ing["status"], "succeeded")
            self.assertEqual(done_ing["progress_pct"], 100)
            self.assertEqual(done_ing["outputs"]["scene_count"], 1)

            # Inspect original spoken line before highlight_only
            proj_before = client.get("/api/projects/async-course").get_json()
            orig_lines = [
                ln["text"]
                for sc in proj_before["script"]["scenes"]
                for b in sc["beats"]
                for ln in b["lines"]
            ]
            self.assertTrue(len(orig_lines) >= 1)

            # Read ppt_structure to find a non-title element ID for spotlight verification
            struct_path = root / "projects" / "async-course" / "work" / "ppt_structure.json"
            struct = json.loads(struct_path.read_text(encoding="utf-8"))
            slide_els = struct["slides"][0]["elements"]
            target_el = next((e for e in slide_els if e.get("kind") != "title"), slide_els[0])

            # 2. Async narrate-ppt with notes_policy="highlight_only" -> 202 + kind="ai_highlight"
            hl_reply = json.dumps(
                {
                    "scenes": [
                        {
                            "id": "s01",
                            "highlights": [
                                {"beat_id": "b01", "focus_element": target_el["id"]},
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            )
            with patch("factory.ppt_narrator._call_llm_text", return_value=hl_reply):
                hl_res = client.post(
                    "/api/projects/async-course/narrate-ppt",
                    json={"notes_policy": "highlight_only", "async": True},
                )
                self.assertEqual(hl_res.status_code, 202, hl_res.get_json())
                hl_task = hl_res.get_json()
                self.assertEqual(hl_task["kind"], "ai_highlight")

                hl_events = _collect_sse_payloads(client, f"/api/tasks/{hl_task['id']}/events")
                self.assertEqual(hl_events[-1]["status"], "succeeded")
                self.assertEqual(hl_events[-1]["progress_pct"], 100)

            done_hl = client.get(f"/api/tasks/{hl_task['id']}").get_json()
            self.assertEqual(done_hl["status"], "succeeded")
            self.assertTrue(done_hl["outputs"]["narration_summary"]["locked_lines_verified"])
            self.assertEqual(done_hl["outputs"]["narration_summary"]["spotlights_added"], 1)

            # Verify spoken lines were 100% locked while spotlight was populated
            proj_after_hl = client.get("/api/projects/async-course").get_json()
            after_lines = [
                ln["text"]
                for sc in proj_after_hl["script"]["scenes"]
                for b in sc["beats"]
                for ln in b["lines"]
            ]
            self.assertEqual(after_lines, orig_lines)
            self.assertIsNotNone(proj_after_hl["script"]["scenes"][0]["beats"][0]["spotlight"])

            # Invalid notes_policy rejected with 400
            bad_policy = client.post(
                "/api/projects/async-course/narrate-ppt",
                json={"notes_policy": "invalid_policy"},
            )
            self.assertEqual(bad_policy.status_code, 400)

            # 3. Async narrate-ppt with rewrite_all -> kind="ai_narrate"
            nar_reply = json.dumps(
                {
                    "scenes": [
                        {
                            "id": "s01",
                            "beats": [
                                {"id": "b01", "focus_element": target_el["id"], "lines": ["异步生成的课程讲解词。"]}
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            )
            with patch("factory.ppt_narrator._call_llm_text", return_value=nar_reply):
                nar_res = client.post(
                    "/api/projects/async-course/narrate-ppt",
                    json={"notes_policy": "rewrite_all", "async": True},
                )
                self.assertEqual(nar_res.status_code, 202)
                nar_task = nar_res.get_json()
                self.assertEqual(nar_task["kind"], "ai_narrate")
                done_nar = _wait_task_done(client, nar_task["id"])
                self.assertEqual(done_nar["status"], "succeeded")

            # 4. Async polish -> kind="ai_polish"
            pol_reply = json.dumps(
                {
                    "scenes": [
                        {"id": "s01", "beats": [{"id": "b01", "lines": ["异步润色后的台词。"]}]}
                    ]
                },
                ensure_ascii=False,
            )
            with patch("factory.ai_polish._call_llm_text", return_value=pol_reply):
                pol_res = client.post(
                    "/api/projects/async-course/polish",
                    json={"scene_id": "s01", "style": "podcast", "async": True},
                )
                self.assertEqual(pol_res.status_code, 202)
                pol_task = pol_res.get_json()
                self.assertEqual(pol_task["kind"], "ai_polish")
                done_pol = _wait_task_done(client, pol_task["id"])
                self.assertEqual(done_pol["status"], "succeeded")

            # 5. Async generate-ai-script -> kind="ai_director"
            client.post(
                "/api/projects/async-course/upload",
                data={"files": (io.BytesIO("# 课程说明\n介绍平台能力。".encode("utf-8")), "intro.md")},
                content_type="multipart/form-data",
            )
            dir_reply = json.dumps(
                {
                    "title": "异步编导课程",
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "hero",
                            "title": "开场白",
                            "beats": [{"id": "b01", "lines": ["这是异步编导生成的开场。"]}],
                        }
                    ],
                },
                ensure_ascii=False,
            )
            with patch("factory.ai_director._call_llm_text", return_value=dir_reply):
                dir_res = client.post(
                    "/api/projects/async-course/generate-ai-script",
                    json={"brief": "简洁讲解", "async": True},
                )
                self.assertEqual(dir_res.status_code, 202)
                dir_task = dir_res.get_json()
                self.assertEqual(dir_task["kind"], "ai_director")
                done_dir = _wait_task_done(client, dir_task["id"])
                self.assertEqual(done_dir["status"], "succeeded", done_dir)

            # 6. GET /api/tasks filtering & stats, plus 404 check
            all_tasks = client.get("/api/tasks?slug=async-course&limit=20").get_json()
            self.assertEqual(len(all_tasks["tasks"]), 5)
            self.assertEqual(all_tasks["stats"]["succeeded"], 5)
            hl_only = client.get("/api/tasks?kind=ai_highlight&status=succeeded").get_json()
            self.assertEqual(len(hl_only["tasks"]), 1)
            self.assertEqual(client.get("/api/tasks/nonexistent-id").status_code, 404)

    def test_task_cancel_via_tasks_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            mgr = BuildJobManager(root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            started = threading.Event()
            release = threading.Event()

            def slow_worker(emit_progress, check_cancel):
                emit_progress(20, "运行中", "等待取消信号")
                started.set()
                release.wait(timeout=5)
                check_cancel()
                return {}

            task = mgr.submit_task("ai_highlight", "cancel-proj", "可取消任务", slow_worker)
            self.assertTrue(started.wait(timeout=2))

            cancel_res = client.post(f"/api/tasks/{task['id']}/cancel")
            self.assertEqual(cancel_res.status_code, 200)
            self.assertTrue(cancel_res.get_json()["cancel_requested"])
            release.set()

            done = _wait_task_done(client, task["id"])
            self.assertEqual(done["status"], "cancelled")
            self.assertEqual(client.post("/api/tasks/missing-task/cancel").status_code, 404)

    def test_structured_logs_query_entry_and_redacted_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            mgr = BuildJobManager(root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            # Trigger API logs and write an entry containing sensitive fields
            client.post("/api/projects", json={"slug": "log-proj"})
            client.put("/api/settings", json={"values": {"DASHSCOPE_API_KEY": "sk-ultra-secret-0001"}})
            secret_entry = mgr.get_logger().log(
                "ERROR",
                "tts",
                "调用失败 Authorization: Bearer live-bearer-secret-999",
                project="log-proj",
                job_id="job-err-1",
                duration_ms=420,
                detail={"api_key": "sk-raw-secret-12345", "code": "InvalidApiKey"},
            )

            # Query with filters
            q_res = client.get("/api/logs?level=ERROR&module=tts&project=log-proj&job_id=job-err-1&q=InvalidApiKey")
            self.assertEqual(q_res.status_code, 200)
            q_json = q_res.get_json()
            self.assertEqual(q_json["total"], 1)
            self.assertEqual(q_json["items"][0]["id"], secret_entry["id"])

            # Single entry fetch & 404
            single_res = client.get(f"/api/logs/{secret_entry['id']}")
            self.assertEqual(single_res.status_code, 200)
            self.assertEqual(single_res.get_json()["detail"]["api_key"], "***REDACTED***")
            self.assertEqual(client.get("/api/logs/does-not-exist").status_code, 404)

            # Export redacted diagnostics bundle
            exp_res = client.get("/api/logs/export")
            self.assertEqual(exp_res.status_code, 200)
            self.assertEqual(
                exp_res.headers.get("Content-Disposition"),
                'attachment; filename="factory-diagnostics.json"',
            )
            raw_text = exp_res.get_data(as_text=True)
            self.assertNotIn("sk-ultra-secret-0001", raw_text)
            self.assertNotIn("live-bearer-secret-999", raw_text)
            self.assertNotIn("sk-raw-secret-12345", raw_text)
            bundle = json.loads(raw_text)
            self.assertIn("items", bundle)
            self.assertGreaterEqual(bundle["total"], 2)

    def test_skills_center_list_get_and_recommend(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            app = create_app(root_dir=root)
            client = app.test_client()

            list_res = client.get("/api/skills")
            self.assertEqual(list_res.status_code, 200)
            skills = list_res.get_json()["skills"]
            ids = {s["id"] for s in skills}
            self.assertIn("ppt-lecture", ids)
            self.assertIn("knowledge-explainer", ids)

            one_res = client.get("/api/skills/ppt-lecture")
            self.assertEqual(one_res.status_code, 200)
            one = one_res.get_json()
            self.assertEqual(one["id"], "ppt-lecture")
            self.assertTrue(len(one["guide_markdown"]) > 20)

            self.assertEqual(client.get("/api/skills/unknown-skill").status_code, 404)

            rec_ppt = client.post(
                "/api/skills/recommend",
                json={"files": ["lesson01.pptx"], "intent": "原画课件录制"},
            )
            self.assertEqual(rec_ppt.status_code, 200)
            self.assertEqual(rec_ppt.get_json()["skill_id"], "ppt-lecture")

            rec_doc = client.post(
                "/api/skills/recommend",
                json={"files": ["guide.md"], "intent": "技术知识科普图解"},
            )
            self.assertEqual(rec_doc.status_code, 200)
            self.assertEqual(rec_doc.get_json()["skill_id"], "knowledge-explainer")

    def test_stage_gate_confirm_reset_and_dashboard_kpis(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            mgr = BuildJobManager(root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            # Create project 1 (in progress)
            p1_res = client.post("/api/projects", json={"slug": "stage-proj"})
            self.assertEqual(p1_res.status_code, 201)
            st0 = p1_res.get_json()["stage_state"]
            self.assertEqual(st0["stage_map"]["ingest"]["status"], "pending")
            self.assertEqual(st0["stage_map"]["script"]["status"], "locked")
            self.assertFalse(st0["can_build"])

            # Save script -> ingest completed, script needs_confirm
            save_res = client.put(
                "/api/projects/stage-proj/script",
                json={
                    "script": {
                        "meta": {"title": "阶段门控测试", "tts": {"profile": "draft"}},
                        "scenes": [
                            {
                                "id": "s01",
                                "template": "hero",
                                "title": "开场",
                                "beats": [{"id": "b01", "lines": [{"text": "欢迎观看。"}]}],
                            }
                        ],
                    }
                },
            )
            self.assertEqual(save_res.status_code, 200)
            self.assertEqual(save_res.get_json()["stage_state"]["stage_map"]["script"]["status"], "needs_confirm")

            # Cannot confirm voice before script
            bad_order = client.post("/api/projects/stage-proj/stages/confirm", json={"stage": "voice"})
            self.assertEqual(bad_order.status_code, 400)

            # Confirm script -> unlocks voice
            c1 = client.post("/api/projects/stage-proj/stages/confirm", json={"stage": "script"})
            self.assertEqual(c1.status_code, 200)
            self.assertEqual(c1.get_json()["stage_state"]["stage_map"]["script"]["status"], "completed")
            self.assertEqual(c1.get_json()["stage_state"]["stage_map"]["voice"]["status"], "needs_confirm")
            self.assertFalse(c1.get_json()["stage_state"]["can_build"])

            # Confirm voice -> unlocks build
            c2 = client.post("/api/projects/stage-proj/stages/confirm", json={"stage": "voice"})
            self.assertEqual(c2.status_code, 200)
            self.assertEqual(c2.get_json()["stage_state"]["stage_map"]["voice"]["status"], "completed")
            self.assertTrue(c2.get_json()["stage_state"]["can_build"])

            # Reset downstream from script -> locks voice & build again
            rst = client.post("/api/projects/stage-proj/stages/reset", json={"from_stage": "script"})
            self.assertEqual(rst.status_code, 200)
            self.assertEqual(rst.get_json()["stage_state"]["stage_map"]["script"]["status"], "needs_confirm")
            self.assertEqual(rst.get_json()["stage_state"]["stage_map"]["voice"]["status"], "locked")
            self.assertFalse(rst.get_json()["stage_state"]["can_build"])

            # Create project 2 (delivered with passed QA)
            p2_dir = root / "projects" / "delivered-proj"
            (p2_dir / "output").mkdir(parents=True, exist_ok=True)
            save_script(
                VideoScript.model_validate(
                    {
                        "meta": {"title": "已交付成片", "tts": {"profile": "draft"}},
                        "scenes": [
                            {
                                "id": "s01",
                                "template": "hero",
                                "title": "封面",
                                "beats": [{"id": "b01", "lines": [{"text": "成片测试。"}]}],
                            }
                        ],
                    }
                ),
                p2_dir / "script.yaml",
            )
            (p2_dir / "output" / "delivered-proj.mp4").write_bytes(b"mp4-demo")
            (p2_dir / "output" / "qa_report.json").write_text(json.dumps({"passed": True}), encoding="utf-8")

            # Verify GET /api/projects includes stage_state on every item
            list_res = client.get("/api/projects")
            self.assertEqual(list_res.status_code, 200)
            proj_items = list_res.get_json()["projects"]
            self.assertEqual(len(proj_items), 2)
            for item in proj_items:
                self.assertIn("stage_state", item)
                self.assertIn("stages", item["stage_state"])

            # Log one ERROR so error_logs_count > 0
            mgr.get_logger().log("ERROR", "render", "模拟渲染异常", project="stage-proj")

            # Verify GET /api/dashboard KPIs and payload shape
            dash_res = client.get("/api/dashboard")
            self.assertEqual(dash_res.status_code, 200)
            dash = dash_res.get_json()
            kpis = dash["kpis"]
            self.assertEqual(kpis["total_projects"], 2)
            self.assertEqual(kpis["delivered_projects"], 1)
            self.assertEqual(kpis["running_tasks"], 0)
            self.assertGreaterEqual(kpis["error_logs_count"], 1)
            self.assertGreaterEqual(kpis["skills_count"], 2)
            self.assertEqual(len(dash["recent_projects"]), 2)
            self.assertIsInstance(dash["recent_tasks"], list)
            self.assertIn("ffmpeg", dash["env"])
            self.assertIn("polish", dash["env"])


if __name__ == "__main__":
    unittest.main()
