from __future__ import annotations

import io
import json
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from evals.runner import (
    append_eval_ledger,
    create_blind_ab_pack,
    load_benchmark_suite,
    run_historical_pilot_regression,
    run_synthetic_negative_suite,
    summarize_ledger,
)
from factory import cli
from factory.web import create_app
from factory.web.server import _project_fingerprint

ROOT_DIR = Path(__file__).resolve().parent.parent


def _make_sample_project(root: Path, slug: str = "demo-eval") -> Path:
    pdir = root / "projects" / slug
    (pdir / "inputs").mkdir(parents=True, exist_ok=True)
    (pdir / "work").mkdir(parents=True, exist_ok=True)
    (pdir / "output").mkdir(parents=True, exist_ok=True)
    (pdir / "script.yaml").write_text(
        "meta:\n"
        "  title: Demo Eval\n"
        "  theme: tech-dark\n"
        "  aspect_ratio: '16:9'\n"
        "  fps: 30\n"
        "scenes:\n"
        "  - id: s01\n"
        "    template: hero\n"
        "    title: 开场测试\n"
        "    beats:\n"
        "      - id: b01\n"
        "        lines:\n"
        "          - text: 第一句旁白测试。\n",
        encoding="utf-8",
    )
    return pdir


def _build_real_mp4_project(root: Path, slug: str = "real-eval", *, with_audio: bool = True) -> Path:
    pdir = _make_sample_project(root, slug)
    duration_s = 2.0
    mp4_path = pdir / "output" / f"{slug}.mp4"
    srt_path = pdir / "output" / f"{slug}.srt"
    srt_path.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\n第一句旁白测试。\n",
        encoding="utf-8",
    )
    if with_audio:
        from evals.runner import _generate_speech_like_wav

        ref_wav = pdir / "work" / "master_raw.wav"
        _generate_speech_like_wav(ref_wav, duration_s=duration_s)
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={duration_s}",
                "-i", str(ref_wav),
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-shortest",
                str(mp4_path),
            ],
            check=True,
        )
    else:
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={duration_s}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an",
                str(mp4_path),
            ],
            check=True,
        )
    return pdir


