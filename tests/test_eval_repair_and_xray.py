from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from factory.config import FactoryConfig
from factory.eval_repair import PROTECTED_PPT_REASON, load_repair_history, repair_eval_issues
from factory.motion_coder import (
    _build_motion_designer_prompt,
    analyze_xray_telemetry_detailed,
    build_estimated_scene_timeline,
    generate_motion_code_for_scene,
    verify_motion_code_in_browser,
)
from factory.renderer import render_all_scenes
from factory.schema import (
    Beat,
    BeatTiming,
    BulletItem,
    Scene,
    SceneTimeline,
    ScriptMeta,
    SpokenLine,
    SubtitleCue,
    TimelineManifest,
    VideoScript,
    load_script,
    save_script,
)

ROOT = Path(__file__).resolve().parent.parent


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_silence_wav(path: Path, nframes: int, sample_rate: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * nframes)


def _make_two_scene_project(root: Path, *, fps: int = 30) -> tuple[VideoScript, TimelineManifest, Path]:
    pdir = root / "demo-repair"
    (pdir / "work" / "scenes_audio").mkdir(parents=True, exist_ok=True)
    (pdir / "output").mkdir(parents=True, exist_ok=True)

    frames_per_scene = fps * 2  # 2s per scene
    samples_per_scene = 24000 * 2
    _write_silence_wav(pdir / "work" / "scenes_audio" / "s01.wav", samples_per_scene)
    _write_silence_wav(pdir / "work" / "scenes_audio" / "s02.wav", samples_per_scene)

    script = VideoScript(
        meta=ScriptMeta(title="局部修复测试", aspect_ratio="3:4", fps=fps, theme="editorial-motion"),
        scenes=[
            Scene(
                id="s01",
                template="bullets",
                title="第一幕：保持缓存",
                items=[
                    BulletItem(title="要点一", detail="保持不变"),
                    BulletItem(title="要点二", detail="保持不变"),
                ],
                beats=[
                    Beat(id="b1", reveal_index=0, lines=[SpokenLine(text="第一幕第一句保持不变")]),
                    Beat(id="b2", reveal_index=1, lines=[SpokenLine(text="第一幕第二句保持不变")]),
                ],
            ),
            Scene(
                id="s02",
                template="bullets",
                title="第二幕：覆盖不全待修",
                items=[
                    BulletItem(title="条目A", detail="第一项"),
                    BulletItem(title="条目B", detail="第二项"),
                    BulletItem(title="条目C", detail="第三项未展示"),
                ],
                beats=[
                    Beat(id="b1", reveal_index=0, lines=[SpokenLine(text="第二幕第一句原封不动")]),
                    Beat(id="b2", reveal_index=0, lines=[SpokenLine(text="第二幕第二句原封不动")]),
                ],
            ),
        ],
    )
    save_script(script, pdir / "script.yaml")

    manifest = TimelineManifest(
        fps=fps,
        width=1080,
        height=1440,
        total_samples=samples_per_scene * 2,
        total_duration_ms=4000,
        total_frames=frames_per_scene * 2,
        scenes=[
            SceneTimeline(
                scene_id="s01",
                scene_index=0,
                start_sample=0,
                end_sample=samples_per_scene,
                start_ms=0,
                end_ms=2000,
                duration_ms=2000,
                frame_count=frames_per_scene,
                audio_path="work/scenes_audio/s01.wav",
                beats=[
                    BeatTiming(beat_id="b1", beat_index=0, reveal_index=0, local_start_ms=100, local_end_ms=950, anim_end_ms=500),
                    BeatTiming(beat_id="b2", beat_index=1, reveal_index=1, local_start_ms=1000, local_end_ms=1900, anim_end_ms=1450),
                ],
                subtitles=[
                    SubtitleCue(index=1, text="第一幕第一句保持不变", global_start_ms=100, global_end_ms=950, local_start_ms=100, local_end_ms=950),
                    SubtitleCue(index=2, text="第一幕第二句保持不变", global_start_ms=1000, global_end_ms=1900, local_start_ms=1000, local_end_ms=1900),
                ],
            ),
            SceneTimeline(
                scene_id="s02",
                scene_index=1,
                start_sample=samples_per_scene,
                end_sample=samples_per_scene * 2,
                start_ms=2000,
                end_ms=4000,
                duration_ms=2000,
                frame_count=frames_per_scene,
                audio_path="work/scenes_audio/s02.wav",
                beats=[
                    BeatTiming(beat_id="b1", beat_index=0, reveal_index=0, local_start_ms=100, local_end_ms=950, anim_end_ms=500),
                    BeatTiming(beat_id="b2", beat_index=1, reveal_index=0, local_start_ms=1000, local_end_ms=1900, anim_end_ms=1450),
                ],
                subtitles=[
                    SubtitleCue(index=3, text="第二幕第一句原封不动", global_start_ms=2100, global_end_ms=2950, local_start_ms=100, local_end_ms=950),
                    SubtitleCue(index=4, text="第二幕第二句原封不动", global_start_ms=3000, global_end_ms=3900, local_start_ms=1000, local_end_ms=1900),
                ],
            ),
        ],
    )
    (pdir / "work" / "timeline.json").write_text(
        json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    srt_path = pdir / "output" / f"{pdir.name}.srt"
    srt_path.write_text(
        "1\n00:00:00,100 --> 00:00:00,950\n第一幕第一句保持不变\n\n"
        "2\n00:00:01,000 --> 00:00:01,900\n第一幕第二句保持不变\n\n"
        "3\n00:00:02,100 --> 00:00:02,950\n第二幕第一句原封不动\n\n"
        "4\n00:00:03,000 --> 00:00:03,900\n第二幕第二句原封不动\n",
        encoding="utf-8",
    )
    (pdir / "output" / f"{pdir.name}.mp4").write_bytes(b"fake-mp4-v1")
    return script, manifest, pdir


class TestMultiTimepointXRayAndAntiFalsePass(unittest.TestCase):
    def test_motion_engine_js_syntax_check(self):
        res = subprocess.run(
            ["node", "--check", str(ROOT / "stage" / "motion_engine.js")],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

    def test_mid_scene_text_overlap_and_wall_occlusion_caught_even_when_late_frame_clean(self):
        # Scene where late frame (t >= 75%) is completely clean,
        # while mid-scene has BOTH a text-vs-text collision AND an A2-03 style wall overlapping "分钟"!
        mid_collision_code = """
M.headline("阿姆达尔定律：", "审批门不能压住单位");
const b0 = M.beat(0).start, b1 = M.beat(1).start;
const p0 = M.clamp(M.spring(M.t - b0, "liquid"), 0, 1);
const p1 = M.clamp(M.spring(M.t - b1, "bouncy"), 0, 1);

// Container card holding its own text (must NOT false-positive!)
M.boxNode(M.cx, M.safeTop + 170, 420, 140, { icon: "server", title: "并行计算池", sub: "容器文字零误报", accent: M.C.slate, alpha: p0 });

if (M.p < 0.72) {
  // Mid-scene transient text-vs-text overlap
  M.pill(M.cx, M.cy - 40, "临时旧数值100", { alpha: 1 });
  M.pill(M.cx + 4, M.cy - 36, "临时新数值70", { alpha: 1 });
  // A2-03 style: orange approval wall overlapping "分钟"
  M.text("分钟", 520, 820, { size: 42, weight: 800, color: M.C.ink, align: "center", alpha: 1 });
  M.wall(470, 770, 120, 110, "审批门", 1);
} else {
  // Late frame completely clean!
  M.pill(M.cx, M.cy + 120 * p1, "最终耗时 55 分钟", { bg: M.C.green, alpha: p1 });
  M.callout(M.safeBottom - 54, "串行审批门决定理论上限", { alpha: p1 });
}
""".strip()

        sc = Scene(
            id="s02",
            template="code_motion",
            title="审批门与分钟单位",
            motion_tone="light",
            motion_code=mid_collision_code,
            beats=[
                Beat(id="b1", lines=[SpokenLine(text="公式已经变成六十除以四加四十。")]),
                Beat(id="b2", lines=[SpokenLine(text="最终总耗时是五十五分钟。")]),
            ],
        )
        tl = build_estimated_scene_timeline(sc, fps=60)
        ver = verify_motion_code_in_browser(
            sc.model_dump(),
            tl,
            stage_dir=ROOT / "stage",
            width=1080,
            height=1440,
            aspect_ratio="3:4",
            theme="editorial-motion",
            strict_xray=True,
        )
        self.assertFalse(ver["ok"], ver)
        self.assertEqual(ver["verification_status"], "FAIL")

        crit = ver["critical_findings"]
        kinds = {f["kind"] for f in crit}
        self.assertIn("text_overlap", kinds, crit)
        self.assertIn("shape_text_occlusion", kinds, crit)

        # Verify normalized bbox_xywh & non-late t_ms are recorded
        for f in crit:
            if f["kind"] in ("text_overlap", "shape_text_occlusion"):
                bbox = f["bbox_xywh"]
                self.assertIsInstance(bbox, list)
                self.assertEqual(len(bbox), 4)
                self.assertTrue(all(0.0 <= v <= 1.0 for v in bbox), bbox)
                self.assertGreater(bbox[2], 0.0)
                self.assertGreater(bbox[3], 0.0)
                self.assertLess(f["t_ms"], tl["duration_ms"] * 0.75)

        # Confirm boxNode container does NOT trigger shape_text_occlusion or false-positive critical findings
        clean_container_code = """
M.headline("零误报测试：", "容器组件安全");
const p0 = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);
const p1 = M.clamp(M.spring(M.t - M.beat(1).start, "bouncy"), 0, 1);
M.boxNode(M.cx, M.safeTop + 190, 440, 150, { icon: "chip", title: "并行核心", sub: "内部文字不误报", accent: M.C.slate, alpha: p0 });
if (p1 > 0.05) {
  M.docCard(M.safeLeft, M.cy + 10, M.safeRight - M.safeLeft, 300, { header: "规范文档", quote: "容器与内部文本正常嵌套", summary: "通过 X-Ray 零误报", alpha: p1 });
}
""".strip()
        sc_clean = sc.model_copy(update={"motion_code": clean_container_code})
        ver_clean = verify_motion_code_in_browser(
            sc_clean.model_dump(),
            tl,
            stage_dir=ROOT / "stage",
            width=1080,
            height=1440,
            aspect_ratio="3:4",
            theme="editorial-motion",
            strict_xray=True,
        )
        self.assertTrue(ver_clean["ok"], ver_clean)
        self.assertEqual(ver_clean["critical_findings"], [])

    def test_generate_motion_code_never_relaxes_persistent_critical_collision_and_marks_unverified(self):
        cfg = FactoryConfig.from_root(ROOT)
        sc = Scene(
            id="s01",
            template="code_motion",
            title="持续碰撞不可放行",
            beats=[
                Beat(id="b1", lines=[SpokenLine(text="第一拍口播")]),
                Beat(id="b2", lines=[SpokenLine(text="第二拍口播")]),
            ],
        )
        # Persistent A2-03 wall-over-text occlusion on every attempt
        persistent_bad_code = """
M.headline("测试：", "审批门持续压字");
const p = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);
M.icon("server", M.cx, M.safeTop + 140, 64 * Math.max(0.2, p), M.C.slate);
M.text("分钟", 540, 760, { size: 44, weight: 800, align: "center", alpha: 1 });
M.wall(480, 710, 140, 110, "审批门", 1);
M.callout(M.safeBottom - 54, "底部结论", { alpha: Math.max(0.2, p) });
""".strip()
        reply = json.dumps({"motion_concept": "测试", "motion_tone": "light", "motion_code": persistent_bad_code})
        with patch("factory.motion_coder._call_llm_text", return_value=reply):
            res = generate_motion_code_for_scene(
                sc,
                config=cfg,
                aspect_ratio="3:4",
                theme="editorial-motion",
                max_repairs=1,
                verify_in_browser=True,
            )
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verification_status"], "FAIL")
        self.assertEqual(res["attempts"], 2)
        self.assertTrue(any(f["kind"] == "shape_text_occlusion" for f in res["critical_findings"]), res)

        # When verify_in_browser=False, MUST return verification_status="UNVERIFIED"
        with patch("factory.motion_coder._call_llm_text", return_value=reply):
            unver = generate_motion_code_for_scene(
                sc,
                config=cfg,
                aspect_ratio="3:4",
                theme="editorial-motion",
                max_repairs=0,
                verify_in_browser=False,
            )
        self.assertEqual(unver["verification_status"], "UNVERIFIED")

    def test_repair_issues_prompt_injection(self):
        sc = Scene(
            id="s02",
            template="code_motion",
            title="公式与审批门",
            motion_code="M.headline('旧代码');",
            beats=[
                Beat(id="b1", lines=[SpokenLine(text="六十除以二加四十等于七十分钟。")]),
                Beat(id="b2", lines=[SpokenLine(text="审批门卡住了五十五分钟。")]),
            ],
        )
        tl = build_estimated_scene_timeline(sc, fps=60)
        tl["start_ms"] = 10000
        prompt = _build_motion_designer_prompt(
            sc,
            tl,
            aspect_ratio="3:4",
            theme="editorial-motion",
            repair_issues=[
                {
                    "id": "A2-03",
                    "time_start_s": 13.0,
                    "time_end_s": 14.0,
                    "bbox_xywh": [0.44, 0.40, 0.10, 0.11],
                    "evidence": "橙色审批门与分钟单位发生视觉交叠",
                    "action": "将数字/单位置于独立层，避免移动几何体越入文字安全区域",
                }
            ],
        )
        self.assertIn("A2-03", prompt)
        self.assertIn("[0.44, 0.4, 0.1, 0.11]", prompt)
        self.assertIn("橙色审批门与分钟单位发生视觉交叠", prompt)
        self.assertIn("将数字/单位置于独立层", prompt)
        self.assertIn("M.headline('旧代码');", prompt)

    def test_analyze_xray_detailed_separates_critical_and_minor(self):
        tel = {
            "width": 1080,
            "height": 1440,
            "usedHeadline": False,
            "drawCount": 2,
            "textBoxes": [
                {"kind": "text", "label": "分钟", "x1": 480, "y1": 580, "x2": 580, "y2": 630},
            ],
            "shapeBoxes": [
                {"kind": "wall", "label": "审批门", "x1": 470, "y1": 560, "x2": 560, "y2": 660},
            ],
            "decorBoxes": [],
            "outOfBounds": [],
        }
        detail = analyze_xray_telemetry_detailed(tel, t_ms=20000)
        self.assertEqual([f["kind"] for f in detail["critical_findings"]], ["shape_text_occlusion"])
        self.assertEqual({f["kind"] for f in detail["minor_findings"]}, {"missing_headline", "low_draw_count"})
        self.assertEqual(detail["critical_findings"][0]["t_ms"], 20000.0)


class TestLocalizedRepairLoop(unittest.TestCase):
    def test_protects_ppt_slide_deck_and_hands_off_to_human(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "ppt-proj"
            (pdir / "output").mkdir(parents=True)
            (pdir / "work").mkdir(parents=True)
            Image.new("RGB", (128, 72), "white").save(pdir / "slide1.png")

            script = VideoScript(
                meta=ScriptMeta(title="原PPT课程", aspect_ratio="16:9", fps=30, theme="tech-dark"),
                scenes=[
                    Scene(
                        id="slide_01",
                        template="slide_deck",
                        slide_image="slide1.png",
                        beats=[Beat(id="b1", lines=[SpokenLine(text="这是受保护的原PPT口播")])],
                    )
                ],
            )
            save_script(script, pdir / "script.yaml")
            orig_yaml = (pdir / "script.yaml").read_text(encoding="utf-8")

            fake_report = {
                "report_freshness": "current",
                "deliverable_status": "REVIEW_REQUIRED",
                "artifact_sha256": "abc123",
                "has_blocking_failure": False,
                "issues": [
                    {
                        "id": "EV-01",
                        "scene_id": "slide_01",
                        "time_start_s": 1.0,
                        "time_end_s": 3.0,
                        "severity": "review",
                        "dimension": "visual_motion",
                        "check_id": "visual_motion_4fps",
                        "evidence": "低动效候选",
                        "action": "人工核查",
                        "repairable": True,
                        "status": "open",
                    }
                ],
            }
            fake_ve = types.SimpleNamespace(
                load_eval_report=MagicMock(return_value=fake_report),
                evaluate_project=MagicMock(return_value=fake_report),
                verify_issue_window=MagicMock(),
            )
            cfg = FactoryConfig.from_root(ROOT)
            with patch("factory.eval_repair._get_video_eval", return_value=fake_ve):
                res = repair_eval_issues(pdir, config=cfg, allow_llm=False)

            self.assertEqual(res["rounds_run"], 0)
            self.assertTrue(res["handoff_to_human"])
            self.assertEqual(res["repaired_scenes"], [])
            self.assertEqual(len(res["skipped_protected_scenes"]), 1)
            self.assertEqual(res["skipped_protected_scenes"][0]["scene_id"], "slide_01")
            self.assertEqual(res["skipped_protected_scenes"][0]["reason"], PROTECTED_PPT_REASON)
            # Original PPT script must remain byte-for-byte untouched
            self.assertEqual((pdir / "script.yaml").read_text(encoding="utf-8"), orig_yaml)
            self.assertEqual(len(load_repair_history(pdir)), 1)

    def test_incremental_repair_preserves_untouched_slice_cache_and_audio_hashes_and_caps_rounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage_dir = root / "stage"
            stage_dir.mkdir()
            (stage_dir / "index.html").write_text("<!doctype html>")

            script, manifest, pdir = _make_two_scene_project(root, fps=30)
            cfg = FactoryConfig.from_root(root)

            # Seed initial cached slices via render_all_scenes so s01 & s02 are cached on disk
            def fake_render_slice(**kwargs):
                kwargs["out_mp4"].write_bytes(b"slice-" + kwargs["scene_tl"].scene_id.encode() + b"x" * 1024)
                return {
                    "ok": True,
                    "overflow_px": 0,
                    "subtitle_overlap": False,
                    "issues": [],
                    "sampled_audit_frames": [10, 33, 52],
                    "motion_xray_snapshots": [],
                }

            class _StubPage:
                def goto(self, *a, **kw):
                    pass

                def evaluate(self, *a, **kw):
                    return None

            class _StubBrowser:
                def new_page(self, **kw):
                    return _StubPage()

                def close(self):
                    pass

            class _StubPW:
                def __enter__(self):
                    self.chromium = self
                    return self

                def __exit__(self, *a):
                    pass

                def launch(self, **kw):
                    return _StubBrowser()

            with (
                patch("factory.renderer.sync_playwright", _StubPW),
                patch("factory.renderer.supports_videotoolbox", return_value=False),
                patch("factory.renderer._render_single_scene_slice", side_effect=fake_render_slice),
                patch("factory.renderer._cached_slice_valid", side_effect=lambda p, *_: p.is_file()),
            ):
                render_all_scenes(script, manifest, pdir, stage_dir, include_clean=False)

            # Verify last_render_stats.json was written by renderer
            init_stats = json.loads((pdir / "work" / "last_render_stats.json").read_text(encoding="utf-8"))
            self.assertEqual(init_stats["rerendered_scenes"], ["s01", "s02"])
            self.assertEqual(init_stats["preserved_scenes"], [])

            s01_wav_sha = _sha256_file(pdir / "work" / "scenes_audio" / "s01.wav")
            s02_wav_sha = _sha256_file(pdir / "work" / "scenes_audio" / "s02.wav")

            before_report = {
                "report_freshness": "current",
                "deliverable_status": "REJECTED",
                "artifact_sha256": "sha_before",
                "has_blocking_failure": True,
                "issues": [
                    {
                        "id": "COV-01",
                        "scene_id": "s02",
                        "time_start_s": 2.5,
                        "time_end_s": 3.5,
                        "bbox_xywh": None,
                        "severity": "blocker",
                        "dimension": "visual_motion",
                        "check_id": "content_coverage",
                        "evidence": "s02: 内容覆盖不全（hidden_indices=[1, 2]）",
                        "action": "补全 reveal_index 覆盖所有条目",
                        "repairable": True,
                        "status": "open",
                    }
                ],
            }
            after_report = {
                "report_freshness": "current",
                "deliverable_status": "REVIEW_REQUIRED",
                "artifact_sha256": "sha_after",
                "has_blocking_failure": False,
                "issues": [],
            }
            fake_ve = types.SimpleNamespace(
                load_eval_report=MagicMock(return_value=before_report),
                evaluate_project=MagicMock(return_value=after_report),
                verify_issue_window=MagicMock(return_value={"frames": ["f1.png"]}),
            )

            with (
                patch("factory.eval_repair._get_video_eval", return_value=fake_ve),
                patch("factory.eval_repair.build_timeline_and_srt", side_effect=AssertionError("Must NOT call TTS / rebuild timeline")),
                patch("factory.eval_repair.assemble_final_videos", return_value={"burned_mp4": pdir / "output" / f"{pdir.name}.mp4"}),
                patch("factory.eval_repair.run_qa_checks", return_value={"passed": True}),
                patch("factory.renderer.sync_playwright", _StubPW),
                patch("factory.renderer.supports_videotoolbox", return_value=False),
                patch("factory.renderer._render_single_scene_slice", side_effect=fake_render_slice),
                patch("factory.renderer._cached_slice_valid", side_effect=lambda p, *_: p.is_file()),
            ):
                result = repair_eval_issues(
                    pdir,
                    config=cfg,
                    max_rounds=5,  # must be hard-capped to 2!
                    skip_clean=True,
                    allow_llm=False,
                )

            self.assertEqual(result["max_rounds"], 2)
            self.assertEqual(result["rounds_run"], 1)
            self.assertTrue(result["ok"], result)
            self.assertFalse(result["handoff_to_human"])
            self.assertEqual(result["repaired_scenes"], ["s02"])
            # CRITICAL: s01 preserved via cache, ONLY s02 re-rendered!
            self.assertEqual(result["preserved_scenes"], ["s01"])
            self.assertEqual(result["rerendered_scenes"], ["s02"])
            self.assertEqual(result["resolved_issue_ids"], ["COV-01"])
            self.assertEqual(result["remaining_issue_ids"], [])
            self.assertEqual(result["before_status"], "REJECTED")
            self.assertEqual(result["after_status"], "REVIEW_REQUIRED")

            # Audio WAVs must be untouched (zero TTS)
            self.assertEqual(_sha256_file(pdir / "work" / "scenes_audio" / "s01.wav"), s01_wav_sha)
            self.assertEqual(_sha256_file(pdir / "work" / "scenes_audio" / "s02.wav"), s02_wav_sha)

            # Script backup created, s02 reveal_index fixed to cover all 3 items, spoken lines untouched
            self.assertTrue((pdir / "work" / "script_backup.yaml").is_file())
            updated = load_script(pdir / "script.yaml")
            self.assertEqual(updated.scenes[1].beats[-1].reveal_index, 2)
            self.assertEqual(updated.scenes[1].beats[0].lines[0].text, "第二幕第一句原封不动")
            self.assertEqual(updated.scenes[1].beats[1].lines[0].text, "第二幕第二句原封不动")

            # Independent re-eval & dense window verification called
            fake_ve.evaluate_project.assert_called_once()
            fake_ve.verify_issue_window.assert_called_once()
            self.assertEqual(len(load_repair_history(pdir)), 1)

    def test_max_rounds_hard_capped_at_2_and_hands_off_when_issue_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage_dir = root / "stage"
            stage_dir.mkdir()
            (stage_dir / "index.html").write_text("<!doctype html>")
            script, manifest, pdir = _make_two_scene_project(root, fps=30)
            script.scenes[1].template = "code_motion"
            script.scenes[1].motion_code = "M.headline('v0');"
            save_script(script, pdir / "script.yaml")
            cfg = FactoryConfig.from_root(root)

            persistent_issue = {
                "id": "A2-03",
                "scene_id": "s02",
                "time_start_s": 2.5,
                "time_end_s": 3.0,
                "bbox_xywh": [0.44, 0.40, 0.10, 0.11],
                "severity": "blocker",
                "dimension": "visual_motion",
                "check_id": "xray_dynamic_collision",
                "evidence": "审批门压字",
                "action": "分离层级",
                "repairable": True,
                "status": "open",
            }
            still_bad_report = {
                "report_freshness": "current",
                "deliverable_status": "REJECTED",
                "artifact_sha256": "sha_still_bad",
                "has_blocking_failure": True,
                "issues": [persistent_issue],
            }
            fake_ve = types.SimpleNamespace(
                load_eval_report=MagicMock(return_value=still_bad_report),
                evaluate_project=MagicMock(return_value=still_bad_report),
                verify_issue_window=MagicMock(return_value={"frames": []}),
            )

            gen_counter = {"n": 0}

            def fake_gen(*args, **kwargs):
                gen_counter["n"] += 1
                return {
                    "ok": True,
                    "motion_code": f"M.headline('v{gen_counter['n']}');",
                    "motion_concept": "尝试修复",
                    "motion_tone": "light",
                }

            with (
                patch("factory.eval_repair._get_video_eval", return_value=fake_ve),
                patch("factory.eval_repair.generate_motion_code_for_scene", side_effect=fake_gen),
                patch("factory.eval_repair.render_all_scenes", return_value={"burned": [pdir / "a.mp4", pdir / "b.mp4"], "clean": []}),
                patch("factory.eval_repair.assemble_final_videos", return_value={"burned_mp4": pdir / "output" / f"{pdir.name}.mp4"}),
                patch("factory.eval_repair.run_qa_checks", return_value={"passed": True}),
            ):
                res = repair_eval_issues(pdir, config=cfg, max_rounds=9, allow_llm=True)

            self.assertEqual(res["max_rounds"], 2)
            self.assertEqual(res["rounds_run"], 2)
            self.assertFalse(res["ok"])
            self.assertTrue(res["handoff_to_human"])
            self.assertEqual(res["remaining_issue_ids"], ["A2-03"])
            self.assertEqual(gen_counter["n"], 2)

    def test_end_to_end_real_render_video_eval_and_localized_repair(self):
        """Real Chromium render + FFmpeg assembly + real video_eval + localized cache-preserving repair."""
        import array
        import math
        from factory.assembler import assemble_final_videos
        from factory.video_eval import evaluate_project

        def _write_voiced_wav(path: Path, nframes: int, base_hz: float) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            samples = array.array(
                "h",
                (
                    int(9000 * math.sin(2.0 * math.pi * (base_hz + 60.0 * math.sin(i / 2400.0)) * i / 24000.0))
                    for i in range(nframes)
                ),
            )
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(samples.tobytes())

        clean_s01_code = """
M.headline("基准幕：", "始终保持缓存");
const p0 = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);
M.boxNode(M.cx, M.cy - 40, 440, 150, { icon: "server", title: "稳定模块", sub: "无需重渲", accent: M.C.slate, alpha: p0 });
M.callout(M.safeBottom - 54, "第一幕画面正常", { alpha: Math.max(0.2, p0) });
""".strip()

        buggy_s02_code = """
M.headline("审批门测试：", "中段遮挡分钟单位");
const p0 = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);
const p1 = M.clamp(M.spring(M.t - M.beat(1).start, "bouncy"), 0, 1);
M.boxNode(M.cx, M.safeTop + 170, 420, 130, { icon: "chip", title: "并行池", sub: "四核并行", accent: M.C.slate, alpha: p0 });
if (M.p < 0.72) {
  M.text("分钟", 520, 820, { size: 42, weight: 800, color: M.C.ink, align: "center", alpha: 1 });
  M.wall(470, 770, 120, 110, "审批门", 1);
} else {
  M.pill(M.cx, M.cy + 140 * p1, "最终耗时 55 分钟", { bg: M.C.green, alpha: p1 });
}
""".strip()

        fixed_s02_code = """
M.headline("审批门修复：", "独立分层零遮挡");
const p0 = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);
const p1 = M.clamp(M.spring(M.t - M.beat(1).start, "bouncy"), 0, 1);
M.boxNode(M.cx, M.safeTop + 170, 420, 130, { icon: "chip", title: "并行池", sub: "四核并行", accent: M.C.slate, alpha: p0 });
M.wall(M.safeLeft + 20, M.cy - 20, 260, 110, "审批门", Math.max(0.25, p0));
M.text("55 分钟", M.safeRight - 140, M.cy + 35, { size: 46, weight: 900, color: M.C.accent, align: "center", num: true, alpha: Math.max(0.25, p1) });
M.callout(M.safeBottom - 54, "数字与审批门独立分层", { alpha: Math.max(0.2, p1) });
""".strip()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "e2e-repair"
            (pdir / "work" / "scenes_audio").mkdir(parents=True)
            (pdir / "output").mkdir(parents=True)

            fps = 24
            dur_s = 1
            nframes = 24000 * dur_s
            _write_voiced_wav(pdir / "work" / "scenes_audio" / "s01.wav", nframes, 260.0)
            _write_voiced_wav(pdir / "work" / "scenes_audio" / "s02.wav", nframes, 340.0)

            script = VideoScript(
                meta=ScriptMeta(title="端到端局部修复", aspect_ratio="3:4", fps=fps, theme="editorial-motion"),
                scenes=[
                    Scene(
                        id="s01",
                        template="code_motion",
                        title="基准幕",
                        motion_tone="light",
                        motion_code=clean_s01_code,
                        beats=[Beat(id="b1", lines=[SpokenLine(text="第一幕保持不变")])],
                    ),
                    Scene(
                        id="s02",
                        template="code_motion",
                        title="审批门遮挡测试",
                        motion_tone="light",
                        motion_code=buggy_s02_code,
                        beats=[
                            Beat(id="b1", lines=[SpokenLine(text="审批门先出现")]),
                            Beat(id="b2", lines=[SpokenLine(text="最终五十五分钟")]),
                        ],
                    ),
                ],
            )
            save_script(script, pdir / "script.yaml")

            manifest = TimelineManifest(
                fps=fps,
                width=1080,
                height=1440,
                total_samples=nframes * 2,
                total_duration_ms=2000,
                total_frames=fps * 2,
                scenes=[
                    SceneTimeline(
                        scene_id="s01",
                        scene_index=0,
                        start_sample=0,
                        end_sample=nframes,
                        start_ms=0,
                        end_ms=1000,
                        duration_ms=1000,
                        frame_count=fps,
                        audio_path="work/scenes_audio/s01.wav",
                        beats=[BeatTiming(beat_id="b1", beat_index=0, local_start_ms=80, local_end_ms=920, anim_end_ms=420)],
                        subtitles=[
                            SubtitleCue(index=1, text="第一幕保持不变", global_start_ms=80, global_end_ms=920, local_start_ms=80, local_end_ms=920)
                        ],
                    ),
                    SceneTimeline(
                        scene_id="s02",
                        scene_index=1,
                        start_sample=nframes,
                        end_sample=nframes * 2,
                        start_ms=1000,
                        end_ms=2000,
                        duration_ms=1000,
                        frame_count=fps,
                        audio_path="work/scenes_audio/s02.wav",
                        beats=[
                            BeatTiming(beat_id="b1", beat_index=0, local_start_ms=80, local_end_ms=480, anim_end_ms=320),
                            BeatTiming(beat_id="b2", beat_index=1, local_start_ms=520, local_end_ms=920, anim_end_ms=780),
                        ],
                        subtitles=[
                            SubtitleCue(index=2, text="审批门先出现", global_start_ms=1080, global_end_ms=1480, local_start_ms=80, local_end_ms=480),
                            SubtitleCue(index=3, text="最终五十五分钟", global_start_ms=1520, global_end_ms=1920, local_start_ms=520, local_end_ms=920),
                        ],
                    ),
                ],
            )
            (pdir / "work" / "timeline.json").write_text(
                json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            srt_path = pdir / "output" / f"{pdir.name}.srt"
            srt_path.write_text(
                "1\n00:00:00,080 --> 00:00:00,920\n第一幕保持不变\n\n"
                "2\n00:00:01,080 --> 00:00:01,480\n审批门先出现\n\n"
                "3\n00:00:01,520 --> 00:00:01,920\n最终五十五分钟\n",
                encoding="utf-8",
            )

            cfg = FactoryConfig.from_root(ROOT)
            slices = render_all_scenes(script, manifest, pdir, ROOT / "stage", include_clean=False)
            assemble_final_videos(manifest, pdir, slices, srt_path)

            # Confirm renderer wrote multi-timepoint X-Ray snapshots & render stats
            audits = json.loads((pdir / "work" / "layout_audit.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(audits["s02"]["motion_xray_snapshots"]), 3)
            self.assertGreaterEqual(len(audits["s02"]["sampled_audit_frames"]), 3)

            # Real independent video_eval MUST catch s02 mid-scene wall-over-text blocker!
            before_eval = evaluate_project(pdir, config=cfg, use_vlm=False, write_report=True)
            self.assertEqual(before_eval["deliverable_status"], "REJECTED", before_eval)
            self.assertTrue(before_eval["has_blocking_failure"])
            xray_issues = [i for i in before_eval["issues"] if i.get("check_id") == "xray_dynamic_collision" and i.get("scene_id") == "s02"]
            self.assertTrue(xray_issues, before_eval["issues"])
            self.assertIsInstance(xray_issues[0].get("bbox_xywh"), list)

            s01_wav_sha = _sha256_file(pdir / "work" / "scenes_audio" / "s01.wav")
            s02_wav_sha = _sha256_file(pdir / "work" / "scenes_audio" / "s02.wav")

            # Run real localized repair loop (mocking ONLY LLM text call to return fixed code)
            fixed_reply = json.dumps({"motion_concept": "独立分层修复", "motion_tone": "light", "motion_code": fixed_s02_code})
            with patch("factory.motion_coder._call_llm_text", return_value=fixed_reply):
                rep = repair_eval_issues(
                    pdir,
                    config=cfg,
                    issue_ids=[xray_issues[0]["id"]],
                    max_rounds=2,
                    skip_clean=True,
                    allow_llm=True,
                )

            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["rounds_run"], 1)
            self.assertEqual(rep["repaired_scenes"], ["s02"])
            self.assertEqual(rep["preserved_scenes"], ["s01"])
            self.assertEqual(rep["rerendered_scenes"], ["s02"])
            self.assertEqual(rep["resolved_issue_ids"], [xray_issues[0]["id"]])
            self.assertEqual(rep["remaining_issue_ids"], [])
            self.assertEqual(rep["before_status"], "REJECTED")
            self.assertEqual(rep["after_status"], "REVIEW_REQUIRED")
            self.assertNotEqual(rep["before_artifact_sha256"], rep["after_artifact_sha256"])
            self.assertEqual(_sha256_file(pdir / "work" / "scenes_audio" / "s01.wav"), s01_wav_sha)
            self.assertEqual(_sha256_file(pdir / "work" / "scenes_audio" / "s02.wav"), s02_wav_sha)
            self.assertFalse(rep["handoff_to_human"])

    def test_issue_still_present_ignores_shifted_sequential_ids_across_scenes(self):
        from factory.eval_repair import _issue_still_present

        orig = {
            "id": "EV-05",
            "scene_id": "s02",
            "check_id": "visual_motion_4fps",
            "dimension": "visual_motion",
            "time_start_s": 13.5,
        }
        shifted_on_other_scene = [
            {
                "id": "EV-05",
                "scene_id": "s03",
                "check_id": "visual_motion_4fps",
                "dimension": "visual_motion",
                "time_start_s": 28.0,
            }
        ]
        self.assertFalse(_issue_still_present(orig, shifted_on_other_scene))
        same_scene_same_window = [
            {
                "id": "EV-01",
                "scene_id": "s02",
                "check_id": "visual_motion_4fps",
                "dimension": "visual_motion",
                "time_start_s": 14.0,
            }
        ]
        self.assertTrue(_issue_still_present(orig, same_scene_same_window))


if __name__ == "__main__":
    unittest.main()
