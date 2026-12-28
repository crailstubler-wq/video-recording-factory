import io
import os
import tempfile
import time
import unittest
from pathlib import Path

from factory.schema import load_script, save_script
from factory.web.jobs import BuildJobManager
from factory.web.server import create_app


class ExpressInputIsolationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.recorded_scripts = []
        manager = BuildJobManager(root_dir=self.root, runner=self.record_script)
        self.client = create_app(root_dir=self.root, job_manager=manager).test_client()
        created = self.client.post("/api/projects", json={"slug": "source", "project_type": "markdown"})
        self.assertEqual(created.status_code, 201, created.get_json())
        self.path = self.root / "projects" / "source"
        self.script = self.path / "script.yaml"
        self.material = self.path / "inputs" / "article.md"

    def record_script(self, job, project_dir, config, tts_profile, aspect, skip_clean, emit):
        self.recorded_scripts.append(load_script(project_dir / "script.yaml"))

    def express(self, content=None, **kwargs):
        data = {"mode": "rule", "filename": "article.md", **kwargs}
        if content is not None:
            data["markdown_content"] = content
        return self.client.post("/api/projects/source/express-run", json=data)

    def wait_for_build(self, response):
        self.assertEqual(response.status_code, 202, response.get_json())
        task_id = response.get_json()["id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            task = self.client.get(f"/api/tasks/{task_id}").get_json()
            if task["status"] in ("succeeded", "failed", "cancelled"):
                self.assertEqual(task["status"], "succeeded", task)
                return self.recorded_scripts[-1]
            time.sleep(0.01)
        self.fail(f"Timed out waiting for {task_id}")

    def test_express_reuses_identical_inputs_and_regenerates_same_name_changes(self):
        self.wait_for_build(self.express("# 苹果\n\n苹果成熟了。"))
        first = self.script.stat().st_ino, self.script.stat().st_mtime_ns
        self.wait_for_build(self.express("# 苹果\n\n苹果成熟了。", skip_clean=True))
        self.assertEqual((self.script.stat().st_ino, self.script.stat().st_mtime_ns), first)
        current = self.wait_for_build(self.express("# 月亮\n\n月亮绕地球公转。"))
        self.assertEqual(current.meta.title, "月亮")
        self.assertNotIn("苹果", self.script.read_text())

    def test_express_detects_upload_and_generation_config_without_body(self):
        self.wait_for_build(self.express("# 苹果\n\n苹果成熟了。"))
        upload = self.client.post(
            "/api/projects/source/upload",
            data={"file": (io.BytesIO("# 月亮\n\n月亮绕地球公转。".encode()), "article.md")},
        )
        self.assertEqual(upload.status_code, 200, upload.get_json())
        current = self.wait_for_build(self.express())
        self.assertEqual(current.meta.title, "月亮")
        updated = self.client.put(
            "/api/projects/source/launch-config",
            json={"sync_script": False, "launch_config": {"theme": "warm-paper", "target_duration_sec": 45}},
        )
        self.assertEqual(updated.status_code, 200, updated.get_json())
        current = self.wait_for_build(self.express())
        self.assertEqual(current.meta.theme, "warm-paper")
        self.assertEqual(current.meta.target_duration_sec, 45)

    def test_express_preserves_manual_edit_until_confirmed(self):
        current = self.wait_for_build(self.express("# 初稿\n\n原始讲稿。"))
        current.meta.title = "手工编辑"
        save_script(current, self.script)
        manual = self.script.read_bytes()
        self.assertEqual(self.wait_for_build(self.express()).meta.title, "手工编辑")
        rejected = self.express("# 新稿\n\n替换素材。", regenerate="false")
        self.assertEqual(rejected.status_code, 409, rejected.get_json())
        self.assertEqual(rejected.get_json()["code"], "regenerate_required")
        self.assertEqual(self.script.read_bytes(), manual)
        self.assertTrue(self.material.read_text().startswith("# 初稿"))
        current = self.wait_for_build(self.express("# 新稿\n\n替换素材。", regenerate=True))
        self.assertEqual(current.meta.title, "新稿")
        self.assertEqual((self.path / "work" / "script_backup.yaml").read_bytes(), manual)

    def test_legacy_express_preserves_existing_script_but_rejects_changed_input(self):
        current = self.wait_for_build(self.express("# 旧版\n\n旧素材。"))
        (self.path / "work" / "express_generation.json").unlink()
        self.assertEqual(self.wait_for_build(self.express()).meta.title, current.meta.title)
        rejected = self.express("# 新素材\n\n重做。")
        self.assertEqual(rejected.status_code, 409, rejected.get_json())
        self.assertEqual(rejected.get_json()["code"], "regenerate_required")

    def test_series_source_materials_are_independent(self):
        self.wait_for_build(self.express("# 母本\n\n原素材。"))
        derived = self.client.post(
            "/api/projects/source/derive-series",
            json={"variants": ["short_9x16", "exec_16x9"], "generate_scripts": False},
        )
        self.assertEqual(derived.status_code, 201, derived.get_json())
        children = [
            self.root / "projects" / item["slug"] / "inputs" / "article.md"
            for item in derived.get_json()["created"]
        ]
        self.assertEqual(len(children), 2)
        self.assertEqual(len({path.stat().st_ino for path in [self.material, *children]}), 3)
        old = self.material.read_bytes()
        children[0].write_text("# 子作品")
        self.assertEqual(children[1].read_bytes(), old)
        self.assertEqual(self.material.read_bytes(), old)

    def test_markdown_and_upload_replace_legacy_hardlinks(self):
        for endpoint in ("save-markdown", "upload", "express-run"):
            with self.subTest(endpoint=endpoint):
                self.material.parent.mkdir(exist_ok=True)
                self.material.write_text("# 母本\n\n这份素材应当不变。")
                old = self.material.read_bytes()
                slug = f"legacy-{endpoint}"
                created = self.client.post("/api/projects", json={"slug": slug, "project_type": "markdown"})
                self.assertEqual(created.status_code, 201, created.get_json())
                child_input = self.root / "projects" / slug / "inputs" / "article.md"
                os.link(self.material, child_input)
                api = f"/api/projects/{slug}/{endpoint}"
                content = "# 子作品\n\n新的素材。"
                if endpoint == "save-markdown":
                    result = self.client.post(api, json={"filename": "article.md", "content": content})
                elif endpoint == "upload":
                    result = self.client.post(api, data={"file": (io.BytesIO(content.encode()), "article.md")})
                else:
                    result = self.client.post(api, json={
                        "filename": "article.md", "markdown_content": content, "mode": "rule",
                    })
                    self.wait_for_build(result)
                self.assertIn(result.status_code, (200, 202), result.get_json())
                self.assertEqual(self.material.read_bytes(), old)
                self.assertEqual(child_input.read_text(), content)


if __name__ == "__main__":
    unittest.main()
