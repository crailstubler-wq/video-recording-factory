import json
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from factory.config import FactoryConfig
from factory.ops_log import OpsLogger
from factory.schema import VideoScript, save_script
from factory.stage_gate import compute_stage_state, confirm_stage, reset_downstream
from factory.task_store import RESTART_INTERRUPTED_ERROR, TaskStore
from factory.web.jobs import BuildCancelledError, BuildJobManager, _default_build_runner


def _write_sample_script(
    project_dir: Path,
    *,
    line_text: str = "欢迎来到课程。",
    tts_profile: str = "draft",
    tts_voice: str = "",
    tts_speed: float = 1.0,
) -> None:
    script = VideoScript.model_validate(
        {
            "meta": {
                "title": "测试课程",
                "tts": {
                    "profile": tts_profile,
                    "voice": tts_voice,
                    "speed": tts_speed,
                },
            },
            "scenes": [
                {
                    "id": "s01",
                    "template": "hero",
                    "title": "开场",
                    "beats": [{"id": "b01", "lines": [{"text": line_text}]}],
                }
            ],
        }
    )
    save_script(script, project_dir / "script.yaml")


class TestOpsLogger(unittest.TestCase):
    def test_log_redaction_query_get_entry_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logger = OpsLogger(root)

            e1 = logger.log(
                "INFO",
                "tts",
                "调用 TTS 接口 Authorization: Bearer top-secret-bearer-999",
                project="proj-a",
                job_id="job-1",
                duration_ms=120,
                detail={
                    "api_key": "sk-live-secret-111",
                    "nested": {
                        "access_token": "tok-222",
                        "client_secret": "sec-333",
                        "headers": {"Authorization": "Bearer hdr-444", "Content-Type": "application/json"},
                    },
                    "items": [{"token_id": "tok-555", "ok": True}],
                },
            )
            e2 = logger.log("WARN", "ai", "润色返回重试", project="proj-a", job_id="job-2", detail={"retry": 1})
            e3 = logger.log("ERROR", "render", "Chromium 渲染超时", project="proj-b", job_id="job-3", duration_ms=5200)

            today_file = root / "work_logs" / f"factory-{date.today().strftime('%Y-%m-%d')}.jsonl"
            self.assertTrue(today_file.is_file())
            raw_text = today_file.read_text(encoding="utf-8")
            for secret in ("top-secret-bearer-999", "sk-live-secret-111", "tok-222", "sec-333", "hdr-444", "tok-555"):
                self.assertNotIn(secret, raw_text)

            # Query returns newest first with accurate stats
            res = logger.query()
            self.assertEqual(res["total"], 3)
            self.assertEqual(res["stats"], {"INFO": 1, "WARN": 1, "ERROR": 1})
            self.assertEqual([item["id"] for item in res["items"]], [e3["id"], e2["id"], e1["id"]])

            # Combined filters & search
            filtered = logger.query(project="proj-a", module="ai", q="重试")
            self.assertEqual(filtered["total"], 1)
            self.assertEqual(filtered["items"][0]["id"], e2["id"])
            self.assertEqual(filtered["stats"], {"INFO": 0, "WARN": 1, "ERROR": 0})

            # Pagination
            page = logger.query(limit=1, offset=1)
            self.assertEqual(page["total"], 3)
            self.assertEqual(len(page["items"]), 1)
            self.assertEqual(page["items"][0]["id"], e2["id"])

            # get_entry
            fetched = logger.get_entry(e1["id"])
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched["detail"]["api_key"], "***REDACTED***")
            self.assertEqual(fetched["detail"]["nested"]["headers"]["Content-Type"], "application/json")
            self.assertIsNone(logger.get_entry("non-existent-id"))

            # export_bundle returns valid redacted JSON string
            bundle_str = logger.export_bundle(project="proj-a", limit=10)
            bundle = json.loads(bundle_str)
            self.assertEqual(bundle["project"], "proj-a")
            self.assertEqual(bundle["total"], 2)
            self.assertNotIn("sk-live-secret-111", bundle_str)

    def test_7_day_window_and_thread_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logger = OpsLogger(root)
            logs_dir = root / "work_logs"
            logs_dir.mkdir(parents=True, exist_ok=True)

            # Write a 5-day-old file (included) and a 10-day-old file (excluded)
            in_day = date.today() - timedelta(days=5)
            out_day = date.today() - timedelta(days=10)
            (logs_dir / f"factory-{in_day.isoformat()}.jsonl").write_text(
                json.dumps({"id": "in-1", "ts": "2026-01-01T00:00:00Z", "ts_ms": 1, "level": "INFO", "module": "system", "project": "", "job_id": "", "message": "within 7d", "duration_ms": None, "detail": None}) + "\n",
                encoding="utf-8",
            )
            (logs_dir / f"factory-{out_day.isoformat()}.jsonl").write_text(
                json.dumps({"id": "out-1", "ts": "2025-01-01T00:00:00Z", "ts_ms": 0, "level": "ERROR", "module": "system", "project": "", "job_id": "", "message": "older than 7d", "duration_ms": None, "detail": None}) + "\n",
                encoding="utf-8",
            )

            # Concurrent writes from 6 threads
            errors = []

            def worker(idx: int) -> None:
                try:
                    for n in range(15):
                        logger.log("INFO", "render", f"t{idx}-{n}", project="p-mt")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])

            res = logger.query(limit=500)
            ids = {item["id"] for item in res["items"]}
            self.assertIn("in-1", ids)
            self.assertNotIn("out-1", ids)
            self.assertEqual(res["total"], 91)  # 6*15 + 1


