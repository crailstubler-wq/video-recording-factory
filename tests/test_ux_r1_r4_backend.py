import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.project_manifest import load_project_manifest, record_narration_lock, refresh_project_manifest
from factory.schema import VideoScript, load_script, save_script
from factory.web.jobs import BuildJobManager
from factory.web.server import create_app


def _write_sample_script(pdir: Path, *, text: str = "欢迎来到测试课程。", theme: str = "tech-dark", aspect: str = "16:9") -> VideoScript:
    script = VideoScript.model_validate(
        {
            "meta": {
                "title": "R1-R4 后端测试",
                "theme": theme,
                "aspect_ratio": aspect,
                "tts": {"profile": "draft", "speed": 1.0},
            },
            "scenes": [
                {
                    "id": "s01",
                    "template": "hero",
                    "title": "开场",
                    "beats": [{"id": "b01", "lines": [{"text": text}]}],
                }
            ],
        }
    )
    save_script(script, pdir / "script.yaml")
    return script


class TestUXR1R4Backend(unittest.TestCase):
    def test_build_auto_confirm_and_tamper_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            started = threading.Event()

            def dummy_runner(job, project_dir, config, tts_profile, aspect, skip_clean, emit):
                started.set()
                job.outputs = {"burned_mp4": f"output/{project_dir.name}.mp4"}
                emit(4, "完成", "ok")

            mgr = BuildJobManager(runner=dummy_runner, root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            pdir = root / "projects" / "preflight-ep"
            (pdir / "inputs").mkdir(parents=True)
            deck = pdir / "inputs" / "deck.pptx"
            deck.write_bytes(b"orig-deck")
            _write_sample_script(pdir)
            refresh_project_manifest(pdir, project_type="ppt", skill_id="ppt-lecture")

            # Default auto_confirm=False MUST still block with 409
            r_def = client.post("/api/projects/preflight-ep/build", json={})
            self.assertEqual(r_def.status_code, 409)

            # Tamper locked source -> auto_confirm=True MUST STILL block with 409!
            deck.write_bytes(b"tampered-deck")
            detail_bad = client.get("/api/projects/preflight-ep").get_json()
            self.assertTrue(detail_bad["preflight"]["ready_for_cards"])
            self.assertFalse(detail_bad["preflight"]["ready_for_video"])
            self.assertTrue(detail_bad["preflight"]["blockers"])

            r_tamper = client.post("/api/projects/preflight-ep/build", json={"auto_confirm": True})
            self.assertEqual(r_tamper.status_code, 409)
            self.assertIn("指纹", r_tamper.get_json()["error"])

            # Restore deck -> preflight green and auto_confirm=True confirms & launches (202)
            deck.write_bytes(b"orig-deck")
            detail_ok = client.get("/api/projects/preflight-ep").get_json()
            self.assertTrue(detail_ok["preflight"]["ready_for_video"])
            self.assertEqual(detail_ok["preflight"]["blockers"], [])

            r_go = client.post("/api/projects/preflight-ep/build", json={"auto_confirm": True})
            self.assertEqual(r_go.status_code, 202, r_go.get_json())
            self.assertTrue(started.wait(timeout=2))
            for _ in range(50):
                if mgr.active_job() is None:
                    break
                time.sleep(0.02)

    def test_launch_config_syncs_script_meta_and_preserves_narration_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            pdir = root / "projects" / "ssot-ep"
            pdir.mkdir(parents=True)
            script = _write_sample_script(pdir, text="逐字锁定的原版讲稿。")
            record_narration_lock(pdir, script, reason="highlight_only")
            orig_lock = load_project_manifest(pdir)["narration_lock"]
            self.assertTrue(orig_lock["active"])

            res = client.put(
                "/api/projects/ssot-ep/launch-config",
                json={
                    "theme": "editorial-paper",
                    "aspect_ratio": "9:16",
                    "bgm": "warm-piano",
                    "bgm_volume": 0.18,
                    "sfx": True,
                    "target_duration_sec": 45,
                    "transition": "push",
                    "skill_id": "editorial-science",
                },
            )
            self.assertEqual(res.status_code, 200, res.get_json())
            reloaded = load_script(pdir / "script.yaml")
            self.assertEqual(reloaded.meta.theme, "editorial-paper")
            self.assertEqual(reloaded.meta.aspect_ratio, "9:16")
            self.assertEqual(reloaded.meta.bgm, "warm-piano")
            self.assertAlmostEqual(reloaded.meta.bgm_volume, 0.18, places=3)
            self.assertTrue(reloaded.meta.sfx)
            self.assertEqual(reloaded.meta.target_duration_sec, 45)
            self.assertEqual(reloaded.meta.transition, "push")
            self.assertEqual(res.get_json()["skill_id"], "editorial-science")

            # narration_lock MUST remain active and unchanged!
            after_lock = load_project_manifest(pdir)["narration_lock"]
            self.assertIsNotNone(after_lock)
            self.assertTrue(after_lock["active"])
            self.assertEqual(after_lock["locked_at"], orig_lock["locked_at"])

    def test_auto_slug_generation_and_uniqueness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            r1 = client.post(
                "/api/projects",
                json={"project_type": "markdown", "title": "大模型幻觉科普"},
            )
            self.assertEqual(r1.status_code, 201, r1.get_json())
            slug1 = r1.get_json()["slug"]
            self.assertTrue(slug1)

            # Second identical title with blank slug must auto-suffix cleanly
            r2 = client.post(
                "/api/projects",
                json={"project_type": "markdown", "title": "大模型幻觉科普"},
            )
            self.assertEqual(r2.status_code, 201, r2.get_json())
            slug2 = r2.get_json()["slug"]
            self.assertNotEqual(slug1, slug2)
            self.assertTrue(slug2.startswith(slug1))

            # Fully blank payload still succeeds with timestamp slug
            r3 = client.post("/api/projects", json={"project_type": "document"})
            self.assertEqual(r3.status_code, 201, r3.get_json())
            self.assertTrue(r3.get_json()["slug"].startswith("video-"))

    def test_express_run_full_rule_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner_calls = []

            def dummy_runner(job, project_dir, config, tts_profile, aspect, skip_clean, emit):
                runner_calls.append({"slug": project_dir.name, "skip_clean": skip_clean})
                job.outputs = {"burned_mp4": f"output/{project_dir.name}.mp4"}
                emit(4, "已完成", "done", progress_pct=100)

            mgr = BuildJobManager(runner=dummy_runner, root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            create_res = client.post(
                "/api/projects",
                json={
                    "slug": "exp-demo",
                    "project_type": "markdown",
                    "launch_config": {
                        "theme": "editorial-paper",
                        "aspect_ratio": "9:16",
                        "production_tier": "preview",
                        "bgm": "warm-piano",
                        "sfx": True,
                        "target_duration_sec": 45,
                    },
                },
            )
            self.assertEqual(create_res.status_code, 201)

            r_exp = client.post(
                "/api/projects/exp-demo/express-run",
                json={
                    "mode": "rule",
                    "filename": "note.md",
                    "markdown_content": "# 为什么会胡说\n\n- 因为它按概率续写下一个词。\n- 缺少外部事实验证。",
                },
            )
            self.assertEqual(r_exp.status_code, 202, r_exp.get_json())
            task_id = r_exp.get_json()["id"]

            final = None
            for _ in range(150):
                cur = client.get(f"/api/tasks/{task_id}").get_json()
                if cur["status"] in ("succeeded", "failed", "cancelled"):
                    final = cur
                    break
                time.sleep(0.02)

            self.assertIsNotNone(final)
            self.assertEqual(final["status"], "succeeded", final)
            self.assertEqual(final["progress_pct"], 100)
            self.assertEqual(len(runner_calls), 1)
            self.assertTrue(runner_calls[0]["skip_clean"])  # preview tier defaulted skip_clean=True

            sc = load_script(root / "projects" / "exp-demo" / "script.yaml")
            self.assertEqual(sc.meta.theme, "editorial-paper")
            self.assertEqual(sc.meta.aspect_ratio, "9:16")
            self.assertEqual(sc.meta.bgm, "warm-piano")
            self.assertTrue(sc.meta.sfx)
            self.assertEqual(sc.meta.target_duration_sec, 45)

    def test_dashboard_active_error_logs_count_excludes_deleted_projects(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = BuildJobManager(root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            # Write historical errors belonging to deleted/nonexistent projects
            logger = mgr.get_logger()
            logger.log("ERROR", "render", "old project crashed", project="deleted-ep-1")
            logger.log("ERROR", "tts", "another old failure", project="deleted-ep-2")

            dash_empty = client.get("/api/dashboard").get_json()
            self.assertEqual(dash_empty["kpis"]["total_projects"], 0)
            self.assertEqual(dash_empty["kpis"]["error_logs_count"], 2)  # backward compat preserved
            self.assertEqual(dash_empty["kpis"]["active_error_logs_count"], 0)

            # Add one live project with one error log
            client.post("/api/projects", json={"slug": "live-ep", "project_type": "markdown"})
            logger.log("ERROR", "ai", "live error", project="live-ep")

            dash_live = client.get("/api/dashboard").get_json()
            self.assertEqual(dash_live["kpis"]["error_logs_count"], 3)
            self.assertEqual(dash_live["kpis"]["active_error_logs_count"], 1)


if __name__ == "__main__":
    unittest.main()
