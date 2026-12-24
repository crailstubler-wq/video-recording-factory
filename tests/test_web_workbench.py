import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import fitz
from PIL import Image
from playwright.sync_api import sync_playwright
from pptx import Presentation
from werkzeug.serving import make_server

from factory.web.jobs import BuildJobManager
from factory.web.server import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _link_stage(tmp_root: Path) -> None:
    shutil.copytree(REPO_ROOT / "stage", tmp_root / "stage")


def _make_wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(b"\x01\x10" * 2400)
    return buf.getvalue()


class TestWebWorkbench(unittest.TestCase):
    def setUp(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_", "LLM_", "DASHSCOPE_"))
        }
        self._env_patcher = patch.dict(os.environ, clean_env, clear=True)
        self._env_patcher.start()

    def tearDown(self) -> None:
        self._env_patcher.stop()

    def test_projects_upload_draft_ppt_polish_settings_voices_and_security(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _link_stage(root)
            app = create_app(root_dir=root)
            client = app.test_client()

            # Status & HTML entry
            with client.get("/") as home_res:
                self.assertEqual(home_res.status_code, 200)
            with client.get("/stage/index.html") as stage_res:
                self.assertEqual(stage_res.status_code, 200)
            status_res = client.get("/api/status")
            self.assertEqual(status_res.status_code, 200)
            self.assertIn("ffmpeg", status_res.get_json())

            # Path-traversal slug rejected
            for bad_slug in ("../escape", "a/b", ".hidden", ""):
                r = client.post("/api/projects", json={"slug": bad_slug})
                self.assertEqual(r.status_code, 400, bad_slug)

            # Create project & upload Markdown + PNG
            r = client.post("/api/projects", json={"slug": "演示项目-01"})
            self.assertEqual(r.status_code, 201)

            img_buf = io.BytesIO()
            Image.new("RGB", (640, 360), (40, 120, 200)).save(img_buf, format="PNG")
            img_buf.seek(0)
            md_bytes = "# 产品发布概览\n\n介绍新版本架构。\n\n## 核心亮点\n- 零漂移字幕：采样级对齐。\n- 离线可用：零密钥免费。\n".encode("utf-8")

            up = client.post(
                "/api/projects/演示项目-01/upload",
                data={
                    "files": [
                        (io.BytesIO(md_bytes), "产品文档.md"),
                        (img_buf, "架构图.png"),
                    ]
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(up.status_code, 200, up.get_json())
            self.assertEqual(len(up.get_json()["inputs"]), 2)

            # Generate free rule-based draft
            draft_res = client.post("/api/projects/演示项目-01/generate-draft", json={"tts_profile": "draft"})
            self.assertEqual(draft_res.status_code, 200, draft_res.get_json())
            script = draft_res.get_json()["script"]
            self.assertEqual(script["meta"]["title"], "产品发布概览")
            self.assertGreaterEqual(len(script["scenes"]), 3)

            # Disallowed file path blocked (403)
            self.assertEqual(client.get("/api/projects/演示项目-01/files/script.yaml").status_code, 403)
            # Allowed uploaded image serves cleanly
            img_res = client.get("/api/projects/演示项目-01/files/inputs/架构图.png")
            self.assertEqual(img_res.status_code, 200)
            img_res.close()

            # Invalid YAML rejected cleanly with 400
            bad_yaml = client.put("/api/projects/演示项目-01/script", json={"yaml": "meta: [broken"})
            self.assertEqual(bad_yaml.status_code, 400)

            # Settings PUT/GET masks secrets and never returns plaintext
            set_res = client.put(
                "/api/settings",
                json={
                    "values": {
                        "VOLC_API_KEY": "volc-secret-token-9999",
                        "LLM_API_KEY": "sk-llm-secret-8888",
                        "LLM_MODEL": "qwen-plus",
                    }
                },
            )
            self.assertEqual(set_res.status_code, 200)
            settings_json = set_res.get_json()["settings"]
            self.assertTrue(settings_json["VOLC_API_KEY"]["configured"])
            self.assertNotIn("volc-secret-token-9999", json.dumps(settings_json))
            self.assertNotIn("sk-llm-secret-8888", json.dumps(settings_json))
            # Blank secret update keeps previous secret intact
            keep_res = client.put("/api/settings", json={"values": {"LLM_API_KEY": "", "LLM_MODEL": "qwen-turbo"}})
            self.assertTrue(keep_res.get_json()["settings"]["LLM_API_KEY"]["configured"])
            self.assertEqual(keep_res.get_json()["settings"]["LLM_MODEL"]["value"], "qwen-turbo")

            # AI polish & undo via API
            fake_llm = MagicMock()
            fake_llm.status_code = 200
            fake_llm.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "scenes": [
                                        {
                                            "id": "s01",
                                            "beats": [{"id": "b01", "lines": ["润色后的自然开场白。"]}],
                                        }
                                    ]
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
            with patch("factory.ai_polish.httpx.post", return_value=fake_llm):
                pol = client.post("/api/projects/演示项目-01/polish", json={"scene_id": "s01", "style": "podcast"})
            self.assertEqual(pol.status_code, 200, pol.get_json())
            self.assertEqual(pol.get_json()["script"]["scenes"][0]["beats"][0]["lines"][0]["text"], "润色后的自然开场白。")
            self.assertTrue(pol.get_json()["has_polish_backup"])

            undo = client.post("/api/projects/演示项目-01/polish/undo")
            self.assertEqual(undo.status_code, 200)
            self.assertNotEqual(undo.get_json()["script"]["scenes"][0]["beats"][0]["lines"][0]["text"], "润色后的自然开场白。")

            # AI Smart Director endpoint creates multi-template script
            ai_dir_resp = MagicMock(status_code=200)
            ai_dir_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "title": "AI 编导成片",
                                    "scenes": [
                                        {
                                            "id": "s01",
                                            "template": "flow",
                                            "title": "三步落地流程",
                                            "items": [{"title": "导入"}, {"title": "配音"}, {"title": "出片"}],
                                            "beats": [{"id": "b01", "reveal_index": 0, "lines": ["第一步先导入素材。"]}],
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
            with patch("factory.ai_polish.httpx.post", return_value=ai_dir_resp):
                dir_res = client.post(
                    "/api/projects/演示项目-01/generate-ai-script",
                    json={"brief": "重点讲三步流程", "tts_profile": "draft", "aspect_ratio": "16:9", "theme": "biz-light"},
                )
            self.assertEqual(dir_res.status_code, 200, dir_res.get_json())
            self.assertEqual(dir_res.get_json()["script"]["scenes"][0]["template"], "flow")
            self.assertFalse(dir_res.get_json()["is_ppt_deck"])

            # PPT ingest endpoint forwards simplified-render warnings cleanly & flags is_ppt_deck
            prs = Presentation()
            s1 = prs.slides.add_slide(prs.slide_layouts[1])
            s1.shapes.title.text = "PPT 页面一"
            s1.notes_slide.notes_text_frame.text = "这是第一页讲稿。"
            pptx_buf = io.BytesIO()
            prs.save(pptx_buf)
            pptx_buf.seek(0)

            with patch("factory.ppt_ingest.shutil.which", return_value=None):
                ppt_res = client.post(
                    "/api/projects/演示项目-01/ingest-ppt",
                    data={"files": (pptx_buf, "demo.pptx"), "tts_profile": "draft"},
                    content_type="multipart/form-data",
                )
            self.assertEqual(ppt_res.status_code, 200, ppt_res.get_json())
            ppt_json = ppt_res.get_json()
            self.assertTrue(ppt_json["is_ppt_deck"])
            self.assertIsNotNone(ppt_json["ppt_meta"])
            self.assertEqual(ppt_json["ppt_meta"]["notes_slides"], 1)
            self.assertEqual(ppt_json["script"]["scenes"][0]["template"], "slide_deck")
            self.assertTrue(any("简化重绘" in w for w in ppt_json["warnings"]))

            # PPT course narration endpoint preserves notes when notes_policy=preserve_notes
            nar_res = client.post(
                "/api/projects/演示项目-01/narrate-ppt",
                json={"notes_policy": "preserve_notes", "style": "lecture"},
            )
            self.assertEqual(nar_res.status_code, 200, nar_res.get_json())
            self.assertEqual(nar_res.get_json()["narration_summary"]["preserved_notes_scenes"], 1)
            self.assertEqual(nar_res.get_json()["narration_summary"]["generated_scenes"], 0)

            # Voice clone + demo audio + confirm flow
            fake_clone = MagicMock(status_code=200, headers={"X-Tt-Logid": "web-clone-1"})
            fake_clone.json.return_value = {
                "code": 0,
                "status": 2,
                "speaker_id": "custom_web_voice01",
                "demo_audio": "https://example.test/demo.wav",
            }
            fake_demo = MagicMock(status_code=200, content=_make_wav_bytes())
            with patch("factory.tts.volc_clone.httpx.post", return_value=fake_clone), \
                 patch("factory.tts.volc_clone.httpx.get", return_value=fake_demo):
                clone_res = client.post(
                    "/api/voices/clone",
                    data={
                        "audio": (io.BytesIO(_make_wav_bytes()), "sample.wav"),
                        "alias": "my-voice",
                        "custom_id": "custom_web_voice01",
                    },
                    content_type="multipart/form-data",
                )
            self.assertEqual(clone_res.status_code, 201, clone_res.get_json())
            self.assertFalse(clone_res.get_json()["entry"]["confirmed_for_production"])

            demo_audio_res = client.get("/api/voices/my-voice/demo")
            self.assertEqual(demo_audio_res.status_code, 200)
            demo_audio_res.close()

            conf_res = client.post("/api/voices/my-voice/confirm")
            self.assertEqual(conf_res.status_code, 200)
            self.assertTrue(conf_res.get_json()["entry"]["confirmed_for_production"])

            # Delete project cleanly
            del_res = client.delete("/api/projects/演示项目-01")
            self.assertEqual(del_res.status_code, 200)
            self.assertEqual(client.get("/api/projects/演示项目-01").status_code, 404)

    def test_single_concurrency_build_queue_returns_409_cancel_and_delete_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _link_stage(root)
            started = threading.Event()
            release = threading.Event()

            def slow_runner(job, project_dir, config, tts_profile, aspect, skip_clean, emit):
                emit(1, "合成语音", "working")
                started.set()
                release.wait(timeout=5)
                if job._cancel_event.is_set():
                    from factory.web.jobs import BuildCancelledError
                    raise BuildCancelledError("用户已取消本次录制任务。")
                emit(4, "完成", "done")

            mgr = BuildJobManager(runner=slow_runner)
            app = create_app(root_dir=root, job_manager=mgr)
            client = app.test_client()

            client.post("/api/projects", json={"slug": "job-demo"})
            client.put(
                "/api/projects/job-demo/script",
                json={
                    "script": {
                        "meta": {"title": "并发锁测试", "tts": {"profile": "draft"}},
                        "scenes": [
                            {"id": "s01", "template": "hero", "title": "测试", "beats": [{"id": "b01", "lines": [{"text": "测试。"}]}]}
                        ],
                    }
                },
            )
            r1 = client.post("/api/projects/job-demo/build", json={})
            self.assertEqual(r1.status_code, 202)
            self.assertTrue(started.wait(timeout=3))

            # Concurrent build and deleting active project both return 409
            r2 = client.post("/api/projects/job-demo/build", json={})
            self.assertEqual(r2.status_code, 409)
            del_busy = client.delete("/api/projects/job-demo")
            self.assertEqual(del_busy.status_code, 409)

            job_id = r1.get_json()["id"]
            cancel_res = client.post(f"/api/jobs/{job_id}/cancel")
            self.assertEqual(cancel_res.status_code, 200)
            self.assertTrue(cancel_res.get_json()["cancel_requested"])
            release.set()

            for _ in range(40):
                st = client.get(f"/api/jobs/{job_id}").get_json()
                if st["status"] in ("succeeded", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            self.assertEqual(st["status"], "cancelled")
            self.assertTrue((root / "projects/job-demo/work/last_job.json").is_file())

            # After cancellation, deletion succeeds
            del_ok = client.delete("/api/projects/job-demo")
            self.assertEqual(del_ok.status_code, 200)

    @unittest.skipUnless(
        sys.platform == "darwin" and all(shutil.which(p) for p in ("say", "ffmpeg", "ffprobe")),
        "端到端工作台浏览器与成片验收需要 macOS、say 和 FFmpeg",
    )
    def test_real_browser_ui_live_stage_preview_and_real_draft_build(self):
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
                    # Verify RayAssure-style icy-blue canvas & default AI Chat Studio landing view (Plan A)
                    body_bg = page.evaluate("() => getComputedStyle(document.body).backgroundColor")
                    self.assertEqual(body_bg, "rgb(238, 244, 252)")
                    page.wait_for_selector("#view-chat.is-active")
                    # Verify standalone "运行日志" menu has been merged & removed
                    self.assertEqual(page.locator("#nav-logs").count(), 0)
                    self.assertEqual(page.locator("#view-logs").count(), 0)

                    # Verify two-stage conversational planning: submit request -> plan_proposal card -> confirm -> script_summary
                    page.fill("#chat-input", "帮我策划一条 1 分钟的技术科普视频，介绍什么是 RAG 检索增强生成，用草稿语音。")
                    page.click("#btn-chat-send")
                    page.wait_for_selector("[data-chat-plan-card]", timeout=20000)
                    self.assertIn("分镜策划方案", page.locator("#chat-messages").inner_text())
                    # Click "✅ 确认方案，生成完整分镜" action chip -> creates project & script
                    page.locator("#chat-messages button:has-text('确认方案')").first.click()
                    page.wait_for_selector("#chat-messages:has-text('分镜摘要')", timeout=30000)

                    # Navigate to Dashboard and verify unified sidebar CTA "+ 新建制片对话" & Projects manual button
                    page.click("#nav-dashboard")
                    page.wait_for_selector("#view-dashboard.is-active")
                    self.assertEqual(page.locator("#btn-new-chat-global").count(), 1)
                    self.assertEqual(page.locator("#btn-open-new-project").count(), 1)
                    self.assertEqual(page.locator("#btn-dash-new-project").count(), 0)
                    self.assertIn("任务队列", page.locator("#nav-tasks").inner_text())

                    # Verify sidebar collapse & expand
                    page.click("#btn-toggle-sidebar")
                    self.assertTrue(page.locator("#platform-shell.is-sidebar-collapsed").count() == 1)
                    page.click("#btn-toggle-sidebar")
                    self.assertTrue(page.locator("#platform-shell.is-sidebar-collapsed").count() == 0)

                    # 2. Navigate to Video Projects -> Create Markdown project via Manual Modal -> Stage 1 shows ONLY Markdown card
                    page.click("#nav-projects")
                    page.wait_for_selector("#projects-list-view:not([hidden])")
                    page.click("#btn-open-new-project")
                    page.wait_for_selector("#new-project-dialog[open]")
                    self.assertEqual(page.locator("#new-project-type-cards .type-select-card").count(), 3)
                    page.click("#new-project-type-cards [data-project-type='markdown']")
                    self.assertEqual(
                        page.locator("#new-project-type-cards [data-project-type='markdown']").get_attribute("aria-checked"),
                        "true",
                    )
                    page.fill("#new-project-slug", "md-clean-demo")
                    page.click("#btn-submit-new-project")
                    page.wait_for_selector("#project-workspace-view:not([hidden])")
                    page.wait_for_selector("#stage-panel-ingest.is-active")
                    self.assertTrue(page.locator("#ingest-card-markdown").is_visible())
                    self.assertFalse(page.locator("#ingest-card-ppt").is_visible())
                    self.assertFalse(page.locator("#ingest-card-document").is_visible())

                    # Test direct Markdown paste + free rule-based generation
                    page.locator("#ctrl-md-input-mode [data-value='paste']").click()
                    page.fill("#md-paste-content", "# Markdown 专栏测试\n\n## 核心要点\n- 支持直接粘贴 Markdown 文本生成分镜。")
                    page.locator("#ctrl-md-gen-mode [data-value='rule']").click()
                    page.click("#btn-generate-md-script")
                    page.wait_for_selector("#stage-panel-script.is-active")
                    self.assertIn("Markdown 专栏测试", page.locator("#active-project-title").inner_text())

                    # 3. Back to Projects List -> Create PPT project via Manual Modal -> Stage 1 shows ONLY PPT card
                    page.click("#btn-back-project-list")
                    page.wait_for_selector("#projects-list-view:not([hidden])")
                    page.click("#btn-open-new-project")
                    page.wait_for_selector("#new-project-dialog[open]")
                    page.click("#new-project-type-cards [data-project-type='ppt']")
                    page.fill("#new-project-slug", "ui-live-demo")
                    page.click("#btn-submit-new-project")
                    page.wait_for_selector("#project-workspace-view:not([hidden])")
                    page.wait_for_selector("#stage-panel-ingest.is-active")
                    self.assertTrue(page.locator("#ingest-card-ppt").is_visible())
                    self.assertFalse(page.locator("#ingest-card-markdown").is_visible())
                    self.assertFalse(page.locator("#ingest-card-document").is_visible())

                    # Stage 2, 3, 4 are locked before script exists
                    self.assertEqual(
                        page.locator("#stage-gate-bar [data-stage='script']").get_attribute("aria-disabled"),
                        "true",
                    )

                    # Create blank script -> auto-advances to Stage 2 (讲稿与重点)
                    page.click("#btn-create-blank-script")
                    page.wait_for_selector("#stage-panel-script.is-active")

                    # Stage 2 collapsible settings drawer is hidden by default & expands on click
                    self.assertFalse(page.locator("#editor-settings-drawer").is_visible())
                    page.click("#btn-toggle-stage-settings")
                    self.assertTrue(page.locator("#editor-settings-drawer").is_visible())
                    page.click("#btn-toggle-stage-settings")
                    self.assertFalse(page.locator("#editor-settings-drawer").is_visible())

                    # Stage 3 & Stage 4 remain strictly locked before script confirmation
                    voice_step = page.locator("#stage-gate-bar [data-stage='voice']")
                    build_step = page.locator("#stage-gate-bar [data-stage='build']")
                    self.assertEqual(voice_step.get_attribute("aria-disabled"), "true")
                    self.assertEqual(build_step.get_attribute("aria-disabled"), "true")
                    voice_step.click(force=True)
                    page.wait_for_selector("#stage-panel-script.is-active")
                    self.assertIn("确认", page.locator("#global-toast").inner_text())

                    # Verify real stage iframe renders title & subtitle
                    frame = page.frame_locator("#stage-iframe")
                    frame.locator(".hero-title").wait_for(state="visible", timeout=5000)
                    self.assertIn("ui-live-demo", frame.locator(".hero-title").inner_text())
                    self.assertEqual(frame.locator("#subtitle-pill").inner_text(), "欢迎来到视频录制工厂。")

                    # Edit subtitle in UI and confirm instant live preview update
                    first_line = page.locator("input[data-beat-idx='0'][data-line-idx='0']")
                    first_line.fill("实时同步字幕预览成功。")
                    self.assertEqual(frame.locator("#subtitle-pill").inner_text(), "实时同步字幕预览成功。")

                    # Switch control (role="switch") takes effect immediately without Save
                    sub_switch = page.locator("#ctrl-preview-subs [role='switch']")
                    self.assertEqual(sub_switch.get_attribute("aria-checked"), "true")
                    sub_switch.click()
                    self.assertEqual(sub_switch.get_attribute("aria-checked"), "false")
                    self.assertFalse(frame.locator("#subtitle-pill").is_visible())
                    sub_switch.click()
                    self.assertTrue(frame.locator("#subtitle-pill").is_visible())

                    # Searchable outline reports no-match state clearly instead of blank
                    page.fill("#scene-search-input", "不存在的页码XYZ")
                    self.assertIn("没有匹配", page.locator("#scene-outline-list").inner_text())
                    page.fill("#scene-search-input", "")

                    # Split button menu opens role="menu", closes with Escape, and keeps primary label
                    caret = page.locator("#ctrl-polish-split .split-caret")
                    caret.click()
                    page.locator("#ctrl-polish-split [role='menu']").wait_for(state="visible")
                    page.keyboard.press("Escape")
                    self.assertEqual(page.locator("#ctrl-polish-split [role='menu']").count(), 0)
                    self.assertEqual(page.locator("#ctrl-polish-split .split-main").inner_text(), "AI 润色")

                    # Confirm Stage 2 -> unlocks & enters Stage 3 (配音与试听)
                    page.click("#btn-confirm-script")
                    page.wait_for_selector("#stage-panel-voice.is-active")
                    self.assertEqual(voice_step.get_attribute("aria-disabled"), "false")
                    self.assertEqual(build_step.get_attribute("aria-disabled"), "true")

                    # Verify Qwen TTS option is available & single-scene real audio preview succeeds with offline draft voice
                    self.assertGreaterEqual(page.locator("#voice-tts-profile option[value='qwen']").count(), 1)
                    page.select_option("#voice-tts-profile", "draft")
                    with page.expect_response(lambda r: r.url.endswith("/preview-scene-audio") and r.status == 200):
                        page.click("#btn-voice-preview-audio")

                    # Confirm Stage 3 -> unlocks & enters Stage 4 (录制与交付)
                    page.click("#btn-confirm-voice")
                    page.wait_for_selector("#stage-panel-build.is-active")
                    self.assertEqual(build_step.get_attribute("aria-disabled"), "false")

                    # Trigger a real draft build in Stage 4 and verify progress, QA & playback
                    page.check("#build-skip-clean")
                    page.click("#btn-start-build")
                    page.wait_for_selector("#qa-overall-badge.badge-ok", timeout=90000)
                    self.assertIn("全部通过", page.locator("#qa-overall-badge").inner_text())
                    self.assertEqual(page.locator("#build-progress-pct").inner_text(), "100%")
                    clean_opt = page.locator("#ctrl-playback-variant [data-value='clean']")
                    self.assertTrue(clean_opt.is_disabled())
                    self.assertIn("跳过纯净版", clean_opt.get_attribute("title") or "")

                    # Verify Range MP4 and SRT delivery
                    client = app.test_client()
                    range_res = client.get(
                        "/api/projects/ui-live-demo/files/output/ui-live-demo.mp4",
                        headers={"Range": "bytes=0-1023"},
                    )
                    self.assertEqual(range_res.status_code, 206)
                    range_res.close()

                    srt_res = client.get("/api/projects/ui-live-demo/files/output/ui-live-demo.srt?download=1")
                    self.assertEqual(srt_res.status_code, 200)
                    self.assertIn("实时同步字幕预览成功", srt_res.get_data(as_text=True))
                    srt_res.close()

                    # Verify Projects List Type Filter pills (3 projects: chat-created + md-clean-demo + ui-live-demo)
                    page.click("#btn-back-project-list")
                    page.wait_for_selector("#projects-list-view:not([hidden])")
                    self.assertEqual(page.locator("#projects-cards-grid .project-card").count(), 3)
                    page.locator("#ctrl-project-type-filter [data-value='ppt']").click()
                    self.assertEqual(page.locator("#projects-cards-grid .project-card").count(), 1)
                    self.assertIn("ui-live-demo", page.locator("#projects-cards-grid").inner_text())
                    page.locator("#ctrl-project-type-filter [data-value='']").click()
                    self.assertEqual(page.locator("#projects-cards-grid .project-card").count(), 3)

                    # Verify Project-Grouped Task Queue: grouped by project, detail drawer HIDDEN by default until "详情" clicked
                    page.click("#nav-tasks")
                    page.wait_for_selector("#view-tasks.is-active")
                    page.wait_for_selector("#tasks-project-groups [data-task-project-group='ui-live-demo']")
                    self.assertFalse(page.locator("#task-detail-drawer").is_visible())
                    # Filter by project name search & kind
                    page.fill("#task-project-search", "ui-live-demo")
                    page.select_option("#task-kind-filter", "video_build")
                    page.wait_for_selector("#tasks-project-groups [data-task-project-group='ui-live-demo']")
                    # Click "详情" -> slide-over drill-down drawer opens with logs & ops_logs
                    page.locator("[data-task-project-group='ui-live-demo'] [data-task-view]").first.click()
                    page.wait_for_selector("#task-detail-drawer:not([hidden])")
                    self.assertTrue(page.locator("#task-detail-drawer").is_visible())
                    page.click("#btn-close-task-drawer")
                    self.assertFalse(page.locator("#task-detail-drawer").is_visible())
                    page.fill("#task-project-search", "")
                    page.select_option("#task-kind-filter", "")

                    # 4. Verify Voices Library 3-col card grid, filter pills, clone modal & real sample audition
                    page.click("#nav-voices")
                    page.wait_for_selector("#view-voices.is-active")
                    self.assertGreaterEqual(page.locator("#voices-card-grid .voice-grid-card").count(), 6)
                    # Clone form is hidden in modal until "+ 复刻我的声音" clicked
                    self.assertFalse(page.locator("#clone-voice-dialog").is_visible())
                    page.click("#btn-open-clone-modal")
                    page.wait_for_selector("#clone-voice-dialog[open]")
                    self.assertEqual(page.locator("#ctrl-clone-mode input[type='radio']").count(), 2)
                    page.click("#btn-cancel-clone-modal")

                    # Filter to Free voices and trigger real POST /api/voices/preview-sample
                    page.locator("#ctrl-voice-filter [data-value='free']").click()
                    draft_sample_btn = page.locator("[data-voice-card='free:draft'] .btn-voice-sample")
                    with page.expect_response(lambda r: r.url.endswith("/api/voices/preview-sample") and r.status == 200):
                        draft_sample_btn.click()

                    # 5. Verify Skills Upload-Only (NO online editor): upload custom skill.yaml + SKILL.md, inspect read-only, delete it
                    page.click("#nav-skills")
                    page.wait_for_selector("#view-skills.is-active")
                    page.wait_for_selector("#skills-card-list .skill-card")
                    self.assertIn("ppt-lecture", page.locator("#skills-card-list").inner_text())
                    page.wait_for_selector("#skill-detail-body:not([hidden])")
                    self.assertEqual(page.locator("#skill-editor-pane").count(), 0)
                    self.assertEqual(page.locator("#ctrl-skill-mode").count(), 0)
                    self.assertTrue(page.locator("#skill-builtin-notice").is_visible())
                    self.assertFalse(page.locator("#btn-delete-skill").is_visible())

                    # Upload a custom Skill via Upload Modal
                    skill_yaml_file = root / "skill.yaml"
                    skill_md_file = root / "SKILL.md"
                    skill_yaml_file.write_text(
                        "id: ui-uploaded-skill\nname: 产品发布解读\nversion: 1.0.0\ndescription: 上传安装的自定义工作流包\n"
                        "inputs:\n  accepted: [md, pdf]\nconstraints:\n  source_visual: generated_from_templates\n"
                        "  narration: creative_with_evidence\ntools:\n  allow: [ingest_docs, direct_script, render, qa]\n",
                        encoding="utf-8",
                    )
                    skill_md_file.write_text("# 产品发布规范\n\n- 开场 15 秒给出核心价值主张\n", encoding="utf-8")
                    page.click("#btn-open-upload-skill")
                    page.wait_for_selector("#upload-skill-dialog[open]")
                    page.set_input_files("#upload-skill-files", [str(skill_yaml_file), str(skill_md_file)])
                    page.click("#btn-submit-upload-skill")
                    page.wait_for_selector("#skills-card-list [data-skill-id='ui-uploaded-skill']")
                    self.assertIn("产品发布解读", page.locator("#skills-card-list").inner_text())

                    # Uninstall the uploaded custom skill cleanly
                    page.wait_for_selector("#btn-delete-skill:not([hidden])")
                    page.click("#btn-delete-skill")
                    page.locator("#confirm-dialog-ok").click()
                    page.wait_for_function("() => !document.querySelector(\"#skills-card-list [data-skill-id='ui-uploaded-skill']\")")

                    # 6. Verify Master-Detail Model Config (4 left provider cards + focused right pane)
                    page.click("#nav-models")
                    page.wait_for_selector("#view-models.is-active")
                    self.assertEqual(page.locator(".models-provider-rail .provider-nav-card").count(), 4)
                    self.assertTrue(page.locator("#model-pane-llm.is-active").is_visible())
                    self.assertFalse(page.locator("#model-pane-qwen").is_visible())
                    page.click(".provider-nav-card[data-provider='qwen']")
                    page.wait_for_selector("#model-pane-qwen.is-active")
                    self.assertTrue(page.locator("#btn-test-qwen-key").is_visible())
                    self.assertGreaterEqual(page.locator("#set-qwen-tts-model option[value='qwen3-tts-flash']").count(), 1)
                    page.click(".provider-nav-card[data-provider='volc']")
                    page.wait_for_selector("#model-pane-volc.is-active")
                    self.assertTrue(page.locator("#btn-test-volc-key").is_visible())

                    # Verify Dashboard KPIs reflect the 3 projects & 1 delivered
                    page.click("#nav-dashboard")
                    page.wait_for_selector("#view-dashboard.is-active")
                    page.wait_for_function("() => document.getElementById('kpi-delivered-projects')?.textContent === '1'")
                    self.assertEqual(page.locator("#kpi-total-projects").inner_text(), "3")

                    # Delete ui-live-demo via project list card delete button & confirm modal
                    page.click("#nav-projects")
                    page.wait_for_selector("#projects-list-view:not([hidden])")
                    page.locator("[data-del-proj='ui-live-demo']").click()
                    page.locator("#confirm-dialog-ok").click()
                    page.wait_for_function("() => !document.querySelector(\"[data-project-card='ui-live-demo']\")")
                    self.assertFalse((root / "projects/ui-live-demo").exists())

                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