class TestTaskStore(unittest.TestCase):
    def test_wal_upsert_list_stats_and_stale_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = TaskStore(root)
            db_path = root / ".factory_state" / "tasks.db"
            self.assertTrue(db_path.is_file())

            # Verify WAL mode is active
            conn = sqlite3.connect(str(db_path))
            try:
                mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")
            finally:
                conn.close()

            t1 = store.upsert(
                {
                    "id": "task-run",
                    "kind": "video_build",
                    "slug": "ep1",
                    "title": "录制 ep1",
                    "status": "running",
                    "progress_pct": 42,
                    "step": 2,
                    "total_steps": 4,
                    "step_label": "渲染切片",
                    "logs": ["[1/4] ok"],
                    "outputs": {},
                }
            )
            t2 = store.upsert(
                {
                    "id": "task-queue",
                    "kind": "ppt_ingest",
                    "slug": "ep1",
                    "title": "导入 PPT",
                    "status": "queued",
                    "progress_pct": 0,
                }
            )
            t3 = store.upsert(
                {
                    "id": "task-ok",
                    "kind": "ai_highlight",
                    "slug": "ep2",
                    "title": "AI 重点标注",
                    "status": "succeeded",
                    "progress_pct": 100,
                    "outputs": {"spotlights": 3},
                    "qa_report": {"passed": True},
                    "finished_at": time.time(),
                }
            )
            self.assertEqual(t1["progress_pct"], 42)
            self.assertEqual(t2["status"], "queued")
            self.assertEqual(t3["qa_report"], {"passed": True})

            self.assertEqual(len(store.list_tasks(slug="ep1")), 2)
            self.assertEqual(len(store.list_tasks(kind="ai_highlight")), 1)
            st = store.stats()
            self.assertEqual(st["total"], 3)
            self.assertEqual(st["running"], 1)
            self.assertEqual(st["queued"], 1)
            self.assertEqual(st["succeeded"], 1)
            self.assertEqual(st["active"], 2)

            # Simulate server restart: instantiating a new TaskStore marks queued/running as failed
            restarted = TaskStore(root)
            rec1 = restarted.get("task-run")
            rec2 = restarted.get("task-queue")
            rec3 = restarted.get("task-ok")
            self.assertEqual(rec1["status"], "failed")
            self.assertEqual(rec1["error"], RESTART_INTERRUPTED_ERROR)
            self.assertIsNotNone(rec1["finished_at"])
            self.assertEqual(rec2["status"], "failed")
            self.assertEqual(rec2["error"], RESTART_INTERRUPTED_ERROR)
            # Succeeded task stays untouched
            self.assertEqual(rec3["status"], "succeeded")
            self.assertEqual(rec3["error"], "")


