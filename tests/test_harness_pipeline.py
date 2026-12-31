from __future__ import annotations

import io
import json
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from factory import cli
from factory.config import FactoryConfig
from factory.harness import load_harness_history, run_production_harness
from factory.schema import TimelineManifest, VideoScript, save_script
from factory.web import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent


def _sample_script(template: str = "code_motion") -> VideoScript:
    if template == "slide_deck":
        scenes = [
            {
                "id": "s01",
                "template": "slide_deck",
                "title": "封面页",
                "slide_image": "work/ppt_slides/slide_01.png",
                "beats": [{"id": "b01", "lines": [{"text": "欢迎来到原画 PPT 课程。"}]}],
            },
            {
                "id": "s02",
                "template": "slide_deck",
                "title": "架构页",
                "slide_image": "work/ppt_slides/slide_02.png",
                "beats": [{"id": "b01", "lines": [{"text": "这是第二页核心架构图。"}]}],
            },
        ]
    else:
        scenes = [
            {
                "id": "s01",
                "template": "code_motion",
                "title": "只插一根线，是偷工减料吗？",
                "motion_tone": "light",
                "motion_variant": "hero_statement",
                "motion_concept": "双机箱单心跳线",
                "motion_code": 'M.headline("只插一根线，", "是偷工减料吗？");',
                "beats": [{"id": "b01", "lines": [{"text": "为什么两台网闸之间只插一根线？"}]}],
            },
            {
                "id": "s02",
                "template": "code_motion",
                "title": "千兆通道，只用了 0.002%",
                "motion_tone": "dark",
                "motion_variant": "stat_impact",
                "motion_concept": "巨型数字 0.002%",
                "motion_code": 'M.heroStat(M.cx, M.cy, "0.002%", "千兆通道占比");',
                "beats": [{"id": "b01", "lines": [{"text": "心跳流量还不到千兆口的百分之零点零零二。"}]}],
            },
        ]
    return VideoScript.model_validate(
        {
            "meta": {
                "title": "Harness Demo",
                "aspect_ratio": "3:4" if template != "slide_deck" else "16:9",
                "fps": 60 if template != "slide_deck" else 30,
                "theme": "editorial-motion" if template != "slide_deck" else "tech-dark",
            },
            "scenes": scenes,
        }
    )


