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

    def test_project_type_persistence_legacy_inference_and_save_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            app = create_app(root_dir=root)
            client = app.test_client()

            # 1. Default project_type -> ppt / ppt-lecture
            r_ppt = client.post("/api/projects", json={"slug": "p-default"})
            self.assertEqual(r_ppt.status_code, 201)
            d_ppt = r_ppt.get_json()
            self.assertEqual(d_ppt["project_type"], "ppt")
            self.assertEqual(d_ppt["skill_id"], "ppt-lecture")
            meta_file = root / "projects" / "p-default" / "work" / "project_meta.json"
            self.assertTrue(meta_file.is_file())
            self.assertEqual(json.loads(meta_file.read_text(encoding="utf-8")), {"project_type": "ppt", "skill_id": "ppt-lecture"})

            # 2. Explicit markdown & document types + custom skill_id
            r_md = client.post("/api/projects", json={"slug": "p-md", "project_type": "markdown"})
            self.assertEqual(r_md.status_code, 201)
            self.assertEqual(r_md.get_json()["project_type"], "markdown")
            self.assertEqual(r_md.get_json()["skill_id"], "knowledge-explainer")

            r_doc = client.post(
                "/api/projects",
                json={"slug": "p-doc", "project_type": "document", "skill_id": "custom-doc-skill"},
            )
            self.assertEqual(r_doc.status_code, 201)
            self.assertEqual(r_doc.get_json()["project_type"], "document")
            self.assertEqual(r_doc.get_json()["skill_id"], "custom-doc-skill")

            # Invalid project_type rejected with 400 and does not create directory
            r_bad = client.post("/api/projects", json={"slug": "p-bad", "project_type": "video"})
            self.assertEqual(r_bad.status_code, 400)
            self.assertFalse((root / "projects" / "p-bad").exists())

            # Update meta endpoint
            r_meta = client.put("/api/projects/p-doc/meta", json={"project_type": "markdown"})
            self.assertEqual(r_meta.status_code, 200)
            self.assertEqual(r_meta.get_json()["project_type"], "markdown")
            self.assertEqual(r_meta.get_json()["skill_id"], "knowledge-explainer")

            # 3. Legacy projects without work/project_meta.json infer project_type & skill_id
            legacy_ppt = root / "projects" / "legacy-ppt"
            legacy_ppt.mkdir(parents=True, exist_ok=True)
            save_script(
                VideoScript.model_validate(
                    {
                        "meta": {"title": "老 PPT 项目", "tts": {"profile": "draft"}},
                        "scenes": [
                            {
                                "id": "s01",
                                "template": "slide_deck",
                                "title": "页1",
                                "slide_image": "work/ppt_slides/slide_01.png",
                                "beats": [{"id": "b01", "lines": [{"text": "讲解内容"}]}],
                            }
                        ],
                    }
                ),
                legacy_ppt / "script.yaml",
            )

            legacy_md = root / "projects" / "legacy-md"
            (legacy_md / "inputs").mkdir(parents=True, exist_ok=True)
            (legacy_md / "inputs" / "article.md").write_text("# 标题\n正文内容", encoding="utf-8")

            legacy_doc = root / "projects" / "legacy-doc"
            (legacy_doc / "inputs").mkdir(parents=True, exist_ok=True)
            (legacy_doc / "inputs" / "report.txt").write_text("纯文本文档内容", encoding="utf-8")

            # Check list summaries & details for all legacy projects
            summaries = {p["slug"]: p for p in client.get("/api/projects").get_json()["projects"]}
            self.assertEqual(summaries["legacy-ppt"]["project_type"], "ppt")
            self.assertEqual(summaries["legacy-ppt"]["skill_id"], "ppt-lecture")
            self.assertEqual(summaries["legacy-md"]["project_type"], "markdown")
            self.assertEqual(summaries["legacy-md"]["skill_id"], "knowledge-explainer")
            self.assertEqual(summaries["legacy-doc"]["project_type"], "document")
            self.assertEqual(summaries["legacy-doc"]["skill_id"], "knowledge-explainer")

            self.assertEqual(client.get("/api/projects/legacy-ppt").get_json()["project_type"], "ppt")
            self.assertEqual(client.get("/api/projects/legacy-md").get_json()["project_type"], "markdown")
            self.assertEqual(client.get("/api/projects/legacy-doc").get_json()["project_type"], "document")

            # 4. POST /api/projects/<slug>/save-markdown
            save_md_res = client.post(
                "/api/projects/p-md/save-markdown",
                json={"filename": "episode_01.md", "content": "# 第一期\n\n讲解核心原理与实践案例。"},
            )
            self.assertEqual(save_md_res.status_code, 200, save_md_res.get_json())
            md_detail = save_md_res.get_json()
            self.assertEqual(md_detail["saved_file"], "inputs/episode_01.md")
            self.assertTrue(any(f["name"] == "episode_01.md" for f in md_detail["inputs"]))
            self.assertIn("讲解核心原理与实践案例", md_detail["ingested_context"])

            # .txt is also accepted
            save_txt_res = client.post(
                "/api/projects/p-md/save-markdown",
                json={"filename": "notes.txt", "content": "补充要点文本"},
            )
            self.assertEqual(save_txt_res.status_code, 200)
            self.assertTrue((root / "projects" / "p-md" / "inputs" / "notes.txt").is_file())

            # Invalid filenames & empty content rejected with 400
            for bad_payload in (
                {"filename": "../escape.md", "content": "x"},
                {"filename": "sub/file.md", "content": "x"},
                {"filename": ".hidden.md", "content": "x"},
                {"filename": "evil.py", "content": "print(1)"},
                {"filename": "empty.md", "content": "   "},
            ):
                resp = client.post("/api/projects/p-md/save-markdown", json=bad_payload)
                self.assertEqual(resp.status_code, 400, f"Expected 400 for {bad_payload}")

    def test_skills_crud_builtin_protection_and_custom_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            app = create_app(root_dir=root)
            client = app.test_client()

            # Builtin skills report is_builtin=True
            initial_skills = {s["id"]: s for s in client.get("/api/skills").get_json()["skills"]}
            self.assertTrue(initial_skills["ppt-lecture"]["is_builtin"])
            self.assertTrue(initial_skills["knowledge-explainer"]["is_builtin"])

            # Invalid ID rejected with 400
            bad_id_res = client.post(
                "/api/skills",
                json={"id": "Invalid_Skill!", "name": "非法", "version": "1.0.0", "description": "desc"},
            )
            self.assertEqual(bad_id_res.status_code, 400)

            # Create custom skill -> 201
            create_payload = {
                "id": "product-demo",
                "name": "产品发布会演示",
                "version": "1.0.0",
                "description": "面向产品演示的快节奏特性展示视频规范",
                "inputs": {"accepted": ["md", "pptx"], "requirements": ["audience"]},
                "constraints": {
                    "source_visual": "generated_from_templates",
                    "narration": "concise_punchy",
                    "external_upload": "deny_by_default",
                },
                "tools": {"allow": ["ingest_docs", "direct_script", "render"]},
                "workflow": [{"id": "ingest", "tool": "ingest_docs", "depends_on": []}],
                "outputs": ["mp4", "srt"],
                "quality_gates": ["full_decode"],
                "guide_markdown": "# 产品发布会演示 Skill\n\n聚焦三大核心卖点。",
            }
            create_res = client.post("/api/skills", json=create_payload)
            self.assertEqual(create_res.status_code, 201, create_res.get_json())
            created = create_res.get_json()
            self.assertEqual(created["id"], "product-demo")
            self.assertFalse(created["is_builtin"])
            self.assertIn("聚焦三大核心卖点", created["guide_markdown"])
            self.assertTrue((root / "skills" / "product-demo" / "skill.yaml").is_file())
            self.assertTrue((root / "skills" / "product-demo" / "SKILL.md").is_file())

            # Builtins still present alongside custom skill in temp root
            after_create_ids = {s["id"] for s in client.get("/api/skills").get_json()["skills"]}
            self.assertTrue({"ppt-lecture", "knowledge-explainer", "product-demo"}.issubset(after_create_ids))

            # Duplicate create -> 409
            dup_res = client.post("/api/skills", json=create_payload)
            self.assertEqual(dup_res.status_code, 409)

            # Edit custom skill via PUT -> 200
            put_res = client.put(
                "/api/skills/product-demo",
                json={
                    "name": "产品演示（精简版）",
                    "version": "1.1.0",
                    "description": "升级后的演示规范",
                    "guide_markdown": "# 更新后的规范\n\n加入价格对比页。",
                },
            )
            self.assertEqual(put_res.status_code, 200, put_res.get_json())
            updated = put_res.get_json()
            self.assertEqual(updated["version"], "1.1.0")
            self.assertEqual(updated["name"], "产品演示（精简版）")
            self.assertIn("加入价格对比页", updated["guide_markdown"])
            self.assertFalse(updated["is_builtin"])

            # Edit builtin skill in isolated temp root -> succeeds without mutating repo
            edit_builtin = client.put(
                "/api/skills/ppt-lecture",
                json={"guide_markdown": "# 定制版 PPT 规范\n\n强化讲稿锁定校验。"},
            )
            self.assertEqual(edit_builtin.status_code, 200)
            self.assertTrue(edit_builtin.get_json()["is_builtin"])
            self.assertIn("强化讲稿锁定校验", edit_builtin.get_json()["guide_markdown"])

            # PUT nonexistent -> 404
            self.assertEqual(
                client.put("/api/skills/no-such-skill", json={"description": "x"}).status_code,
                404,
            )

            # Cannot delete builtin skills -> 400
            for builtin_id in ("ppt-lecture", "knowledge-explainer"):
                del_builtin = client.delete(f"/api/skills/{builtin_id}")
                self.assertEqual(del_builtin.status_code, 400)
                self.assertIn("内置 Skill 不允许删除", del_builtin.get_json()["error"])

            # Delete nonexistent -> 404
            self.assertEqual(client.delete("/api/skills/no-such-skill").status_code, 404)

            # Delete custom skill -> 200 and gone from disk/API
            del_custom = client.delete("/api/skills/product-demo")
            self.assertEqual(del_custom.status_code, 200)
            self.assertEqual(del_custom.get_json(), {"deleted": "product-demo"})
            self.assertEqual(client.get("/api/skills/product-demo").status_code, 404)
            self.assertFalse((root / "skills" / "product-demo").exists())

            # Ops logs captured CRUD actions
            sys_logs = client.get("/api/logs?module=system&limit=50").get_json()["items"]
            msgs = "\n".join(item["message"] for item in sys_logs)
            self.assertIn("新建自定义 Skill: product-demo", msgs)
            self.assertIn("更新 Skill 规范: product-demo", msgs)
            self.assertIn("删除自定义 Skill: product-demo", msgs)

    def test_voice_preview_sample_real_draft_cache_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            app = create_app(root_dir=root)
            client = app.test_client()

            # 1. Real draft TTS preview sample (first call -> MISS, generates WAV in voices/sample_cache)
            res1 = client.post("/api/voices/preview-sample", json={"profile": "draft"})
            try:
                self.assertEqual(res1.status_code, 200)
                self.assertIn("audio/wav", res1.headers.get("Content-Type", ""))
                self.assertEqual(res1.headers.get("X-Voice-Sample-Cache"), "MISS")
                wav_bytes_1 = res1.get_data()
            finally:
                res1.close()
            self.assertTrue(wav_bytes_1.startswith(b"RIFF"))
            self.assertGreater(len(wav_bytes_1), 1000)

            cache_dir = root / "voices" / "sample_cache"
            cached_wavs = list(cache_dir.glob("*.wav"))
            self.assertEqual(len(cached_wavs), 1)

            # 2. Repeated preview hits local cache with zero synthesis invocation
            with patch(
                "factory.tts.macos_say.MacOSSayProvider._synthesize_to_wav",
                side_effect=AssertionError("重复试听必须命中缓存，不应重新合成"),
            ):
                res2 = client.post("/api/voices/preview-sample", json={"profile": "draft"})
            try:
                self.assertEqual(res2.status_code, 200)
                self.assertIn("audio/wav", res2.headers.get("Content-Type", ""))
                self.assertEqual(res2.headers.get("X-Voice-Sample-Cache"), "HIT")
                self.assertEqual(res2.get_data(), wav_bytes_1)
            finally:
                res2.close()

            # 3. Error case (e.g., pro without API key) -> 400 JSON & ERROR ops log
            err_res = client.post("/api/voices/preview-sample", json={"profile": "pro", "text": "试听失败测试"})
            self.assertEqual(err_res.status_code, 400)
            self.assertIn("error", err_res.get_json())

            tts_err_logs = client.get("/api/logs?module=tts&level=ERROR").get_json()
            self.assertGreaterEqual(tts_err_logs["total"], 1)
            self.assertIn("音色试听失败", tts_err_logs["items"][0]["message"])

    def test_skill_upload_zip_and_files_project_grouping_and_chat_agent(self):
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_stage(root)
            app = create_app(root_dir=root)
            client = app.test_client()

            # 1. Upload Skill via .zip bundle (nested folder + SKILL.md)
            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    "short-pitch/skill.yaml",
                    "id: short-pitch\nname: 60秒产品快闪\nversion: 1.0.0\ndescription: 适合竖屏短视频\n"
                    "inputs:\n  accepted: [md, pdf]\nconstraints:\n  source_visual: generated_from_templates\n"
                    "  narration: creative_with_evidence\ntools:\n  allow: [ingest_docs, direct_script, render, qa]\n",
                )
                zf.writestr("short-pitch/SKILL.md", "# 60秒产品快闪\n\n- 开场 5 秒抛出痛点\n")
            zip_buf.seek(0)
            up_res = client.post(
                "/api/skills/upload",
                data={"files": (zip_buf, "short-pitch.zip"), "overwrite": "true"},
                content_type="multipart/form-data",
            )
            self.assertEqual(up_res.status_code, 201, up_res.get_data(as_text=True))
            self.assertEqual(up_res.get_json()["id"], "short-pitch")

            # Builtin overwrite via upload must be rejected (400)
            bad_yaml = io.BytesIO(b"id: ppt-lecture\nversion: 9.9.9\ndescription: hack\n")
            deny_res = client.post(
                "/api/skills/upload",
                data={"files": (bad_yaml, "skill.yaml")},
                content_type="multipart/form-data",
            )
            self.assertEqual(deny_res.status_code, 400)

            # Zip-slip traversal must be rejected (400)
            slip_buf = io.BytesIO()
            with zipfile.ZipFile(slip_buf, "w") as zf:
                zf.writestr("../evil.txt", "nope")
                zf.writestr("skill.yaml", "id: evil-skill\nversion: 1.0.0\ndescription: bad\n")
            slip_buf.seek(0)
            slip_res = client.post(
                "/api/skills/upload",
                data={"files": (slip_buf, "slip.zip")},
                content_type="multipart/form-data",
            )
            self.assertEqual(slip_res.status_code, 400)

            # 2. Associate uploaded custom Skill explicitly with a project
            p_res = client.post(
                "/api/projects",
                json={"slug": "pitch-demo", "project_type": "markdown", "skill_id": "short-pitch"},
            )
            self.assertEqual(p_res.status_code, 201)
            self.assertEqual(p_res.get_json()["skill_id"], "short-pitch")
            self.assertEqual(p_res.get_json()["skill_mode"], "manual")

            # 3. Conversational Video Director Agent: Stage A (AI Plan Analysis) -> Stage B (Confirm & Build Script) -> Polish -> Build
            s_res = client.post("/api/chat/sessions", json={})
            self.assertEqual(s_res.status_code, 201)
            sid = s_res.get_json()["id"]

            fake_plan_json = json.dumps(
                {
                    "project_slug": "rag-intro-60s",
                    "title": "60秒看懂 RAG 检索增强生成",
                    "audience": "业务与产品同学",
                    "estimated_seconds": 60,
                    "aspect_ratio": "16:9",
                    "theme": "tech-dark",
                    "style": "lecture",
                    "tts_profile": "draft",
                    "skill_id": "knowledge-explainer",
                    "notes_policy": "preserve_notes",
                    "analysis": "围绕减少大模型幻觉痛点，采用封面-核心概念-三步链路-总结的紧凑四段式节奏。",
                    "storyboard_plan": [
                        {"scene_no": 1, "template": "hero", "title": "什么是 RAG？", "visual_plan": "封面钩子", "narration_focus": "提出大模型幻觉问题", "est_seconds": 12},
                        {"scene_no": 2, "template": "bullets", "title": "核心价值", "visual_plan": "3张要点卡片", "narration_focus": "讲清外挂知识库优势", "est_seconds": 24},
                    ],
                    "suggestions": ["可确认后直接生成分镜"],
                },
                ensure_ascii=False,
            )
            fake_polish_json = json.dumps(
                {
                    "scenes": [
                        {"id": "s01", "beats": [{"id": "b01", "lines": ["润色后的自然口语开场白！"]}]},
                    ]
                },
                ensure_ascii=False,
            )

            md_bytes = io.BytesIO("# 什么是 RAG\n\n## 核心价值\n- 检索外部知识库减少幻觉。\n".encode("utf-8"))
            with patch("factory.web.agent.detect_polish_backend", return_value={"backend": "openai_compat", "model": "mock"}), \
                 patch("factory.web.agent._call_llm_text", return_value=fake_plan_json):
                turn1 = client.post(
                    f"/api/chat/sessions/{sid}/messages",
                    data={
                        "message": "帮我把这份文档做成 1 分钟知识科普视频，用草稿语音",
                        "skill_id": "auto",
                        "files": (md_bytes, "rag-intro.md"),
                    },
                    content_type="multipart/form-data",
                )
            self.assertEqual(turn1.status_code, 200, turn1.get_data(as_text=True))
            t1_data = turn1.get_json()
            # Stage A must produce a real AI plan_proposal card BEFORE creating the project!
            self.assertEqual(t1_data["session"]["project_slug"], "")
            plan_cards = [c for c in t1_data["assistant_message"]["cards"] if c["type"] == "plan_proposal"]
            self.assertEqual(len(plan_cards), 1)
            self.assertTrue(plan_cards[0]["plan"]["used_llm"])
            self.assertEqual(plan_cards[0]["plan"]["project_slug"], "rag-intro-60s")
            self.assertEqual(t1_data["session"]["skill_id"], "knowledge-explainer")

            # Stage B: Confirm plan -> materializes clean slug & calls AI Director with exact signature (fallback rule draft tested offline)
            with patch("factory.web.agent.detect_polish_backend", return_value={"backend": "none"}):
                turn_confirm = client.post(
                    f"/api/chat/sessions/{sid}/messages",
                    json={"message": "确认方案，生成完整分镜脚本"},
                )
            self.assertEqual(turn_confirm.status_code, 200, turn_confirm.get_data(as_text=True))
            tc_data = turn_confirm.get_json()
            created_slug = tc_data["session"]["project_slug"]
            self.assertEqual(created_slug, "rag-intro-60s")
            self.assertTrue(any(c["type"] == "script_summary" for c in tc_data["assistant_message"]["cards"]))

            # Verify polish_script & polish_scene work cleanly via chat (regression for polish_script signature bug!)
            sc_before = client.get(f"/api/projects/{created_slug}").get_json()["script"]
            full_polish_payload = json.dumps(
                {
                    "scenes": [
                        {
                            "id": s["id"],
                            "beats": [{"id": b["id"], "lines": [f"润色口语：{b['lines'][0]['text']}"]} for b in s["beats"]],
                        }
                        for s in sc_before["scenes"]
                    ]
                },
                ensure_ascii=False,
            )
            with patch("factory.ai_polish._call_llm_text", return_value=full_polish_payload):
                turn_polish = client.post(
                    f"/api/chat/sessions/{sid}/messages",
                    json={"message": "帮我把全片讲稿润色得更自然口语化"},
                )
            self.assertEqual(turn_polish.status_code, 200)
            self.assertIn("完成全片", turn_polish.get_json()["assistant_message"]["content"])
            sc_polished = client.get(f"/api/projects/{created_slug}").get_json()["script"]
            self.assertTrue(sc_polished["scenes"][0]["beats"][0]["lines"][0]["text"].startswith("润色口语："))

            with patch("factory.ai_polish._call_llm_text", return_value=fake_polish_json):
                turn_polish_one = client.post(
                    f"/api/chat/sessions/{sid}/messages",
                    json={"message": "帮我把第 1 页讲稿润色一下"},
                )
            self.assertEqual(turn_polish_one.status_code, 200)
            self.assertIn("第 **1** 页", turn_polish_one.get_json()["assistant_message"]["content"])

            # Multi-turn natural-language config update (aspect ratio -> 9:16, skill -> short-pitch)
            turn2 = client.post(
                f"/api/chat/sessions/{sid}/messages",
                json={"message": "帮我换成竖屏 9:16，并切换 Skill 为 short-pitch"},
            )
            self.assertEqual(turn2.status_code, 200)
            proj_after = client.get(f"/api/projects/{created_slug}").get_json()
            self.assertEqual(proj_after["script"]["meta"]["aspect_ratio"], "9:16")
            self.assertEqual(proj_after["skill_id"], "short-pitch")

            # 4. Task Queue project-grouped API & drill-down ops_logs
            # Trigger a real fast draft build via chat!
            turn3 = client.post(
                f"/api/chat/sessions/{sid}/messages",
                json={"message": "开始录制视频，用草稿语音"},
            )
            self.assertEqual(turn3.status_code, 200)
            live_cards = [c for c in turn3.get_json()["assistant_message"]["cards"] if c["type"] == "task_live"]
            self.assertEqual(len(live_cards), 1)
            task_id = live_cards[0]["task_id"]

            # Wait for fast draft build to finish
            for _ in range(240):
                t_info = client.get(f"/api/tasks/{task_id}").get_json()
                if t_info["status"] in ("succeeded", "failed", "cancelled"):
                    break
                time.sleep(0.25)
            self.assertEqual(t_info["status"], "succeeded", t_info)
            self.assertIn("ops_logs", t_info)

            grouped = client.get(f"/api/tasks?q={created_slug}&kind=video_build").get_json()
            self.assertEqual(len(grouped["groups"]), 1)
            self.assertEqual(grouped["groups"][0]["slug"], created_slug)
            self.assertEqual(grouped["groups"][0]["skill_id"], "short-pitch")
            self.assertEqual(grouped["groups"][0]["counts"]["succeeded"], 1)


if __name__ == "__main__":
    unittest.main()