class TestBenchmarkAndBlindEval(unittest.TestCase):
    def test_benchmark_tasks_10_items_5_categories(self) -> None:
        suite = load_benchmark_suite()
        tasks = suite["tasks"]
        self.assertEqual(len(tasks), 10)
        by_cat: dict[str, int] = {}
        seen_ids: set[str] = set()
        expected_ids = {
            "ppt_01", "ppt_02", "sci_01", "sci_02",
            "arch_01", "arch_02", "news_01", "news_02",
            "doc_01", "doc_02",
        }
        for t in tasks:
            seen_ids.add(t["id"])
            by_cat[t["category"]] = by_cat.get(t["category"], 0) + 1
            for req in ("id", "category", "title", "skill_id", "mode", "target_duration_sec", "aspect_ratio", "special_rubric", "dimension_weights", "source_manifest", "status"):
                self.assertIn(req, t, f"Missing {req} in task {t.get('id')}")
            self.assertGreaterEqual(len(t["special_rubric"]), 3)
            weights = t["dimension_weights"]
            self.assertEqual(len(weights), 6)
            self.assertAlmostEqual(sum(weights.values()), 1.0, places=3)
            if t["id"] == "ppt_01":
                self.assertGreaterEqual(weights["asset_fidelity"], 0.24)
        self.assertEqual(seen_ids, expected_ids)
        self.assertEqual(len(by_cat), 5)
        self.assertTrue(all(cnt == 2 for cnt in by_cat.values()))

    def test_historical_pilot_regression_100pct_recall(self) -> None:
        res = run_historical_pilot_regression()
        self.assertTrue(res["passed"], f"Historical pilot regression failed: {res['assertions_failed']}")
        self.assertEqual(res["defect_recall"], 1.0)
        self.assertEqual(res["false_passes"], 0)
        self.assertEqual(res["false_rejects"], 0)
        self.assertEqual(res["auto_accepted_count"], 0)
        by_id = {c["id"]: c for c in res["cases"]}
        self.assertEqual(by_id["L1"]["deliverable_status"], "REJECTED")
        self.assertEqual(by_id["L2"]["deliverable_status"], "REJECTED")
        self.assertEqual(by_id["negative_tone"]["deliverable_status"], "REJECTED")
        self.assertEqual(by_id["L3"]["deliverable_status"], "REVIEW_REQUIRED")
        self.assertEqual(by_id["A1"]["deliverable_status"], "REVIEW_REQUIRED")
        self.assertEqual(by_id["A2"]["deliverable_status"], "REVIEW_REQUIRED")

    def test_ledger_append_and_summarize(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "eval_ledger.jsonl"
            append_eval_ledger(ledger, {
                "task_id": "sci_01",
                "defect_recall": 1.0,
                "false_positives": 0,
                "first_pass_accepted": True,
                "rework_minutes": 0.0,
                "cost_usd": 0.05,
                "latency_s": 2.4,
                "human_score": 4.5,
                "model_score": 4.0,
            })
            append_eval_ledger(ledger, {
                "task_id": "sci_02",
                "defect_recall": 1.0,
                "false_positives": 1,
                "first_pass_accepted": False,
                "rework_minutes": 6.0,
                "cost_usd": 0.15,
                "latency_s": 3.6,
                "human_score": 3.5,
                "model_score": 4.0,
            })
            summary = summarize_ledger(ledger)
            self.assertEqual(summary["count"], 2)
            self.assertEqual(summary["defect_recall_avg"], 1.0)
            self.assertEqual(summary["false_positives_total"], 1)
            self.assertEqual(summary["first_pass_acceptance_rate"], 0.5)
            self.assertEqual(summary["rework_minutes_avg"], 3.0)
            self.assertAlmostEqual(summary["cost_usd_total"], 0.2, places=4)
            self.assertAlmostEqual(summary["human_model_mae"], 0.5, places=3)

    def test_blind_ab_pack_balanced_and_hidden_labels(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dir_a = base / "baseline_v1"
            dir_b = base / "candidate_eval_v2"
            (dir_a / "output").mkdir(parents=True)
            (dir_b / "output").mkdir(parents=True)
            (dir_a / "output" / "baseline_v1.mp4").write_bytes(b"fake-mp4-a")
            (dir_b / "output" / "candidate_eval_v2.mp4").write_bytes(b"fake-mp4-b")
            out_dir = base / "blind_pack"

            res = create_blind_ab_pack(
                "sci_02",
                dir_a,
                dir_b,
                out_dir,
                seed=42,
                label_a="baseline_v1",
                label_b="candidate_eval_v2",
            )
            blind_text = Path(res["blind_manifest_path"]).read_text(encoding="utf-8")
            self.assertNotIn("baseline_v1", blind_text)
            self.assertNotIn("candidate_eval_v2", blind_text)

            secret = json.loads(Path(res["secret_key_map_path"]).read_text(encoding="utf-8"))
            orders = {p["order_type"] for p in secret["pairs"]}
            self.assertEqual(orders, {"AB", "BA"})
            self.assertEqual(len(res["blind_manifest"]["pairs"]), 2)
            # Copied filenames are blinded to option_1.mp4 / option_2.mp4
            for pair in res["blind_manifest"]["pairs"]:
                names = [opt["files"][0] for opt in pair["options"]]
                self.assertEqual(names, ["option_1.mp4", "option_2.mp4"])

    def test_synthetic_negative_suite_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = run_synthetic_negative_suite(Path(td))
            self.assertTrue(res["passed"], f"Synthetic suite failed: {res['assertions_failed']}")
            self.assertEqual(res["defect_recall"], 1.0)
            self.assertEqual(res["false_passes"], 0)
            self.assertEqual(res["false_positives"], 0)


class TestEvalWebApiAndUi(unittest.TestCase):
    def test_web_eval_endpoints_and_409_blocker_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = _build_real_mp4_project(root, "silent-proj", with_audio=False)
            app = create_app(root_dir=root)
            client = app.test_client()

            # 1. GET eval before running
            r0 = client.get("/api/projects/silent-proj/eval")
            self.assertEqual(r0.status_code, 200)
            d0 = r0.get_json()
            self.assertFalse(d0["exists"])
            self.assertIsNone(d0["report"])
            self.assertEqual(d0["repair_history"], [])

            fp_before = _project_fingerprint(pdir)

            # 2. POST eval sync on silent MP4 -> REJECTED with blocking failure
            r1 = client.post("/api/projects/silent-proj/eval", json={"use_vlm": False})
            self.assertEqual(r1.status_code, 200)
            d1 = r1.get_json()
            self.assertTrue(d1["exists"])
            self.assertTrue(d1["report"]["has_blocking_failure"])
            self.assertEqual(d1["report"]["deliverable_status"], "REJECTED")
            self.assertIn("eval_report", d1["project"])
            self.assertIn("eval_repair_history", d1["project"])

            fp_after = _project_fingerprint(pdir)
            self.assertNotEqual(fp_before, fp_after)

            # 3. GET eval after running
            r2 = client.get("/api/projects/silent-proj/eval")
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(r2.get_json()["exists"])

            # 4. POST eval/review ACCEPTED without override -> 409 blocked!
            r3 = client.post(
                "/api/projects/silent-proj/eval/review",
                json={"decision": "ACCEPTED", "notes": "try accept blocked"},
            )
            self.assertEqual(r3.status_code, 409)

            # 5. POST eval/review REJECTED -> 200
            r4 = client.post(
                "/api/projects/silent-proj/eval/review",
                json={"decision": "REJECTED", "notes": "缺音轨确认驳回", "rework_minutes": 4.5},
            )
            self.assertEqual(r4.status_code, 200)
            self.assertEqual(r4.get_json()["report"]["deliverable_status"], "REJECTED")

            # 6. POST eval/repair sync mode (mocked repair_eval_issues for fast deterministic API test)
            fake_repair = {
                "ok": True,
                "project_slug": "silent-proj",
                "rounds_run": 1,
                "max_rounds": 2,
                "target_issues": ["ISS-01"],
                "target_scenes": ["s01"],
                "repaired_scenes": ["s01"],
                "skipped_protected_scenes": [],
                "preserved_scenes": ["s02"],
                "rerendered_scenes": ["s01"],
                "resolved_issue_ids": ["ISS-01"],
                "remaining_issue_ids": [],
                "before_status": "REJECTED",
                "after_status": "REVIEW_REQUIRED",
                "rework_duration_s": 1.2,
                "handoff_to_human": False,
                "handoff_reason": "",
            }
            with mock.patch("factory.eval_repair.repair_eval_issues", return_value=fake_repair) as m_rep:
                r5 = client.post(
                    "/api/projects/silent-proj/eval/repair",
                    json={"issue_ids": ["ISS-01"], "max_rounds": 2, "allow_llm": False, "sync": True},
                )
                self.assertEqual(r5.status_code, 200)
                self.assertEqual(r5.get_json()["after_status"], "REVIEW_REQUIRED")
                m_rep.assert_called_once()

                # Async mode returns 202 task
                r6 = client.post(
                    "/api/projects/silent-proj/eval/repair",
                    json={"issue_ids": ["ISS-01"], "max_rounds": 2, "allow_llm": False},
                )
                self.assertEqual(r6.status_code, 202)
                task = r6.get_json()
                self.assertEqual(task["kind"], "eval_repair")
                self.assertEqual(task["slug"], "silent-proj")
                for _ in range(50):
                    st = client.get(f"/api/tasks/{task['id']}").get_json()["status"]
                    if st in ("succeeded", "failed", "cancelled"):
                        break
                    time.sleep(0.05)
                self.assertEqual(st, "succeeded")

            # 7. POST eval async mode returns 202 task and finishes cleanly
            r7 = client.post("/api/projects/silent-proj/eval?async=1", json={"use_vlm": False})
            self.assertEqual(r7.status_code, 202)
            eval_task = r7.get_json()
            self.assertEqual(eval_task["kind"], "video_eval")
            for _ in range(100):
                st2 = client.get(f"/api/tasks/{eval_task['id']}").get_json()["status"]
                if st2 in ("succeeded", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            self.assertEqual(st2, "succeeded")

    def test_web_eval_review_accept_succeeds_when_no_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _build_real_mp4_project(root, "voiced-proj", with_audio=True)
            app = create_app(root_dir=root)
            client = app.test_client()

            r_eval = client.post("/api/projects/voiced-proj/eval", json={"use_vlm": False})
            self.assertEqual(r_eval.status_code, 200)
            rep = r_eval.get_json()["report"]
            self.assertFalse(rep["has_blocking_failure"])
            self.assertEqual(rep["deliverable_status"], "REVIEW_REQUIRED")

            r_acc = client.post(
                "/api/projects/voiced-proj/eval/review",
                json={"decision": "ACCEPTED", "reviewer": "tester", "notes": "听审通过", "rework_minutes": 1.5},
            )
            self.assertEqual(r_acc.status_code, 200)
            self.assertEqual(r_acc.get_json()["report"]["deliverable_status"], "ACCEPTED")

    def test_static_js_syntax_and_ui_anchors(self) -> None:
        for js_rel in ("factory/web/static/app.js", "factory/web/static/guards.js"):
            proc = subprocess.run(
                ["node", "--check", str(ROOT_DIR / js_rel)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"node --check failed for {js_rel}: {proc.stderr}")

        html = (ROOT_DIR / "factory/web/static/index.html").read_text(encoding="utf-8")
        for anchor in (
            'id="eval-section-block"',
            'id="eval-deliverable-badge"',
            'id="btn-run-video-eval"',
            'id="btn-run-video-eval-deep"',
            'id="btn-repair-all-eval"',
            'id="eval-blocker-banner"',
            'id="eval-dimensions-grid"',
            'id="eval-issues-list"',
            'id="eval-human-review-bar"',
            'id="eval-review-notes"',
            'id="eval-rework-minutes"',
            'id="btn-eval-accept"',
            'id="btn-eval-reject"',
            'id="provider-status-eval"',
            'id="model-pane-eval"',
            'id="ctrl-eval-vlm-mode"',
            'id="ctrl-eval-asr-mode"',
            'id="set-eval-vlm-api-key"',
            'id="set-eval-asr-api-key"',
        ):
            self.assertIn(anchor, html)

        guards_js = (ROOT_DIR / "factory/web/static/guards.js").read_text(encoding="utf-8")
        self.assertIn("screen_number_ocr_sync", guards_js)
        self.assertIn("ASR_VERIFIED", guards_js)

    def test_settings_persists_eval_vlm_and_asr_with_secret_masking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = create_app(root_dir=root)
            client = app.test_client()

            r_put = client.put(
                "/api/settings",
                json={
                    "values": {
                        "EVAL_VLM_MODE": "openai_compat",
                        "EVAL_VLM_API_KEY": "sk-eval-vlm-secret-123456",
                        "EVAL_VLM_BASE_URL": "https://api.example.com/v1",
                        "EVAL_VLM_MODEL": "qwen3-vl-plus",
                        "EVAL_ASR_MODE": "openai_compat",
                        "EVAL_ASR_API_KEY": "sk-eval-asr-secret-987654",
                        "EVAL_ASR_BASE_URL": "https://asr.example.com/v1",
                        "EVAL_ASR_MODEL": "fun-asr",
                    }
                },
            )
            self.assertEqual(r_put.status_code, 200)
            data = r_put.get_json()
            self.assertIn("eval_vlm", data)
            self.assertIn("eval_asr", data)
            settings = data["settings"]
            self.assertEqual(settings["EVAL_VLM_MODE"]["value"], "openai_compat")
            self.assertEqual(settings["EVAL_VLM_BASE_URL"]["value"], "https://api.example.com/v1")
            self.assertEqual(settings["EVAL_VLM_MODEL"]["value"], "qwen3-vl-plus")
            self.assertTrue(settings["EVAL_VLM_API_KEY"]["is_secret"])
            self.assertTrue(settings["EVAL_VLM_API_KEY"]["configured"])
            self.assertNotIn("sk-eval-vlm-secret-123456", settings["EVAL_VLM_API_KEY"]["masked"])
            self.assertTrue(settings["EVAL_VLM_API_KEY"]["masked"].startswith("sk-e"))
            self.assertTrue(settings["EVAL_VLM_API_KEY"]["masked"].endswith("3456"))

            self.assertEqual(settings["EVAL_ASR_MODE"]["value"], "openai_compat")
            self.assertEqual(settings["EVAL_ASR_BASE_URL"]["value"], "https://asr.example.com/v1")
            self.assertEqual(settings["EVAL_ASR_MODEL"]["value"], "fun-asr")
            self.assertTrue(settings["EVAL_ASR_API_KEY"]["is_secret"])
            self.assertTrue(settings["EVAL_ASR_API_KEY"]["configured"])
            self.assertNotIn("sk-eval-asr-secret-987654", settings["EVAL_ASR_API_KEY"]["masked"])

            # Verify persisted in .env across GET /api/settings
            r_get = client.get("/api/settings")
            self.assertEqual(r_get.status_code, 200)
            g = r_get.get_json()
            self.assertEqual(g["settings"]["EVAL_VLM_MODEL"]["value"], "qwen3-vl-plus")
            self.assertEqual(g["settings"]["EVAL_ASR_MODEL"]["value"], "fun-asr")
            self.assertTrue(g["settings"]["EVAL_VLM_API_KEY"]["configured"])
            self.assertTrue(g["settings"]["EVAL_ASR_API_KEY"]["configured"])

    def test_post_eval_forwards_vlm_asr_ocr_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_sample_project(root, "flags-proj")
            app = create_app(root_dir=root)
            client = app.test_client()

            fake_report = {
                "deliverable_status": "REVIEW_REQUIRED",
                "technical_gate": "PASS",
                "has_blocking_failure": False,
                "issues": [],
            }
            with mock.patch("factory.video_eval.evaluate_project", return_value=fake_report) as m_eval:
                r1 = client.post("/api/projects/flags-proj/eval", json={})
                self.assertEqual(r1.status_code, 200)
                _, kw1 = m_eval.call_args
                self.assertFalse(kw1["use_vlm"])
                self.assertFalse(kw1["enable_asr"])
                self.assertTrue(kw1["enable_ocr"])

                r2 = client.post(
                    "/api/projects/flags-proj/eval",
                    json={"use_vlm": True, "enable_asr": True, "enable_ocr": False},
                )
                self.assertEqual(r2.status_code, 200)
                _, kw2 = m_eval.call_args
                self.assertTrue(kw2["use_vlm"])
                self.assertTrue(kw2["enable_asr"])
                self.assertFalse(kw2["enable_ocr"])


class TestEvalCli(unittest.TestCase):
    def test_cli_eval_bench_list_and_regression(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["eval-bench", "--list"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("ppt_01", out)
        self.assertIn("sci_02", out)
        self.assertIn("doc_02", out)

        with tempfile.TemporaryDirectory() as td:
            out_json = Path(td) / "reg_report.json"
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli.main(["eval-bench", "--regression", "--output", str(out_json)])
            self.assertEqual(rc2, 0, f"eval-bench --regression failed:\n{buf2.getvalue()}")
            saved = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertTrue(saved["ok"])
            self.assertEqual(saved["historical_pilot"]["defect_recall"], 1.0)
            self.assertEqual(saved["synthetic_negative"]["defect_recall"], 1.0)

    def test_cli_eval_standalone_mp4_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p_silent = _build_real_mp4_project(root, "cli-silent", with_audio=False)
            p_voiced = _build_real_mp4_project(root, "cli-voiced", with_audio=True)

            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = cli.main(["eval", str(p_silent / "output" / "cli-silent.mp4"), "--json"])
            self.assertEqual(rc1, 1)
            rep1 = json.loads(buf1.getvalue())
            self.assertTrue(rep1["has_blocking_failure"])
            self.assertEqual(rep1["deliverable_status"], "REJECTED")

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli.main(["eval", str(p_voiced), "--json"])
            self.assertEqual(rc2, 0)
            rep2 = json.loads(buf2.getvalue())
            self.assertFalse(rep2["has_blocking_failure"])
            self.assertEqual(rep2["deliverable_status"], "REVIEW_REQUIRED")

    def test_cli_eval_repair_prints_summary(self) -> None:
        fake_res = {
            "ok": True,
            "project_slug": "demo-proj",
            "rounds_run": 1,
            "max_rounds": 2,
            "preserved_scenes": ["s01", "s02"],
            "rerendered_scenes": ["s03"],
            "skipped_protected_scenes": [],
            "resolved_issue_ids": ["ISS-03"],
            "remaining_issue_ids": [],
            "before_status": "REJECTED",
            "after_status": "REVIEW_REQUIRED",
            "rework_duration_s": 4.2,
            "handoff_to_human": False,
            "handoff_reason": "",
        }
        with tempfile.TemporaryDirectory() as td:
            pdir = _make_sample_project(Path(td), "demo-proj")
            buf = io.StringIO()
            with mock.patch("factory.eval_repair.repair_eval_issues", return_value=fake_res) as m_rep:
                with redirect_stdout(buf):
                    rc = cli.main(["eval-repair", str(pdir), "--issue", "ISS-03", "--scene", "s03", "--max-rounds", "2", "--no-llm"])
            self.assertEqual(rc, 0)
            m_rep.assert_called_once()
            out = buf.getvalue()
            self.assertIn("REJECTED -> REVIEW_REQUIRED", out)
            self.assertIn("s01, s02", out)
            self.assertIn("s03", out)
            self.assertIn("ISS-03", out)

    def test_cli_eval_forwards_asr_and_no_ocr_flags(self) -> None:
        fake_report = {
            "deliverable_status": "REVIEW_REQUIRED",
            "technical_gate": "PASS",
            "has_blocking_failure": False,
            "checks": [],
            "dimensions": {},
            "issues": [],
        }
        with tempfile.TemporaryDirectory() as td:
            pdir = _make_sample_project(Path(td), "cli-flags")
            mp4 = pdir / "output" / "cli-flags.mp4"
            mp4.write_bytes(b"fake")

            with mock.patch("factory.video_eval.evaluate_project", return_value=fake_report) as m_proj:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["eval", str(pdir), "--enable-asr", "--no-ocr", "--json"])
                self.assertEqual(rc, 0)
                _, kw = m_proj.call_args
                self.assertTrue(kw["enable_asr"])
                self.assertFalse(kw["enable_ocr"])

            with mock.patch("factory.video_eval.evaluate_mp4_standalone", return_value=fake_report) as m_mp4:
                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = cli.main(["eval", str(mp4), "--enable-asr", "--no-ocr", "--json"])
                self.assertEqual(rc2, 0)
                _, kw2 = m_mp4.call_args
                self.assertTrue(kw2["enable_asr"])
                self.assertFalse(kw2["enable_ocr"])


if __name__ == "__main__":
    unittest.main()