def _sample_manifest(pdir: Path, script: VideoScript) -> TimelineManifest:
    width, height = script.meta.dimensions
    fps = script.meta.fps
    sr = 24000
    scenes_tl = []
    cur_ms = 0
    cur_sample = 0
    sub_idx = 1
    for idx, sc in enumerate(script.scenes):
        wav = pdir / "work" / "audio" / f"{sc.id}.wav"
        wav.parent.mkdir(parents=True, exist_ok=True)
        wav.write_bytes(b"RIFF0000WAVE")
        dur_ms = 3000
        dur_samples = int(sr * dur_ms / 1000)
        frames = int(fps * dur_ms / 1000)
        scenes_tl.append(
            {
                "scene_id": sc.id,
                "scene_index": idx,
                "start_sample": cur_sample,
                "end_sample": cur_sample + dur_samples,
                "start_ms": cur_ms,
                "end_ms": cur_ms + dur_ms,
                "duration_ms": dur_ms,
                "frame_count": frames,
                "audio_path": f"work/audio/{sc.id}.wav",
                "beats": [
                    {
                        "beat_id": b.id,
                        "beat_index": bi,
                        "local_start_ms": 0,
                        "local_end_ms": dur_ms,
                        "anim_end_ms": dur_ms,
                        "reveal_index": b.reveal_index,
                        "spotlight": b.spotlight,
                        "highlight_lines": list(b.highlight_lines),
                    }
                    for bi, b in enumerate(sc.beats)
                ],
                "subtitles": [
                    {
                        "index": sub_idx,
                        "text": sc.beats[0].lines[0].text,
                        "local_start_ms": 0,
                        "local_end_ms": dur_ms,
                        "global_start_ms": cur_ms,
                        "global_end_ms": cur_ms + dur_ms,
                    }
                ],
            }
        )
        cur_ms += dur_ms
        cur_sample += dur_samples
        sub_idx += 1
    manifest = TimelineManifest.model_validate(
        {
            "sample_rate": sr,
            "fps": fps,
            "width": width,
            "height": height,
            "total_samples": cur_sample,
            "total_duration_ms": cur_ms,
            "total_frames": int(fps * cur_ms / 1000),
            "scenes": scenes_tl,
        }
    )
    (pdir / "work" / "timeline.json").write_text(
        json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest


def _sample_plan() -> dict:
    return {
        "schema_version": 1,
        "status": "draft",
        "title": "Harness Demo",
        "subtitle": "自动制片验证",
        "hook": "反常识钩子",
        "audience": "工程师",
        "aspect_ratio": "3:4",
        "theme": "editorial-motion",
        "fps": 60,
        "scenes": [
            {
                "id": "s01",
                "title": "只插一根线，是偷工减料吗？",
                "motion_tone": "light",
                "visual_archetype": "hero_statement",
                "visual_metaphor": "双机箱单心跳线",
                "spoken_lines": ["为什么两台网闸之间只插一根线？"],
                "evidence": [],
            },
            {
                "id": "s02",
                "title": "千兆通道，只用了 0.002%",
                "motion_tone": "dark",
                "visual_archetype": "stat_impact",
                "visual_metaphor": "巨型数字 0.002%",
                "spoken_lines": ["心跳流量还不到千兆口的百分之零点零零二。"],
                "evidence": [],
            },
        ],
    }


def _sample_eval_report(
    *,
    status: str = "TECH_VERIFIED",
    blocking: bool = False,
    issues: list | None = None,
) -> dict:
    return {
        "deliverable_status": status,
        "has_blocking_failure": blocking,
        "blocking_issue_ids": [i["id"] for i in (issues or []) if i.get("severity") == "blocker"],
        "issues": issues or [],
        "dimensions": {
            "instruction_following": {"label": "指令遵循", "score_1_to_5": 5, "status": "PASS"},
            "factual_accuracy": {"label": "事实与表达准确性", "score_1_to_5": 5, "status": "PASS"},
            "asset_fidelity": {"label": "素材与锁定保真", "score_1_to_5": 5, "status": "PASS"},
            "narrative_value": {"label": "叙事与教学价值", "score_1_to_5": 4, "status": "PASS"},
            "visual_motion": {"label": "画面与动效表达", "score_1_to_5": 4 if not blocking else 2, "status": "PASS" if not blocking else "FAIL"},
            "audio_av_sync": {"label": "旁白质量与音画同步", "score_1_to_5": 5, "status": "PASS"},
        },
    }


class TestHarnessOrchestrator(unittest.TestCase):
    def _make_doc_project(self, root: Path, slug: str = "harness-doc") -> Path:
        pdir = root / "projects" / slug
        (pdir / "inputs").mkdir(parents=True, exist_ok=True)
        (pdir / "work").mkdir(parents=True, exist_ok=True)
        (pdir / "output").mkdir(parents=True, exist_ok=True)
        (pdir / "inputs" / "article.md").write_text("# 网闸\n六大厂商均采用单心跳直连。\n", encoding="utf-8")
        (pdir / "work" / "launch_config.json").write_text(
            json.dumps(
                {
                    "theme": "editorial-motion",
                    "aspect_ratio": "3:4",
                    "fps": 60,
                    "focus_brief": "重点讲反常识与量化依据",
                    "bgm": "minimal-doc",
                    "bgm_volume": 0.12,
                    "sfx": True,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return pdir

    def test_end_to_end_auto_heal_triggered_on_xray_dynamic_collision(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = self._make_doc_project(root)
            cfg = FactoryConfig.from_root(root)
            call_order: list[str] = []

            def fake_gen_plan(project_dir, **kwargs):
                call_order.append("stage1_plan")
                self.assertEqual(kwargs["brief"], "重点讲反常识与量化依据")
                self.assertEqual(kwargs["aspect_ratio"], "3:4")
                self.assertEqual(kwargs["theme"], "editorial-motion")
                self.assertEqual(kwargs["fps"], 60)
                plan = _sample_plan()
                (project_dir / "work" / "director_plan.json").write_text(
                    json.dumps(plan, ensure_ascii=False), encoding="utf-8"
                )
                return plan

            def fake_commit(project_dir, **kwargs):
                call_order.append("stage2_commit")
                self.assertTrue(kwargs["synthesize_audio"])
                self.assertTrue(kwargs["generate_code"])
                self.assertTrue(kwargs["verify_in_browser"])
                self.assertTrue(kwargs["enable_vlm_review"])
                sc = _sample_script("code_motion")
                save_script(sc, project_dir / "script.yaml")
                _sample_manifest(project_dir, sc)
                if kwargs.get("on_progress"):
                    kwargs["on_progress"](1, 2, "生成第1幕")
                    kwargs["on_progress"](2, 2, "生成第2幕")
                return {
                    "ok": True,
                    "scene_count": 2,
                    "timeline_ready": True,
                    "duration_sec": 6.0,
                    "upgraded_count": 2,
                    "failed_count": 0,
                    "upgraded": [
                        {
                            "scene_id": "s01",
                            "quality_score": 96,
                            "vlm_review": {"status": "PASS", "passed": True, "scores": {"aesthetics": 5, "legibility": 5}},
                        },
                        {
                            "scene_id": "s02",
                            "quality_score": 94,
                            "vlm_review": {"status": "PASS", "passed": True, "scores": {"aesthetics": 4, "legibility": 5}},
                        },
                    ],
                    "failed": [],
                }

            def fake_render(script, manifest, project_dir, stage_dir, **kwargs):
                call_order.append("stage3_render")
                self.assertFalse(kwargs["include_clean"])
                return [{"scene_id": sc.id} for sc in script.scenes]

            def fake_assemble(manifest, project_dir, rendered_slices, srt_path):
                call_order.append("stage3_assemble")
                mp4 = project_dir / "output" / f"{project_dir.name}.mp4"
                mp4.write_bytes(b"fake-mp4")
                return {"burned_mp4": str(mp4), "srt": str(srt_path)}

            def fake_qa(project_dir, manifest, srt_path, **kwargs):
                call_order.append("stage3_qa")
                return {"passed": True}

            xray_issue = {
                "id": "EV-01",
                "check_id": "xray_dynamic_collision",
                "scene_id": "s02",
                "severity": "review",
                "status": "open",
                "repairable": True,
                "evidence": "动态文本碰撞重叠",
            }
            eval_calls: list[dict] = []

            def fake_eval(project_dir, **kwargs):
                eval_calls.append(kwargs)
                if len(eval_calls) == 1:
                    call_order.append("stage4_eval")
                    return _sample_eval_report(status="REVIEW_REQUIRED", blocking=False, issues=[xray_issue])
                call_order.append("stage5_reeval")
                return _sample_eval_report(status="TECH_VERIFIED", blocking=False, issues=[])

            def fake_repair(project_dir, **kwargs):
                call_order.append("stage5_repair")
                self.assertEqual(kwargs["issue_ids"], ["EV-01"])
                self.assertEqual(kwargs["max_rounds"], 1)
                self.assertTrue(kwargs["allow_llm"])
                return {
                    "ok": True,
                    "repaired_scenes": ["s02"],
                    "preserved_scenes": ["s01"],
                    "rerendered_scenes": ["s02"],
                    "resolved_issue_ids": ["EV-01"],
                    "remaining_issue_ids": [],
                }

            progress_events: list[tuple[int, int, str]] = []
            with (
                patch("factory.harness.generate_director_plan", side_effect=fake_gen_plan),
                patch("factory.harness.commit_director_plan", side_effect=fake_commit),
                patch("factory.harness.render_all_scenes", side_effect=fake_render),
                patch("factory.harness.assemble_final_videos", side_effect=fake_assemble),
                patch("factory.harness.run_qa_checks", side_effect=fake_qa),
                patch("factory.harness.evaluate_project", side_effect=fake_eval),
                patch("factory.harness.repair_eval_issues", side_effect=fake_repair),
            ):
                res = run_production_harness(
                    pdir,
                    config=cfg,
                    max_auto_heal_rounds=1,
                    on_progress=lambda c, t, m: progress_events.append((c, t, m)),
                )

            self.assertEqual(
                call_order,
                [
                    "stage1_plan",
                    "stage2_commit",
                    "stage3_render",
                    "stage3_assemble",
                    "stage3_qa",
                    "stage4_eval",
                    "stage5_repair",
                    "stage5_reeval",
                ],
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["ppt_preserved"])
            self.assertEqual(res["archetypes"], ["hero_statement", "stat_impact"])
            self.assertEqual(res["before_eval_status"], "REVIEW_REQUIRED")
            self.assertEqual(res["after_eval_status"], "TECH_VERIFIED")
            self.assertEqual(res["deliverable_status"], "TECH_VERIFIED")
            self.assertTrue(res["auto_heal_triggered"])
            self.assertEqual(res["auto_healed_scenes"], ["s02"])
            self.assertEqual(res["preserved_scenes"], ["s01"])
            self.assertEqual(res["resolved_issue_ids"], ["EV-01"])
            self.assertEqual(res["remaining_issue_ids"], [])
            self.assertIn("s01", res["vlm_generation_scores"])
            self.assertEqual(len(res["dimensions_summary"]), 6)
            self.assertIn("eval_report", res)
            self.assertEqual(len(eval_calls), 2)
            self.assertTrue(eval_calls[1]["use_vlm"])
            self.assertTrue(eval_calls[1]["enable_asr"])
            self.assertTrue(eval_calls[1]["enable_ocr"])
            self.assertEqual(progress_events[-1][0], 100)

            hist = load_harness_history(pdir)
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0]["project_slug"], pdir.name)
            self.assertNotIn("eval_report", hist[0])

    def test_auto_heal_skipped_when_clean_and_reuse_existing_plan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = self._make_doc_project(root)
            cfg = FactoryConfig.from_root(root)
            (pdir / "work" / "director_plan.json").write_text(
                json.dumps(_sample_plan(), ensure_ascii=False), encoding="utf-8"
            )

            def fake_commit(project_dir, **kwargs):
                sc = _sample_script("code_motion")
                save_script(sc, project_dir / "script.yaml")
                _sample_manifest(project_dir, sc)
                return {"ok": True, "scene_count": 2, "upgraded_count": 2, "failed_count": 0, "upgraded": [], "failed": []}

            with (
                patch("factory.harness.generate_director_plan") as mock_gen,
                patch("factory.harness.commit_director_plan", side_effect=fake_commit),
                patch("factory.harness.render_all_scenes", return_value=[]),
                patch("factory.harness.assemble_final_videos", return_value={"burned_mp4": str(pdir / "output" / f"{pdir.name}.mp4")}),
                patch("factory.harness.run_qa_checks", return_value={"passed": True}),
                patch("factory.harness.evaluate_project", return_value=_sample_eval_report(status="TECH_VERIFIED", blocking=False, issues=[])) as mock_eval,
                patch("factory.harness.repair_eval_issues") as mock_repair,
            ):
                res = run_production_harness(pdir, config=cfg, reuse_existing_plan=True)

            mock_gen.assert_not_called()
            mock_repair.assert_not_called()
            self.assertEqual(mock_eval.call_count, 1)
            self.assertFalse(res["auto_heal_triggered"])
            self.assertEqual(res["auto_healed_scenes"], [])
            self.assertEqual(res["preserved_scenes"], ["s01", "s02"])
            self.assertTrue(res["ok"])

    def test_ppt_slide_deck_protection_never_overwrites_plan_or_auto_heals(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = root / "projects" / "ppt-protected"
            (pdir / "inputs").mkdir(parents=True, exist_ok=True)
            (pdir / "work").mkdir(parents=True, exist_ok=True)
            (pdir / "output").mkdir(parents=True, exist_ok=True)
            sc = _sample_script("slide_deck")
            save_script(sc, pdir / "script.yaml")
            cfg = FactoryConfig.from_root(root)

            class DummyTTS:
                def close(self):
                    pass

            def fake_build_tl(script, project_dir, tts):
                m = _sample_manifest(project_dir, script)
                srt = project_dir / "output" / f"{project_dir.name}.srt"
                srt.write_text("1\n00:00:00,000 --> 00:00:03,000\n欢迎来到原画 PPT 课程。\n", encoding="utf-8")
                return m, srt

            major_issue = {
                "id": "EV-01",
                "check_id": "low_motion_segment",
                "scene_id": "s01",
                "severity": "major",
                "status": "open",
                "repairable": True,
                "evidence": "PPT 静止",
            }
            with (
                patch("factory.harness.generate_director_plan") as mock_gen,
                patch("factory.harness.commit_director_plan") as mock_commit,
                patch("factory.tts.create_tts_provider", return_value=DummyTTS()),
                patch("factory.harness.build_timeline_and_srt", side_effect=fake_build_tl),
                patch("factory.harness.render_all_scenes", return_value=[]),
                patch("factory.harness.assemble_final_videos", return_value={"burned_mp4": str(pdir / "output" / f"{pdir.name}.mp4")}),
                patch("factory.harness.run_qa_checks", return_value={"passed": True}),
                patch("factory.harness.evaluate_project", return_value=_sample_eval_report(status="REVIEW_REQUIRED", blocking=False, issues=[major_issue])),
                patch("factory.harness.repair_eval_issues") as mock_repair,
            ):
                res = run_production_harness(pdir, config=cfg)

            mock_gen.assert_not_called()
            mock_commit.assert_not_called()
            mock_repair.assert_not_called()
            self.assertTrue(res["ppt_preserved"])
            self.assertFalse(res["auto_heal_triggered"])
            self.assertEqual(res["scene_count"], 2)
            self.assertEqual(res["deliverable_status"], "REVIEW_REQUIRED")

    def test_harness_history_caps_at_20_entries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = self._make_doc_project(root)
            cfg = FactoryConfig.from_root(root)
            existing = [{"timestamp": f"2026-01-01T00:00:{i:02d}Z", "ok": True} for i in range(25)]
            (pdir / "work" / "harness_history.json").write_text(json.dumps(existing), encoding="utf-8")
            sc = _sample_script("slide_deck")
            save_script(sc, pdir / "script.yaml")
            _sample_manifest(pdir, sc)

            with (
                patch("factory.harness.render_all_scenes", return_value=[]),
                patch("factory.harness.assemble_final_videos", return_value={"burned_mp4": ""}),
                patch("factory.harness.run_qa_checks", return_value={"passed": True}),
                patch("factory.harness.evaluate_project", return_value=_sample_eval_report()),
            ):
                run_production_harness(pdir, config=cfg)

            hist = load_harness_history(pdir)
            self.assertEqual(len(hist), 20)
            self.assertEqual(hist[-1]["project_slug"], pdir.name)


class TestHarnessWebAndCLI(unittest.TestCase):
    def test_web_api_harness_run_sync_busy_guard_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = create_app(root_dir=root)
            client = app.test_client()

            cr = client.post(
                "/api/projects",
                json={
                    "slug": "web-harness",
                    "project_type": "markdown",
                    "theme": "editorial-motion",
                    "aspect_ratio": "3:4",
                    "fps": 60,
                },
            )
            self.assertEqual(cr.status_code, 201)
            client.post(
                "/api/projects/web-harness/save-markdown",
                json={"filename": "article.md", "content": "# Demo\n测试内容"},
            )

            fake_summary = {
                "timestamp": "2026-12-31T03:00:00.000Z",
                "ok": True,
                "project_slug": "web-harness",
                "ppt_preserved": False,
                "stages_timing_s": {"stage1_plan": 1.2, "stage2_motion": 3.4, "stage3_render": 2.1, "stage4_eval": 1.0, "stage5_heal": 0.0},
                "scene_count": 2,
                "archetypes": ["hero_statement", "stat_impact"],
                "vlm_generation_scores": {},
                "before_eval_status": "TECH_VERIFIED",
                "after_eval_status": "TECH_VERIFIED",
                "auto_heal_triggered": False,
                "auto_healed_scenes": [],
                "preserved_scenes": ["s01", "s02"],
                "resolved_issue_ids": [],
                "remaining_issue_ids": [],
                "total_duration_s": 7.7,
                "mp4_path": str(root / "projects" / "web-harness" / "output" / "web-harness.mp4"),
                "deliverable_status": "TECH_VERIFIED",
                "has_blocking_failure": False,
                "dimensions_summary": {},
                "eval_report": _sample_eval_report(),
            }

            def fake_run(project_dir, **kwargs):
                hist_path = Path(project_dir) / "work" / "harness_history.json"
                hist_path.parent.mkdir(parents=True, exist_ok=True)
                hist_entry = {k: v for k, v in fake_summary.items() if k != "eval_report"}
                hist_path.write_text(json.dumps([hist_entry], ensure_ascii=False), encoding="utf-8")
                return fake_summary

            # 1. Sync run returns 200 and updates harness-history & project detail
            with patch("factory.harness.run_production_harness", side_effect=fake_run):
                resp = client.post(
                    "/api/projects/web-harness/harness-run",
                    json={"brief": "重点对比", "sync": True},
                )
            self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
            data = resp.get_json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["deliverable_status"], "TECH_VERIFIED")
            self.assertEqual(len(data["project"]["harness_history"]), 1)

            r_hist = client.get("/api/projects/web-harness/harness-history")
            self.assertEqual(r_hist.status_code, 200)
            self.assertEqual(len(r_hist.get_json()["history"]), 1)

            # 2. Async run returns 202 and concurrent POST returns 409 busy guard
            started = threading.Event()
            release = threading.Event()

            def blocking_run(project_dir, **kwargs):
                started.set()
                release.wait(timeout=5.0)
                return fake_run(project_dir, **kwargs)

            with patch("factory.harness.run_production_harness", side_effect=blocking_run):
                r_async = client.post(
                    "/api/projects/web-harness/harness-run",
                    json={"brief": "异步全自动"},
                )
                self.assertEqual(r_async.status_code, 202, r_async.get_data(as_text=True))
                task = r_async.get_json()
                self.assertEqual(task["kind"], "harness_run")
                self.assertTrue(started.wait(timeout=3.0))

                # Active director task exposes harness_run
                detail_busy = client.get("/api/projects/web-harness").get_json()
                self.assertIsNotNone(detail_busy["active_director_task"])
                self.assertEqual(detail_busy["active_director_task"]["kind"], "harness_run")

                # Concurrent harness-run returns 409
                r_conflict = client.post("/api/projects/web-harness/harness-run", json={"brief": "重复点击"})
                self.assertEqual(r_conflict.status_code, 409)

                release.set()
                for _ in range(60):
                    st = client.get(f"/api/tasks/{task['id']}").get_json()
                    if st["status"] in ("succeeded", "failed"):
                        break
                    time.sleep(0.05)
                self.assertEqual(st["status"], "succeeded", st)

    def test_cli_harness_parser_and_execution(self) -> None:
        parser = cli.build_parser()
        args = parser.parse_args(
            [
                "harness",
                "projects/demo",
                "--brief",
                "聚焦核心对比",
                "--aspect",
                "3:4",
                "--theme",
                "editorial-motion",
                "--fps",
                "60",
                "--tts",
                "draft",
                "--reuse-plan",
                "--no-vlm",
                "--no-asr",
                "--max-heal",
                "2",
                "--include-clean",
                "--json",
            ]
        )
        self.assertEqual(args.command, "harness")
        self.assertEqual(args.aspect, "3:4")
        self.assertEqual(args.fps, 60)
        self.assertTrue(args.reuse_plan)
        self.assertTrue(args.no_vlm)
        self.assertTrue(args.no_asr)
        self.assertEqual(args.max_heal, 2)
        self.assertTrue(args.include_clean)
        self.assertTrue(args.json)

        ok_payload = {
            "ok": True,
            "project_slug": "demo",
            "ppt_preserved": False,
            "stages_timing_s": {"stage1_plan": 1.0, "stage2_motion": 2.0, "stage3_render": 3.0, "stage4_eval": 1.0, "stage5_heal": 0.5},
            "scene_count": 2,
            "archetypes": ["hero_statement", "stat_impact"],
            "auto_heal_triggered": True,
            "auto_healed_scenes": ["s02"],
            "preserved_scenes": ["s01"],
            "resolved_issue_ids": ["EV-01"],
            "remaining_issue_ids": [],
            "total_duration_s": 7.5,
            "mp4_path": "/tmp/demo.mp4",
            "deliverable_status": "TECH_VERIFIED",
            "has_blocking_failure": False,
            "dimensions_summary": {"visual_motion": {"label": "画面与动效表达", "score_1_to_5": 5, "status": "PASS"}},
        }
        buf = io.StringIO()
        with (
            patch("factory.harness.run_production_harness", return_value=ok_payload) as mock_run,
            redirect_stdout(buf),
        ):
            rc = cli.main(["harness", "projects/demo", "--no-vlm", "--no-asr", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["deliverable_status"], "TECH_VERIFIED")
        _, kwargs = mock_run.call_args
        self.assertFalse(kwargs["enable_vlm_review"])
        self.assertFalse(kwargs["enable_eval_vlm"])
        self.assertFalse(kwargs["enable_eval_asr"])
        self.assertTrue(kwargs["skip_clean"])

        blocked_payload = {**ok_payload, "ok": False, "has_blocking_failure": True, "deliverable_status": "REJECTED"}
        buf2 = io.StringIO()
        with (
            patch("factory.harness.run_production_harness", return_value=blocked_payload),
            redirect_stdout(buf2),
        ):
            rc2 = cli.main(["harness", "projects/demo"])
        self.assertEqual(rc2, 1)
        self.assertIn("[HARNESS]", buf2.getvalue())

    def test_ui_anchors_and_js_syntax(self) -> None:
        html = (ROOT_DIR / "factory" / "web" / "static" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT_DIR / "factory" / "web" / "static" / "app.js").read_text(encoding="utf-8")

        self.assertIn('id="btn-harness-autopilot"', html)
        self.assertIn("⚡ Harness 全自动制片", html)
        self.assertIn('id="eval-last-repair-summary"', html)

        # Ensure #btn-harness-autopilot sits inside #ingest-card-unified (not #ingest-card-ppt)
        ppt_idx = html.index('id="ingest-card-ppt"')
        uni_idx = html.index('id="ingest-card-unified"')
        btn_idx = html.index('id="btn-harness-autopilot"')
        self.assertGreater(uni_idx, ppt_idx)
        self.assertGreater(btn_idx, uni_idx)

        self.assertIn('btn-harness-autopilot', app_js)
        self.assertIn('/harness-run', app_js)
        self.assertIn('eval-last-repair-summary', app_js)

        chk = subprocess.run(
            ["node", "--check", str(ROOT_DIR / "factory" / "web" / "static" / "app.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(chk.returncode, 0, chk.stderr)


if __name__ == "__main__":
    unittest.main()
