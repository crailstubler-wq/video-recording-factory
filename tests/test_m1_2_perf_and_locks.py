import json
import sqlite3
import statistics
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.project_manifest import (
    load_project_manifest,
    record_narration_lock,
    refresh_project_manifest,
    verify_manifest_integrity,
)
from factory.schema import VideoScript, load_script, save_script
from factory.task_store import TaskStore
from factory.web.jobs import BuildJobManager
from factory.web.server import create_app


def _write_script(
    pdir: Path,
    *,
    title: str = "演示课程",
    num_scenes: int = 1,
    text: str = "欢迎来到课程。",
    tts_text: str = "",
    speed: float = 1.0,
    voice: str = "",
    provider: str = "",
    theme: str = "tech-dark",
    aspect_ratio: str = "16:9",
    transition: str = "fade",
    spotlight=None,
) -> VideoScript:
    scenes = []
    for i in range(1, num_scenes + 1):
        beat = {"id": "b01", "lines": [{"text": text if i == 1 else f"第 {i} 幕讲解。", "tts_text": tts_text if i == 1 else ""}]}
        if i == 1 and spotlight is not None:
            beat["spotlight"] = spotlight
        scenes.append(
            {
                "id": f"s{i:02d}",
                "template": "hero" if i == 1 else "bullets",
                "title": f"分镜 {i}",
                "transition": transition,
                "beats": [beat],
            }
        )
    script = VideoScript.model_validate(
        {
            "meta": {
                "title": title,
                "theme": theme,
                "aspect_ratio": aspect_ratio,
                "tts": {
                    "profile": "draft",
                    "provider": provider,
                    "voice": voice,
                    "speed": speed,
                },
            },
            "scenes": scenes,
        }
    )
    save_script(script, pdir / "script.yaml")
    return script


def _parse_sse_events(raw_text: str) -> list[dict]:
    events = []
    for block in raw_text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        ev_id = None
        data_lines = []
        for line in block.splitlines():
            if line.startswith("id: "):
                ev_id = line[4:].strip()
            elif line.startswith("data: "):
                data_lines.append(line[6:])
        if data_lines:
            events.append({"id": ev_id, "data": json.loads("\n".join(data_lines))})
    return events


