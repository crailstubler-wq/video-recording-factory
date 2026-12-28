import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from factory.schema import VideoScript, load_script, save_script
from factory.task_store import TaskStore
from factory.web.server import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "factory" / "web" / "static"
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _link_stage(root: Path) -> None:
    target = root / "stage"
    if not target.exists():
        shutil.copytree(REPO_ROOT / "stage", target)


def _write_demo_script(pdir: Path, title: str = "大模型幻觉机制拆解") -> None:
    script = VideoScript.model_validate(
        {
            "meta": {
                "title": title,
                "theme": "editorial-paper",
                "aspect_ratio": "16:9",
                "tts": {"profile": "draft", "speed": 1.0},
            },
            "scenes": [
                {
                    "id": "s01",
                    "template": "hero",
                    "title": title,
                    "subtitle": "为什么自信满满的模型也会一本正经胡说八道？",
                    "beats": [
                        {"id": "b01", "lines": [{"text": "为什么大模型总是一本正经地胡说八道？"}]},
                    ],
                },
                {
                    "id": "s02",
                    "template": "bullets",
                    "title": "三大核心根因",
                    "items": [
                        {"title": "概率续写", "detail": "只预测下一个最像的词，而非检索事实真相"},
                        {"title": "训练激励", "detail": "宁可自信编造，也很少被鼓励说我不知道"},
                        {"title": "上下文漂移", "detail": "长对话中早期约束逐渐被新内容稀释"},
                    ],
                    "beats": [
                        {"id": "b01", "reveal_index": 0, "lines": [{"text": "第一，模型本质上在做概率续写。"}]},
                        {"id": "b02", "reveal_index": 1, "lines": [{"text": "第二，训练过程奖励自信而不是承认不知道。"}]},
                    ],
                },
                {
                    "id": "s03",
                    "template": "summary",
                    "title": "落地防御三步法",
                    "items": [
                        {"title": "RAG 锚定", "detail": "把可靠出处直接塞进上下文"},
                        {"title": "结构化校验", "detail": "强制输出引用与数值来源"},
                        {"title": "人工终审", "detail": "高风险结论保留人工复核关口"},
                    ],
                    "beats": [
                        {"id": "b01", "lines": [{"text": "记住检索锚定、引用校验、人工终审这三步。"}]},
                    ],
                },
            ],
        }
    )
    save_script(script, pdir / "script.yaml")