class TestBuildJobManagerUpgrade(unittest.TestCase):
    def test_submit_task_progress_cancel_store_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "projects" / "demo-task"
            pdir.mkdir(parents=True, exist_ok=True)
            mgr = BuildJobManager(root_dir=root)

            def ai_worker(emit_progress, check_cancel):
                emit_progress(20, "解析大纲", "开始分析第 1 批页面", step=1)
                check_cancel()
                emit_progress(75, "生成重点框", "已定位 5 个焦点元素", step=2)
                return {"spotlights_added": 5}

            snap = mgr.submit_task(
                "ai_highlight",
                "demo-task",
                "AI 重点标注 · demo-task",
                ai_worker,
                project_dir=pdir,
                total_steps=2,
            )
            job_id = snap["id"]
            for _ in range(50):
                cur = mgr.get_job(job_id)
                if cur["status"] in ("succeeded", "failed", "cancelled"):
                    break
                time.sleep(0.02)

            final = mgr.get_job(job_id)
            self.assertEqual(final["status"], "succeeded")
            self.assertEqual(final["progress_pct"], 100)
            self.assertEqual(final["outputs"], {"spotlights_added": 5})

            # Persisted in TaskStore & OpsLogger
            tasks = mgr.list_tasks(slug="demo-task", kind="ai_highlight")
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["id"], job_id)
            self.assertEqual(mgr.task_stats()["succeeded"], 1)

            log_res = mgr.get_logger().query(project="demo-task", job_id=job_id)
            self.assertGreaterEqual(log_res["total"], 3)
            self.assertTrue(all(item["module"] == "ai" for item in log_res["items"]))

            # Test cancellation of a generic background task
            started = threading.Event()
            release = threading.Event()

            def cancellable_worker(emit_progress, check_cancel):
                emit_progress(10, "导入中", "正在转换幻灯片")
                started.set()
                release.wait(timeout=3)
                check_cancel()
                return {}

            c_snap = mgr.submit_task("ppt_ingest", "demo-task", "PPT 导入", cancellable_worker, project_dir=pdir)
            self.assertTrue(started.wait(timeout=2))
            self.assertTrue(mgr.is_slug_active("demo-task"))
            mgr.cancel(c_snap["id"])
            release.set()
            for _ in range(50):
                cur = mgr.get_job(c_snap["id"])
                if cur["status"] in ("succeeded", "failed", "cancelled"):
                    break
                time.sleep(0.02)
            self.assertEqual(mgr.get_job(c_snap["id"])["status"], "cancelled")
            self.assertFalse(mgr.is_slug_active("demo-task"))

    def test_default_build_runner_progress_milestones_and_lazy_init(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            pdir = root / "projects" / "prog-demo"
            pdir.mkdir(parents=True, exist_ok=True)
            _write_sample_script(pdir)
            cfg = FactoryConfig.from_root(root)

            # Instantiate WITHOUT root_dir to verify lazy initialization compatibility
            mgr = BuildJobManager()
            recorded_pcts = []
            orig_run_job = mgr._run_job

            fake_tts = MagicMock()
            fake_tts.voice = MagicMock(profile="draft", provider="macos_say", voice="Tingting")
            fake_manifest = MagicMock(width=1920, height=1080, fps=30, total_duration_ms=4000)

            def fake_render_all_scenes(**kwargs):
                on_prog = kwargs["on_progress"]
                on_prog(1, 1, "切片 1/1 完成")
                return {"burned": [pdir / "slice1.mp4"], "clean": []}

            out_mp4 = pdir / "output" / "prog-demo.mp4"
            out_mp4.parent.mkdir(parents=True, exist_ok=True)
            out_mp4.write_bytes(b"fake-mp4")

            with patch("factory.tts.create_tts_provider", return_value=fake_tts), \
                 patch("factory.timeline.build_timeline_and_srt", return_value=(fake_manifest, pdir / "output" / "prog-demo.srt")), \
                 patch("factory.renderer.render_all_scenes", side_effect=fake_render_all_scenes), \
                 patch("factory.assembler.assemble_final_videos", return_value={"burned_mp4": out_mp4}), \
                 patch("factory.qa.run_qa_checks", return_value={"passed": True, "checks": {}}):
                snap = mgr.submit(slug="prog-demo", project_dir=pdir, config=cfg, skip_clean=True)
                job_id = snap["id"]
                events = list(mgr.iter_events(job_id))
                for ev in events:
                    if ev.startswith("data: "):
                        payload = json.loads(ev[len("data: "):])
                        recorded_pcts.append(payload["progress_pct"])

            final = mgr.get_job(job_id)
            self.assertEqual(final["status"], "succeeded")
            self.assertEqual(final["progress_pct"], 100)
            self.assertTrue(any("渲染完成（共 1 个切片" in log for log in final["logs"]), final["logs"])
            self.assertEqual(recorded_pcts[-1], 100)
            # Verify monotonic non-decreasing progress
            self.assertEqual(recorded_pcts, sorted(recorded_pcts))
            # Verify load_last_job method compatibility
            loaded = mgr.load_last_job(pdir)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["id"], job_id)
            # Verify SQLite and OpsLogger were lazily initialized in temp root
            self.assertTrue((root / ".factory_state" / "tasks.db").is_file())
            self.assertGreaterEqual(mgr.get_logger().query(job_id=job_id)["total"], 5)
            for _ in range(50):
                if not mgr.is_slug_active("prog-demo"):
                    break
                time.sleep(0.01)