class TestM11ServerSideLocks(unittest.TestCase):
    def test_manifest_get_is_readonly_and_rebaseline_updates_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            # Legacy project without manifest: GET must NOT create work/project_manifest.json
            legacy_dir = root / "projects" / "legacy-no-mf"
            (legacy_dir / "inputs").mkdir(parents=True, exist_ok=True)
            (legacy_dir / "inputs" / "notes.md").write_text("# 笔记\n内容", encoding="utf-8")
            leg_res = client.get("/api/projects/legacy-no-mf/manifest")
            self.assertEqual(leg_res.status_code, 200)
            leg_json = leg_res.get_json()
            self.assertFalse(leg_json["persisted"])
            self.assertTrue(leg_json["source_status"]["legacy_no_manifest"])
            self.assertEqual(leg_json["source_status"]["new_unbaselined_count"], 1)
            self.assertFalse((legacy_dir / "work" / "project_manifest.json").exists())

            # Project with locked PPTX source
            pdir = root / "projects" / "lock-mf"
            (pdir / "inputs").mkdir(parents=True, exist_ok=True)
            src_file = pdir / "inputs" / "deck.pptx"
            src_file.write_bytes(b"original-pptx-bytes-v1")
            refresh_project_manifest(pdir, project_type="ppt", skill_id="ppt-lecture")
            mf_path = pdir / "work" / "project_manifest.json"
            orig_bytes = mf_path.read_bytes()
            orig_mtime_ns = mf_path.stat().st_mtime_ns
            orig_sha = json.loads(orig_bytes.decode("utf-8"))["sources"][0]["sha256"]

            # Modify locked source externally
            src_file.write_bytes(b"tampered-pptx-bytes-v2")
            get_res = client.get("/api/projects/lock-mf/manifest")
            self.assertEqual(get_res.status_code, 200)
            data = get_res.get_json()
            self.assertTrue(data["source_status"]["has_drift"])
            self.assertEqual(data["source_status"]["modified"], 1)
            self.assertEqual(data["source_status"]["locked_modified"], 1)
            self.assertEqual(data["source_status"]["files"][0]["status"], "modified")
            self.assertEqual(data["source_status"]["files"][0]["expected_sha256"], orig_sha)
            self.assertNotEqual(data["source_status"]["files"][0]["current_sha256"], orig_sha)

            # File on disk must be byte-for-byte untouched and still fail verify_manifest_integrity
            self.assertEqual(mf_path.read_bytes(), orig_bytes)
            self.assertEqual(mf_path.stat().st_mtime_ns, orig_mtime_ns)
            self.assertFalse(verify_manifest_integrity(pdir)["passed"])

            # Delete source file: GET reports missing without mutating disk
            src_file.unlink()
            miss_res = client.get("/api/projects/lock-mf/manifest")
            self.assertEqual(miss_res.status_code, 200)
            miss_data = miss_res.get_json()
            self.assertEqual(miss_data["source_status"]["missing"], 1)
            self.assertEqual(miss_data["source_status"]["locked_missing"], 1)
            self.assertEqual(miss_data["source_status"]["files"][0]["status"], "missing")
            self.assertEqual(mf_path.read_bytes(), orig_bytes)

            # Restore modified file & explicitly rebaseline via POST
            src_file.write_bytes(b"approved-pptx-bytes-v3")
            reb_res = client.post("/api/projects/lock-mf/manifest/rebaseline")
            self.assertEqual(reb_res.status_code, 200)
            reb_data = reb_res.get_json()
            self.assertFalse(reb_data["source_status"]["has_drift"])
            self.assertEqual(reb_data["source_status"]["matching"], 1)
            new_sha = reb_data["sources"][0]["sha256"]
            self.assertNotEqual(new_sha, orig_sha)
            self.assertTrue(verify_manifest_integrity(pdir)["passed"])

    def test_put_script_preserves_narration_lock_for_non_spoken_edits_and_clears_on_text_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            pdir = root / "projects" / "lock-script"
            pdir.mkdir(parents=True, exist_ok=True)
            script = _write_script(pdir, text="原话必须逐字保持。", speed=1.0, theme="tech-dark", aspect_ratio="16:9")
            record_narration_lock(pdir, script, reason="highlight_only")
            orig_lock = load_project_manifest(pdir)["narration_lock"]
            self.assertTrue(orig_lock["active"])

            # Edit speed, voice, provider, spotlight, theme, transition, aspect_ratio (spoken lines identical)
            payload = script.model_dump()
            payload["meta"]["tts"]["speed"] = 1.1
            payload["meta"]["tts"]["voice"] = "Tingting"
            payload["meta"]["tts"]["provider"] = "macos_say"
            payload["meta"]["theme"] = "biz-light"
            payload["meta"]["aspect_ratio"] = "9:16"
            payload["scenes"][0]["transition"] = "push"
            payload["scenes"][0]["beats"][0]["spotlight"] = {"x": 0.1, "y": 0.2, "w": 0.4, "h": 0.3}

            r_same = client.put("/api/projects/lock-script/script", json={"script": payload})
            self.assertEqual(r_same.status_code, 200, r_same.get_json())
            lock_after_non_spoken = load_project_manifest(pdir)["narration_lock"]
            self.assertIsNotNone(lock_after_non_spoken)
            self.assertTrue(lock_after_non_spoken["active"])
            self.assertEqual(lock_after_non_spoken["locked_at"], orig_lock["locked_at"])

            # Edit spoken text -> lock MUST be cleared
            payload["scenes"][0]["beats"][0]["lines"][0]["text"] = "修改后的新台词。"
            r_diff = client.put("/api/projects/lock-script/script", json={"script": payload})
            self.assertEqual(r_diff.status_code, 200, r_diff.get_json())
            self.assertIsNone(load_project_manifest(pdir)["narration_lock"])

            # Re-lock and verify editing tts_text also clears lock
            updated_script = load_script(pdir / "script.yaml")
            record_narration_lock(pdir, updated_script, reason="highlight_only")
            payload["scenes"][0]["beats"][0]["lines"][0]["tts_text"] = "修 改 后 的 新 台 词。"
            r_tts = client.put("/api/projects/lock-script/script", json={"script": payload})
            self.assertEqual(r_tts.status_code, 200)
            self.assertIsNone(load_project_manifest(pdir)["narration_lock"])

    def test_post_build_enforces_stage_gate_and_respects_legacy_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            started = threading.Event()

            def dummy_runner(job, project_dir, config, tts_profile, aspect, skip_clean, emit):
                started.set()
                emit(4, "完成", "ok")

            mgr = BuildJobManager(runner=dummy_runner, root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            pdir = root / "projects" / "gated-ep"
            pdir.mkdir(parents=True, exist_ok=True)
            _write_script(pdir, title="门控测试")

            # Unconfirmed script & voice -> 409 with Chinese message listing missing stages
            r_blocked = client.post("/api/projects/gated-ep/build", json={})
            self.assertEqual(r_blocked.status_code, 409)
            err = r_blocked.get_json()
            self.assertIn("2. 讲稿与重点", err["error"])
            self.assertIn("3. 配音与试听", err["error"])
            self.assertEqual(err["missing_stages"], ["script", "voice"])

            # Confirm script only -> still 409 mentioning voice
            self.assertEqual(client.post("/api/projects/gated-ep/stages/confirm", json={"stage": "script"}).status_code, 200)
            r_blocked2 = client.post("/api/projects/gated-ep/build", json={})
            self.assertEqual(r_blocked2.status_code, 409)
            self.assertEqual(r_blocked2.get_json()["missing_stages"], ["voice"])

            # Confirm voice -> build starts (202)
            self.assertEqual(client.post("/api/projects/gated-ep/stages/confirm", json={"stage": "voice"}).status_code, 200)
            r_ok = client.post("/api/projects/gated-ep/build", json={})
            self.assertEqual(r_ok.status_code, 202)
            self.assertTrue(started.wait(timeout=2))

            # Legacy completed project (MP4 + QA passed, no stage_state.json) -> allowed (202)
            leg_dir = root / "projects" / "legacy-build"
            (leg_dir / "output").mkdir(parents=True, exist_ok=True)
            _write_script(leg_dir, title="老成品")
            (leg_dir / "output" / "legacy-build.mp4").write_bytes(b"mp4")
            (leg_dir / "output" / "qa_report.json").write_text(json.dumps({"passed": True}), encoding="utf-8")
            # Wait briefly for dummy job slot to clear
            for _ in range(50):
                if mgr.active_job() is None:
                    break
                time.sleep(0.02)
            r_leg = client.post("/api/projects/legacy-build/build", json={})
            self.assertEqual(r_leg.status_code, 202)
            for _ in range(50):
                if mgr.active_job() is None:
                    break
                time.sleep(0.02)


class TestM12PerfIndexAndTasks(unittest.TestCase):
    def test_project_summary_sqlite_cache_zero_yaml_parses_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(20):
                pdir = root / "projects" / f"proj-{i:02d}"
                pdir.mkdir(parents=True, exist_ok=True)
                _write_script(pdir, title=f"课程标题 {i:02d}", num_scenes=20)

            app = create_app(root_dir=root)
            client = app.test_client()

            # Ensure only tasks.db exists in .factory_state (no extra DB file)
            db_files = list((root / ".factory_state").glob("*.db"))
            self.assertEqual([p.name for p in db_files], ["tasks.db"])

            # Cold request populates cache
            cold = client.get("/api/projects")
            self.assertEqual(cold.status_code, 200)
            self.assertEqual(len(cold.get_json()["projects"]), 20)

            # Warm requests: 0 load_script calls & <= 50ms latency
            warm_times_ms = []
            with patch("factory.web.server.load_script", side_effect=AssertionError("server.load_script called on warm hit")), \
                 patch("factory.stage_gate.load_script", side_effect=AssertionError("stage_gate.load_script called on warm hit")):
                for _ in range(5):
                    t0 = time.perf_counter()
                    res = client.get("/api/projects")
                    warm_times_ms.append((time.perf_counter() - t0) * 1000.0)
                    self.assertEqual(res.status_code, 200)
                    self.assertEqual(len(res.get_json()["projects"]), 20)
            median_projects_ms = statistics.median(warm_times_ms)
            self.assertLessEqual(median_projects_ms, 50.0, f"GET /api/projects warm median {median_projects_ms:.2f}ms > 50ms")

            # Warm single-project task filter: 0 load_script calls & <= 30ms latency
            single_times_ms = []
            with patch("factory.web.server.load_script", side_effect=AssertionError("server.load_script called")), \
                 patch("factory.stage_gate.load_script", side_effect=AssertionError("stage_gate.load_script called")):
                for _ in range(5):
                    t0 = time.perf_counter()
                    res = client.get("/api/tasks?slug=proj-05")
                    single_times_ms.append((time.perf_counter() - t0) * 1000.0)
                    self.assertEqual(res.status_code, 200)
            median_single_ms = statistics.median(single_times_ms)
            self.assertLessEqual(median_single_ms, 30.0, f"GET /api/tasks?slug=proj-05 warm median {median_single_ms:.2f}ms > 30ms")

            # External edit to proj-03 script.yaml refreshes ONLY proj-03
            _write_script(root / "projects" / "proj-03", title="已修改课程标题", num_scenes=22)
            with patch("factory.web.server.load_script", wraps=load_script) as spy_load:
                res_edit = client.get("/api/projects")
                self.assertEqual(res_edit.status_code, 200)
                self.assertEqual(spy_load.call_count, 1)
            by_slug = {p["slug"]: p for p in res_edit.get_json()["projects"]}
            self.assertEqual(by_slug["proj-03"]["title"], "已修改课程标题")
            self.assertEqual(by_slug["proj-03"]["scene_count"], 22)

            # External creation & deletion of MP4 invalidates cache
            mp4 = root / "projects" / "proj-07" / "output" / "proj-07.mp4"
            mp4.parent.mkdir(parents=True, exist_ok=True)
            mp4.write_bytes(b"video-bytes")
            by_slug2 = {p["slug"]: p for p in client.get("/api/projects").get_json()["projects"]}
            self.assertTrue(by_slug2["proj-07"]["has_video"])
            mp4.unlink()
            by_slug3 = {p["slug"]: p for p in client.get("/api/projects").get_json()["projects"]}
            self.assertFalse(by_slug3["proj-07"]["has_video"])

            # External project deletion prunes stale row in SQLite project_summaries
            import shutil

            shutil.rmtree(root / "projects" / "proj-19")
            res_prune = client.get("/api/projects")
            self.assertEqual(len(res_prune.get_json()["projects"]), 19)
            conn = sqlite3.connect(str(root / ".factory_state" / "tasks.db"))
            try:
                cnt = conn.execute("SELECT COUNT(*) FROM project_summaries").fetchone()[0]
                gone = conn.execute("SELECT COUNT(*) FROM project_summaries WHERE slug = 'proj-19'").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(cnt, 19)
            self.assertEqual(gone, 0)

    def test_legacy_db_log_count_migration_and_backfill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / ".factory_state"
            state_dir.mkdir(parents=True, exist_ok=True)
            db_path = state_dir / "tasks.db"

            # Create legacy table WITHOUT log_count column
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE tasks (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    slug TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress_pct INTEGER NOT NULL,
                    step INTEGER NOT NULL,
                    total_steps INTEGER NOT NULL,
                    step_label TEXT NOT NULL,
                    logs_json TEXT NOT NULL,
                    outputs_json TEXT NOT NULL,
                    qa_report_json TEXT,
                    error TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    finished_at REAL,
                    cancel_requested INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "old-1", "video_build", "ep1", "老任务", "succeeded", 100, 4, 4, "完成",
                    json.dumps(["l1", "l2", "l3"]), "{}", None, "", 10.0, 20.0, 20.0, 0,
                ),
            )
            conn.commit()
            conn.close()

            store = TaskStore(root)
            slim = store.list_tasks(include_logs=False)
            self.assertEqual(len(slim), 1)
            self.assertEqual(slim[0]["logs"], [])
            self.assertEqual(slim[0]["log_count"], 3)

            # Default include_logs=True remains backward compatible
            full = store.list_tasks()
            self.assertEqual(full[0]["logs"], ["l1", "l2", "l3"])
            self.assertEqual(full[0]["log_count"], 3)

    def test_151_tasks_sql_aggregation_log_free_list_and_title_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "projects" / "alpha-slug"
            pdir.mkdir(parents=True, exist_ok=True)
            _write_script(pdir, title="人工智能架构总览课程", num_scenes=2)

            pdir2 = root / "projects" / "beta-slug"
            pdir2.mkdir(parents=True, exist_ok=True)
            _write_script(pdir2, title="云原生运维实战", num_scenes=2)

            store = TaskStore(root)
            base_ts = time.time() - 500
            sample_logs = [f"[LOG {j:03d}] " + ("x" * 100) for j in range(100)]
            for i in range(151):
                st = "failed" if i % 10 == 0 else "succeeded"
                store.upsert(
                    {
                        "id": f"t-{i:03d}",
                        "kind": "video_build",
                        "slug": "alpha-slug",
                        "title": f"任务编号 {i:03d}",
                        "status": st,
                        "progress_pct": 100 if st == "succeeded" else 40,
                        "step": 4,
                        "total_steps": 4,
                        "step_label": "已完成" if st == "succeeded" else "渲染失败",
                        "logs": sample_logs,
                        "created_at": base_ts + i,
                        "updated_at": base_ts + i,
                        "finished_at": base_ts + i + 1,
                    }
                )
            store.upsert(
                {
                    "id": "b-001",
                    "kind": "ppt_ingest",
                    "slug": "beta-slug",
                    "title": "导入 PPT",
                    "status": "succeeded",
                    "progress_pct": 100,
                    "logs": ["ok"],
                    "created_at": base_ts - 10,
                    "updated_at": base_ts - 10,
                    "finished_at": base_ts - 9,
                }
            )

            mgr = BuildJobManager(root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            # Default log-free list: true SQL total == 151 (NOT 150!)
            res_slim = client.get("/api/tasks?slug=alpha-slug")
            self.assertEqual(res_slim.status_code, 200)
            slim_bytes = len(res_slim.get_data())
            slim_json = res_slim.get_json()
            self.assertFalse(slim_json["include_logs"])
            self.assertEqual(slim_json["total_groups"], 1)
            grp = slim_json["groups"][0]
            self.assertEqual(grp["counts"]["total"], 151)
            self.assertEqual(grp["counts"]["failed"], 16)
            self.assertEqual(grp["counts"]["succeeded"], 135)
            self.assertEqual(len(grp["tasks"]), 50)
            self.assertTrue(all(t["logs"] == [] and t["log_count"] == 100 for t in grp["tasks"]))

            # Compare payload size vs include_logs=1
            res_full = client.get("/api/tasks?slug=alpha-slug&include_logs=1")
            full_bytes = len(res_full.get_data())
            self.assertLess(slim_bytes * 10, full_bytes, f"slim={slim_bytes} vs full={full_bytes}")

            # Group pagination across alpha-slug & beta-slug
            page1 = client.get("/api/tasks?limit_groups=1&offset_groups=0&per_group_limit=5").get_json()
            page2 = client.get("/api/tasks?limit_groups=1&offset_groups=1&per_group_limit=5").get_json()
            self.assertEqual(page1["total_groups"], 2)
            self.assertEqual(page1["groups"][0]["slug"], "alpha-slug")
            self.assertEqual(len(page1["groups"][0]["tasks"]), 5)
            self.assertEqual(page1["groups"][0]["counts"]["total"], 151)
            self.assertEqual(page2["groups"][0]["slug"], "beta-slug")

            # Search by project_title matches alpha-slug even though task rows lack the title text
            res_title = client.get("/api/tasks?q=人工智能架构总览").get_json()
            self.assertEqual(res_title["total_groups"], 1)
            self.assertEqual(res_title["groups"][0]["slug"], "alpha-slug")
            self.assertEqual(res_title["groups"][0]["counts"]["total"], 151)

            # Detail drill-down returns FULL 100 logs
            detail = client.get("/api/tasks/t-150").get_json()
            self.assertEqual(len(detail["logs"]), 100)
            self.assertEqual(detail["log_count"], 100)
            self.assertIn("ops_logs", detail)
            self.assertIn("project_ops_logs", detail)

    def test_incremental_sse_seq_new_logs_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mgr = BuildJobManager(root_dir=root)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            gate = threading.Event()

            def worker(emit_progress, check_cancel):
                emit_progress(20, "第一步", "log-1", step=1)
                gate.wait(timeout=2)
                emit_progress(60, "第二步", "log-2", step=2)
                emit_progress(90, "第三步", "log-3", step=3)
                return {"ok": True}

            before_threads = set(threading.enumerate())
            task = mgr.submit_task("ai_narrate", "sse-proj", "SSE 增量测试", worker, total_steps=3)
            new_threads = [t for t in threading.enumerate() if t not in before_threads]
            try:
                time.sleep(0.05)
                gate.set()

                resp = client.get(f"/api/tasks/{task['id']}/events")
                raw = resp.get_data(as_text=True)
                resp.close()
                events = _parse_sse_events(raw)
                self.assertGreaterEqual(len(events), 2)

                # Monotonic integer id + seq
                ids = [int(ev["id"]) for ev in events]
                seqs = [ev["data"]["seq"] for ev in events]
                self.assertEqual(ids, seqs)
                self.assertTrue(all(ids[i] < ids[i + 1] for i in range(len(ids) - 1)))

                # Subsequent events must NOT resend full logs array
                for ev in events[1:]:
                    self.assertNotIn("logs", ev["data"])
                    self.assertIn("new_logs", ev["data"])

                # Reconstruct full logs from initial logs/new_logs + incremental new_logs
                reconstructed = []
                for idx, ev in enumerate(events):
                    if idx == 0 and "logs" in ev["data"]:
                        reconstructed.extend(ev["data"]["logs"])
                    else:
                        reconstructed.extend(ev["data"]["new_logs"])
                self.assertEqual(reconstructed, ["log-1", "log-2", "log-3"])

                # Resume via ?since_log=1 skips log-1 and omits full logs
                resp_since = client.get(f"/api/tasks/{task['id']}/events?since_log=1")
                ev_since = _parse_sse_events(resp_since.get_data(as_text=True))
                resp_since.close()
                self.assertEqual(len(ev_since), 1)
                self.assertNotIn("logs", ev_since[0]["data"])
                self.assertEqual(ev_since[0]["data"]["new_logs"], ["log-2", "log-3"])
                self.assertEqual(ev_since[0]["data"]["log_cursor"], 3)

                # Resume via Last-Event-ID header omits full logs and only sends unseen logs
                resp_lei = client.get(f"/api/tasks/{task['id']}/events", headers={"Last-Event-ID": "2"})
                ev_lei = _parse_sse_events(resp_lei.get_data(as_text=True))
                resp_lei.close()
                self.assertEqual(len(ev_lei), 1)
                self.assertGreater(int(ev_lei[0]["id"]), 2)
                self.assertNotIn("logs", ev_lei[0]["data"])
                self.assertEqual(ev_lei[0]["data"]["new_logs"], ["log-3"])

                # Bare mgr.iter_events(id) starts with "data: " for backward compatibility
                bare = list(mgr.iter_events(task["id"]))
                self.assertTrue(bare[0].startswith("data: "))
            finally:
                gate.set()
                for t in new_threads:
                    t.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