class TestUxR1R4Frontend(unittest.TestCase):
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

    def test_es_modules_selectors_and_router_roundtrip(self):
        script = f"""
import assert from "node:assert/strict";
import {{ selectDefaultVoiceKey, selectProjectSkillLabel }} from "{(STATIC_DIR / 'store.js').as_uri()}";
import {{ parseHash, buildHash }} from "{(STATIC_DIR / 'router.js').as_uri()}";

// 1. Default voice selector MUST return strictly 1 unique key even with BOTH my-voice & VOLC_API_KEY
const k1 = selectDefaultVoiceKey({{
  voices: {{
    cloned: [{{ alias: "my-voice", confirmed_for_production: true }}],
    builtins: [{{ profile: "draft", requires_key: false }}],
  }},
  settings: {{
    VOLC_API_KEY: {{ configured: true }},
    VOLC_DEFAULT_SPEAKER: {{ value: "multi_male_m191_v3_uranus_bigtts" }},
  }},
  qwenKeyDetected: true,
  qwenPresets: [{{ voice: "Cherry" }}],
}});
assert.equal(k1, "cloned:my-voice");

// When my-voice is absent, falls back deterministically to configured Volc speaker
const k2 = selectDefaultVoiceKey({{
  voices: {{ cloned: [], builtins: [{{ profile: "draft", requires_key: false }}] }},
  settings: {{
    VOLC_API_KEY: {{ configured: true }},
    VOLC_DEFAULT_SPEAKER: {{ value: "multi_male_m191_v3_uranus_bigtts" }},
  }},
}});
assert.equal(k2, "volc:multi_male_m191_v3_uranus_bigtts");

// Dynamic skill label resolution
assert.equal(
  selectProjectSkillLabel(
    {{ skill_id: "editorial-science" }},
    [{{ id: "editorial-science", name: "深度科普专栏" }}]
  ),
  "深度科普专栏"
);
assert.equal(selectProjectSkillLabel({{ skill_id: "" }}, []), "自动匹配模板");

// 2. Hash router round-trip including Chinese slugs and ?scene=s02
const routes = [
  {{ view: "works" }},
  {{ view: "works", slug: "科普-EP01", step: "edit", sceneId: "s02" }},
  {{ view: "works", slug: "demo-1", step: "export" }},
  {{ view: "queue" }},
  {{ view: "assets", assetsTab: "skills" }},
  {{ view: "settings" }},
];
for (const r of routes) {{
  const h = buildHash(r);
  const p = parseHash(h);
  assert.equal(p.view, r.view);
  if (r.slug) assert.equal(p.slug, r.slug);
  if (r.step) assert.equal(p.step, r.step);
  if (r.sceneId) assert.equal(p.sceneId, r.sceneId);
  if (r.assetsTab) assert.equal(p.assetsTab, r.assetsTab);
}}
console.log("ES_MODULE_OK");
"""
        res = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("ES_MODULE_OK", res.stdout)

    def test_chrome_r1_r4_invariants_and_screenshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _link_stage(root)
            app = create_app(root_dir=root)

            # Seed one stale error log for an already-deleted project to confirm calm empty home
            store = TaskStore(root)
            now = time.time()
            store.upsert(
                {
                    "id": "orphan-err-1",
                    "kind": "video_build",
                    "slug": "ghost-deleted-project",
                    "title": "已删除的历史报错",
                    "status": "failed",
                    "progress_pct": 10,
                    "error": "historic failure",
                    "logs": ["boom"],
                    "created_at": now,
                    "updated_at": now,
                    "finished_at": now,
                }
            )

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

                    # 1. Calm empty #/works home: 4 menus, no scary red historical error box
                    page.goto(base_url, wait_until="networkidle")
                    page.wait_for_selector("#view-works.is-active")
                    self.assertEqual(page.locator(".sidebar-nav .nav-item").count(), 4)
                    self.assertFalse(page.locator("#works-running-bar").is_visible())
                    home_text = page.locator("#view-works").inner_text()
                    self.assertNotIn("historic failure", home_text)
                    self.assertNotIn("ghost-deleted-project", home_text)

                    # Exactly zero engineer jargon visible on home
                    for jargon in (
                        "--skip-clean",
                        "Chrome 切片渲染",
                        "响度标准化合片",
                        "分镜标题 (title)",
                        "节拍 b01",
                        "5 项 QA 自动验收",
                    ):
                        self.assertNotIn(jargon, home_text)

                    # 2. Launchpad 2-mode invariants + blank auto-slug + honest CTA text
                    page.click("#btn-open-new-project")
                    page.wait_for_selector("#new-project-dialog[open]")
                    self.assertEqual(page.locator("#new-project-type-cards .type-select-card").count(), 2)
                    # PPT mode hides theme / aspect / duration rows
                    self.assertFalse(page.locator("#launch-theme-section").is_visible())
                    self.assertFalse(page.locator("#launch-aspect-row").is_visible())
                    self.assertFalse(page.locator("#launch-duration-row").is_visible())

                    # Switch to Article mode -> rows appear, CTA changes between custom & express
                    page.click("#new-project-type-cards [data-launch-mode='article']")
                    self.assertTrue(page.locator("#launch-theme-section").is_visible())
                    self.assertTrue(page.locator("#launch-aspect-row").is_visible())
                    self.assertTrue(page.locator("#launch-duration-row").is_visible())
                    cta_custom = page.locator("#btn-submit-new-project").inner_text().strip()
                    page.click("#launch-tier-pills [data-launch-tier='express']")
                    cta_express = page.locator("#btn-submit-new-project").inner_text().strip()
                    self.assertNotEqual(cta_custom, cta_express)
                    self.assertIn("一键自动制片", cta_express)
                    page.click("#launch-tier-pills [data-launch-tier='custom']")
                    page.fill("#new-project-intent", "深入拆解大模型幻觉底层机制")
                    page.fill("#new-project-slug", "")  # blank -> auto-slug!
                    page.click("#btn-submit-new-project")
                    page.wait_for_selector("#project-workspace-view:not([hidden])")
                    auto_slug = page.evaluate("() => decodeURIComponent(location.hash.split('/')[2] || '')")
                    self.assertTrue(bool(auto_slug))

                    # Verify single iframe across entire document & zero duplicate pickers in Step 1
                    self.assertEqual(page.locator("iframe").count(), 1)
                    self.assertEqual(page.locator("#step-panel-ingest select[id*='theme'], #step-panel-ingest select[id*='aspect'], #step-panel-ingest select[id*='voice']").count(), 0)

                    # Populate demo script on disk for realistic studio & screenshot inspection
                    pdir = root / "projects" / auto_slug
                    _write_demo_script(pdir, title="大模型幻觉机制拆解")

                    # Also seed a second realistic PPT project so #/works home looks rich in screenshot 1
                    client = app.test_client()
                    client.post("/api/projects", json={"slug": "ai-agent-course-ep01", "project_type": "ppt"})
                    _write_demo_script(root / "projects" / "ai-agent-course-ep01", title="AI Agent 架构公开课")

                    # Screenshot 1: calm #/works home with 2 populated works
                    page.click("#nav-works")
                    page.wait_for_selector("#projects-list-view:not([hidden])")
                    page.wait_for_function("() => document.querySelectorAll('#projects-cards-grid .project-card').length === 2")
                    artifact_dir = (
                        Path(os.environ["UX_R1_R4_ARTIFACT_DIR"])
                        if os.environ.get("UX_R1_R4_ARTIFACT_DIR")
                        else (root / "artifacts")
                    )
                    artifact_dir.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(artifact_dir / "r1_r4_01_works_home.png"), full_page=False)

                    # Test Hash URL reload recovery to exact project, step=edit, ?scene=s02
                    target_hash = f"#/works/{auto_slug}/edit?scene=s02"
                    page.evaluate(f"() => {{ location.hash = {json.dumps(target_hash)}; }}")
                    page.wait_for_selector("#step-panel-edit.is-active")
                    page.reload(wait_until="networkidle")
                    page.wait_for_selector("#step-panel-edit.is-active")
                    self.assertIn("scene=s02", page.evaluate("() => location.hash"))
                    self.assertIn("三大核心根因", page.locator("#scene-form-container").inner_html() + page.evaluate("() => Array.from(document.querySelectorAll('#scene-form-container input')).map(i => i.value).join(' ')"))

                    # Verify single compact studio topbar (~72px) & single iframe & zero duplicate controls
                    topbar_h = page.locator(".studio-topbar").bounding_box()["height"]
                    self.assertLessEqual(topbar_h, 96)
                    self.assertEqual(page.locator("iframe").count(), 1)
                    self.assertTrue(page.locator("#edit-voice-select").is_visible())
                    self.assertTrue(page.locator("#btn-preview-scene-audio").is_visible())

                    # Verify zero engineer jargon on Step 2
                    edit_text = page.locator("#step-panel-edit").inner_text()
                    for jargon in ("分镜标题 (title)", "节拍 b01", "Chrome 切片渲染", "响度标准化合片"):
                        self.assertNotIn(jargon, edit_text)

                    # Screenshot 2: single-header 3-step ② 编排与配音 studio with inline voice strip
                    page.frame_locator("#stage-iframe").locator("body").wait_for(state="visible", timeout=5000)
                    page.wait_for_timeout(300)
                    page.screenshot(path=str(artifact_dir / "r1_r4_02_studio_edit.png"), full_page=False)

                    # Verify free navigation: jump straight from Step 2 -> Step 3 -> Step 1 -> Step 3
                    page.click("#studio-step-bar [data-step='export']")
                    page.wait_for_selector("#step-panel-export.is-active")
                    self.assertEqual(page.locator("#step-panel-export select[id*='theme'], #step-panel-export select[id*='voice']").count(), 0)
                    export_text = page.locator("#step-panel-export").inner_text()
                    for jargon in ("--skip-clean", "Chrome 切片渲染", "响度标准化合片", "5 项 QA 自动验收"):
                        self.assertNotIn(jargon, export_text)

                    # Screenshot 3: ③ 导出与交付 side-by-side video + cards view
                    page.wait_for_timeout(200)
                    page.screenshot(path=str(artifact_dir / "r1_r4_03_studio_export.png"), full_page=False)

                    # Verify SSOT 作品设置 dialog syncs script.yaml meta cleanly
                    page.click("#btn-open-project-settings")
                    page.wait_for_selector("#project-settings-dialog[open]")
                    page.select_option("#ps-theme-select", "blueprint-tech")
                    page.select_option("#ps-bgm-select", "tech-pulse")
                    with page.expect_response(lambda r: r.url.endswith("/launch-config") and r.status == 200):
                        page.click("#btn-save-project-settings")
                    self.assertIn("极简蓝图", page.locator("#export-config-summary").inner_text())

                    # Verify dirty beforeunload guard triggers when unsaved edit exists
                    page.click("#studio-step-bar [data-step='edit']")
                    page.wait_for_selector("#step-panel-edit.is-active")
                    first_input = page.locator("#scene-form-container input[data-beat-idx='0'][data-line-idx='0']")
                    first_input.fill("修改后未保存的口播文案。")
                    beforeunload_default_prevented = page.evaluate(
                        "() => { const ev = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(ev); return ev.defaultPrevented; }"
                    )
                    self.assertTrue(beforeunload_default_prevented)

                    # A delayed save response must preserve a newer edit and queued save.
                    page.evaluate("""() => {
                        const originalFetch = window.fetch;
                        window.fetch = async (...args) => {
                            if (args[1]?.method !== "PUT" || !String(args[0]).endsWith("/script")) {
                                return originalFetch(...args);
                            }
                            window.fetch = originalFetch;
                            const response = originalFetch(...args);
                            await new Promise(resolve => { window.releaseSave = resolve; });
                            return response;
                        };
                    }""")
                    page.click("#btn-save-script")
                    page.wait_for_function("() => typeof window.releaseSave === 'function'")
                    latest_line = "等待保存回包时编辑的新版。"
                    first_input.fill(latest_line)
                    page.click("#btn-save-script")
                    page.evaluate("() => window.releaseSave()")
                    page.wait_for_function("() => document.querySelector('#btn-save-script').textContent === '保存'")
                    script = load_script(pdir / "script.yaml")
                    self.assertEqual(script.scenes[1].beats[0].lines[0].text, latest_line)

                    # Verify Assets -> Voices strictly ONE card has `当前默认` badge even when VOLC_API_KEY + my-voice exist
                    client.put("/api/settings", json={"values": {"VOLC_API_KEY": "fake-volc-key-123456"}})
                    page.route(
                        "**/api/voices",
                        lambda route: route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps(
                                {
                                    "builtins": [
                                        {"profile": "draft", "label": "macOS 离线", "requires_key": False, "available": True},
                                        {"profile": "free", "label": "Edge 免费", "requires_key": False, "available": True},
                                    ],
                                    "cloned": [
                                        {
                                            "alias": "my-voice",
                                            "speaker_id": "S_test_1",
                                            "confirmed_for_production": True,
                                        }
                                    ],
                                }
                            ),
                        ),
                    )
                    page.click("#nav-assets")
                    page.wait_for_selector("#view-assets.is-active")
                    page.wait_for_function("() => document.querySelectorAll('#voices-card-grid .voice-grid-card').length > 0")
                    default_badges = page.evaluate(
                        "() => Array.from(document.querySelectorAll('#voices-card-grid .voice-grid-card')).filter(c => c.textContent.includes('当前默认')).length"
                    )
                    self.assertEqual(default_badges, 1)

                    # Verify clicking #nav-works inside a project always returns to works list (no dead end)
                    page.evaluate(f"() => {{ location.hash = {json.dumps(f'#/works/{auto_slug}/edit')}; }}")
                    page.wait_for_selector("#project-workspace-view:not([hidden])")
                    page.click("#nav-works")
                    page.wait_for_selector("#projects-list-view:not([hidden])")

                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