class TestStageGate(unittest.TestCase):
    def test_four_stage_lifecycle_hash_invalidation_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "projects" / "course-01"
            pdir.mkdir(parents=True, exist_ok=True)

            # 1. Empty project: ingest pending, others locked
            st0 = compute_stage_state(pdir)
            self.assertEqual(st0["stage_map"]["ingest"]["status"], "pending")
            self.assertEqual(st0["stage_map"]["script"]["status"], "locked")
            self.assertEqual(st0["stage_map"]["voice"]["status"], "locked")
            self.assertEqual(st0["stage_map"]["build"]["status"], "locked")
            self.assertFalse(st0["can_build"])

            # 2. Create script.yaml: ingest auto-completed, script needs_confirm
            _write_sample_script(pdir, line_text="第一版台词。", tts_profile="draft", tts_speed=1.0)
            st1 = compute_stage_state(pdir)
            self.assertEqual(st1["stage_map"]["ingest"]["status"], "completed")
            self.assertEqual(st1["stage_map"]["script"]["status"], "needs_confirm")
            self.assertEqual(st1["stage_map"]["voice"]["status"], "locked")
            self.assertFalse(st1["can_build"])

            # Cannot confirm voice before script is confirmed
            with self.assertRaises(ValueError):
                confirm_stage(pdir, "voice")

            # 3. Confirm script -> voice unlocks (needs_confirm), build still locked
            st2 = confirm_stage(pdir, "script")
            self.assertEqual(st2["stage_map"]["script"]["status"], "completed")
            self.assertEqual(st2["stage_map"]["voice"]["status"], "needs_confirm")
            self.assertEqual(st2["stage_map"]["build"]["status"], "locked")
            self.assertTrue((pdir / "work" / "stage_state.json").is_file())

            # 4. Confirm voice -> build unlocks!
            st3 = confirm_stage(pdir, "voice")
            self.assertEqual(st3["stage_map"]["voice"]["status"], "completed")
            self.assertEqual(st3["stage_map"]["build"]["status"], "ready")
            self.assertTrue(st3["can_build"])

            # 5. Modify TTS speed/voice -> script stays completed, voice falls back to needs_confirm & locks build!
            _write_sample_script(pdir, line_text="第一版台词。", tts_profile="draft", tts_speed=1.2)
            st4 = compute_stage_state(pdir)
            self.assertEqual(st4["stage_map"]["script"]["status"], "completed")
            self.assertEqual(st4["stage_map"]["voice"]["status"], "needs_confirm")
            self.assertTrue(st4["stage_map"]["voice"]["stale"])
            self.assertEqual(st4["stage_map"]["build"]["status"], "locked")
            self.assertFalse(st4["can_build"])

            # Re-confirm voice -> build unlocks again
            st5 = confirm_stage(pdir, "voice")
            self.assertTrue(st5["can_build"])

            # 6. Edit script line -> script falls back to needs_confirm, locks both voice & build!
            _write_sample_script(pdir, line_text="修改后的第二版台词。", tts_profile="draft", tts_speed=1.2)
            st6 = compute_stage_state(pdir)
            self.assertEqual(st6["stage_map"]["script"]["status"], "needs_confirm")
            self.assertTrue(st6["stage_map"]["script"]["stale"])
            self.assertEqual(st6["stage_map"]["voice"]["status"], "locked")
            self.assertEqual(st6["stage_map"]["build"]["status"], "locked")
            self.assertFalse(st6["can_build"])

            # Re-confirm script -> voice needs re-confirmation because script hash changed
            st7 = confirm_stage(pdir, "script")
            self.assertEqual(st7["stage_map"]["script"]["status"], "completed")
            self.assertEqual(st7["stage_map"]["voice"]["status"], "needs_confirm")
            self.assertFalse(st7["can_build"])

            # Confirm voice & then reset_downstream from script
            confirm_stage(pdir, "voice")
            st8 = reset_downstream(pdir, "script")
            self.assertEqual(st8["stage_map"]["ingest"]["status"], "completed")
            self.assertEqual(st8["stage_map"]["script"]["status"], "needs_confirm")
            self.assertEqual(st8["stage_map"]["voice"]["status"], "locked")
            self.assertEqual(st8["stage_map"]["build"]["status"], "locked")

    def test_legacy_project_with_passed_mp4_is_auto_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "projects" / "legacy-ep"
            pdir.mkdir(parents=True, exist_ok=True)
            _write_sample_script(pdir)
            out_dir = pdir / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "legacy-ep.mp4").write_bytes(b"mp4-content")
            (out_dir / "qa_report.json").write_text(json.dumps({"passed": True}), encoding="utf-8")

            # No stage_state.json exists: all 4 stages automatically completed & build unlocked
            st = compute_stage_state(pdir)
            self.assertTrue(st["legacy_completed"])
            self.assertTrue(st["all_completed"])
            self.assertTrue(st["can_build"])
            for sid in ("ingest", "script", "voice", "build"):
                self.assertEqual(st["stage_map"][sid]["status"], "completed")
                self.assertTrue(st["stage_map"][sid]["unlocked"])


if __name__ == "__main__":
    unittest.main()
