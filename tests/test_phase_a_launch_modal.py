import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from factory.schema import VideoScript, load_script, save_script
from factory.stage_gate import confirm_stage
from factory.web.jobs import BuildJobManager
from factory.web.server import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _link_stage(root: Path) -> None:
    target = root / "stage"
    if not target.exists():
        os.symlink(REPO_ROOT / "stage", target)


class TestPhaseALaunchConfigAndModal(unittest.TestCase):
    def test_launch_config_persistence_preserves_project_meta_and_wires_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _link_stage(root)
            captured = {}

            def spy_runner(job, project_dir, config, tts_profile, aspect, skip_clean, emit):
                captured["skip_clean"] = skip_clean
                emit(4, "完成", "ok")

            mgr = BuildJobManager(runner=spy_runner, root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            # 1. Default create preserves exact project_meta.json format
            r_def = client.post("/api/projects", json={"slug": "meta-exact"})
            self.assertEqual(r_def.status_code, 201)
            meta_file = root / "projects" / "meta-exact" / "work" / "project_meta.json"
            self.assertEqual(
                json.loads(meta_file.read_text(encoding="utf-8")),
                {"project_type": "ppt", "skill_id": "ppt-lecture"},
            )
            self.assertEqual(r_def.get_json()["launch_config"]["theme"], "auto")
            self.assertEqual(r_def.get_json()["launch_config"]["production_tier"], "custom")

            # 2. Create with full launch_config stores work/launch_config.json without polluting project_meta.json
            r_lc = client.post(
                "/api/projects",
                json={
                    "slug": "sip-ep01",
                    "project_type": "markdown",
                    "skill_id": "editorial-science",
                    "launch_config": {
                        "theme": "editorial-paper",
                        "aspect_ratio": "9:16",
                        "target_duration_sec": 45,
                        "production_tier": "preview",
                        "focus_brief": "讲透大模型幻觉底层机制",
                        "bgm": "warm-piano",
                        "bgm_volume": 0.16,
                        "sfx": True,
                    },
                },
            )
            self.assertEqual(r_lc.status_code, 201, r_lc.get_json())
            lc_meta = json.loads((root / "projects" / "sip-ep01" / "work" / "project_meta.json").read_text(encoding="utf-8"))
            self.assertEqual(set(lc_meta.keys()), {"project_type", "skill_id", "skill_mode"})
            self.assertTrue((root / "projects" / "sip-ep01" / "work" / "launch_config.json").is_file())
            detail = client.get("/api/projects/sip-ep01").get_json()
            self.assertEqual(detail["launch_config"]["theme"], "editorial-paper")
            self.assertEqual(detail["launch_config"]["aspect_ratio"], "9:16")
            self.assertEqual(detail["launch_config"]["target_duration_sec"], 45)
            self.assertEqual(detail["launch_config"]["production_tier"], "preview")
            self.assertEqual(detail["launch_config"]["bgm"], "warm-piano")
            self.assertTrue(detail["launch_config"]["sfx"])

            # 3. generate-draft honors launch_config defaults
            client.post(
                "/api/projects/sip-ep01/save-markdown",
                json={"filename": "article.md", "content": "# 为什么会胡说\n\n- 因为模型按概率续写。"},
            )
            r_draft = client.post("/api/projects/sip-ep01/generate-draft", json={})
            self.assertEqual(r_draft.status_code, 200, r_draft.get_json())
            sc = load_script(root / "projects" / "sip-ep01" / "script.yaml")
            self.assertEqual(sc.meta.aspect_ratio, "9:16")
            self.assertEqual(sc.meta.theme, "editorial-paper")
            self.assertEqual(sc.meta.bgm, "warm-piano")
            self.assertAlmostEqual(sc.meta.bgm_volume, 0.16, places=3)
            self.assertTrue(sc.meta.sfx)
            self.assertEqual(sc.meta.target_duration_sec, 45)

            # 4. POST /build defaults skip_clean=True when production_tier == "preview"
            pdir = root / "projects" / "sip-ep01"
            confirm_stage(pdir, "script")
            confirm_stage(pdir, "voice")
            r_build = client.post("/api/projects/sip-ep01/build", json={})
            self.assertEqual(r_build.status_code, 202, r_build.get_json())
            import time

            for _ in range(100):
                if mgr.active_job() is None:
                    break
                time.sleep(0.02)
            self.assertTrue(captured.get("skip_clean"))

            # 5. PUT /launch-config updates existing project presets
            r_upd = client.put(
                "/api/projects/sip-ep01/launch-config",
                json={"theme": "blueprint-tech", "production_tier": "express", "bgm": "tech-pulse"},
            )
            self.assertEqual(r_upd.status_code, 200)
            self.assertEqual(r_upd.get_json()["launch_config"]["theme"], "blueprint-tech")
            self.assertEqual(r_upd.get_json()["launch_config"]["bgm"], "tech-pulse")

    def test_chrome_sip_launch_modal_live_summary_and_screenshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _link_stage(root)
            app = create_app(root_dir=root)
            server = make_server("127.0.0.1", 0, app, threaded=True)
            port = server.server_port
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()

            try:
                base_url = f"http://127.0.0.1:{port}"
                launch_opts = {"headless": True}
                if CHROME.exists():
                    launch_opts["executable_path"] = str(CHROME)

                with sync_playwright() as p:
                    browser = p.chromium.launch(**launch_opts)
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    errors = []
                    page.on("pageerror", lambda err: errors.append(str(err)))
                    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

                    page.goto(base_url, wait_until="networkidle")
                    page.click("#btn-open-new-project")
                    page.wait_for_selector("#new-project-dialog[open]")

                    page.click("#new-project-type-cards [data-launch-mode='article']")
                    page.fill("#new-project-slug", "llm-hallucination-ep01")
                    page.click("#launch-theme-grid [data-launch-theme='editorial-paper']")
                    page.click("#launch-aspect-pills [data-launch-aspect='9:16']")
                    page.click("#launch-duration-pills [data-launch-duration='45']")
                    page.click("#launch-tier-pills [data-launch-tier='express']")

                    summary = page.locator("#launch-summary-line").inner_text().strip()
                    self.assertEqual(summary, "9:16 · 45s 精讲 · 暖纸杂志 · 精品快制")
                    self.assertIn("暖米纸纹理", page.locator("#launch-theme-desc").inner_text())

                    # Capture crisp full-window PNG screenshot of the open Sip-inspired launchpad modal
                    shot_path = (
                        Path(os.environ["LAUNCH_MODAL_SCREENSHOT"])
                        if os.environ.get("LAUNCH_MODAL_SCREENSHOT")
                        else (root / "artifacts" / "launch_modal_sip.png")
                    )
                    shot_path.parent.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(shot_path), full_page=False)

                    # Verify modal submits and persists launch_config end-to-end
                    page.click("#btn-submit-new-project")
                    page.wait_for_selector("#project-workspace-view:not([hidden])")
                    # Step 1 must NOT show duplicate visual style pickers
                    self.assertEqual(page.locator("#ctrl-md-theme").count(), 0)
                    self.assertEqual(page.locator("#ctrl-draft-theme").count(), 0)
                    self.assertIn("暖纸杂志", page.locator("#ingest-preset-summary").inner_text().strip())
                    self.assertEqual(errors, [])

                    browser.close()

                saved_lc = json.loads(
                    (root / "projects" / "llm-hallucination-ep01" / "work" / "launch_config.json").read_text(
                        encoding="utf-8"
                    )
                )
                self.assertEqual(saved_lc["theme"], "editorial-paper")
                self.assertEqual(saved_lc["aspect_ratio"], "9:16")
                self.assertEqual(saved_lc["target_duration_sec"], 45)
                self.assertEqual(saved_lc["production_tier"], "express")
            finally:
                server.shutdown()
                srv_thread.join(timeout=5)

    def test_deleted_projects_hidden_and_purged_from_task_queue(self):
        import time
        from factory.task_store import TaskStore

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            # Create two live projects
            self.assertEqual(client.post("/api/projects", json={"slug": "alive-proj"}).status_code, 201)
            self.assertEqual(client.post("/api/projects", json={"slug": "to-delete-proj"}).status_code, 201)

            store = TaskStore(root)
            now = time.time()
            for tid, slug in [
                ("t-alive", "alive-proj"),
                ("t-del", "to-delete-proj"),
                ("t-orphan", "already-deleted-legacy-proj"),
            ]:
                store.upsert(
                    {
                        "id": tid,
                        "kind": "video_build",
                        "slug": slug,
                        "title": f"任务 {slug}",
                        "status": "succeeded",
                        "progress_pct": 100,
                        "logs": ["ok"],
                        "created_at": now,
                        "updated_at": now,
                        "finished_at": now,
                    }
                )

            # Orphaned already-deleted project must NOT appear in /api/tasks, /api/dashboard, or /api/status
            t1 = client.get("/api/tasks").get_json()
            self.assertEqual([g["slug"] for g in t1["groups"]], ["alive-proj", "to-delete-proj"])
            self.assertEqual(t1["stats"]["total"], 2)
            dash1 = client.get("/api/dashboard").get_json()
            self.assertEqual({t["slug"] for t in dash1["recent_tasks"]}, {"alive-proj", "to-delete-proj"})
            self.assertEqual(dash1["task_stats"]["total"], 2)

            # Deleting to-delete-proj purges its tasks from tasks.db and removes it from Task Queue
            self.assertEqual(client.delete("/api/projects/to-delete-proj").status_code, 200)
            t2 = client.get("/api/tasks").get_json()
            self.assertEqual([g["slug"] for g in t2["groups"]], ["alive-proj"])
            self.assertEqual(t2["stats"]["total"], 1)
            self.assertIsNone(store.get("t-del"))

            # Orphan still accessible only if explicitly requested via include_deleted=1
            t_all = client.get("/api/tasks?include_deleted=1").get_json()
            self.assertIn("already-deleted-legacy-proj", [g["slug"] for g in t_all["groups"]])


if __name__ == "__main__":
    unittest.main()
