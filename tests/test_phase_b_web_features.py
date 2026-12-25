import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.schema import VideoScript, save_script
from factory.web.server import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_script(pdir: Path, num_scenes: int = 2) -> None:
    scenes = [
        {
            "id": f"s{i:02d}",
            "template": "hero" if i == 1 else "bullets",
            "title": f"第 {i} 幕",
            "beats": [{"id": "b01", "lines": [{"text": f"第 {i} 幕简洁口播。"}]}],
        }
        for i in range(1, num_scenes + 1)
    ]
    save_script(
        VideoScript.model_validate({"meta": {"title": "Phase B 测试"}, "scenes": scenes}),
        pdir / "script.yaml",
    )


class TestPhaseBWebFeatures(unittest.TestCase):
    def test_import_url_success_and_ssrf_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()
            self.assertEqual(client.post("/api/projects", json={"slug": "url-demo", "project_type": "markdown"}).status_code, 201)

            fake_mod = types.ModuleType("factory.web_extract")

            def fake_fetch(url, project_dir, *, timeout=15.0):
                if "127.0.0.1" in url or url.startswith("file://"):
                    raise ValueError("拒绝访问内网或本地地址")
                inputs = Path(project_dir) / "inputs"
                inputs.mkdir(parents=True, exist_ok=True)
                md_file = inputs / "imported_article.md"
                md_file.write_text("# 抽取测试标题\n\n正文关键事实：提升 3 倍。", encoding="utf-8")
                return {
                    "title": "抽取测试标题",
                    "authors": ["Alice"],
                    "published_at": "2026-12-25",
                    "markdown": "# 抽取测试标题\n\n正文关键事实：提升 3 倍。",
                    "text": "抽取测试标题 正文关键事实",
                    "images": [],
                    "code_blocks": [],
                    "backend": "python_fallback",
                    "url": url,
                    "saved_file": "inputs/imported_article.md",
                }

            fake_mod.fetch_and_extract_url = fake_fetch
            with patch.dict(sys.modules, {"factory.web_extract": fake_mod}):
                ok_res = client.post("/api/projects/url-demo/import-url", json={"url": "https://example.com/post"})
                self.assertEqual(ok_res.status_code, 200, ok_res.get_json())
                ok_data = ok_res.get_json()
                self.assertEqual(ok_data["extracted"]["title"], "抽取测试标题")
                self.assertEqual(ok_data["extracted"]["saved_file"], "inputs/imported_article.md")
                self.assertTrue(any(f["name"] == "imported_article.md" for f in ok_data["inputs"]))

                ssrf_res = client.post("/api/projects/url-demo/import-url", json={"url": "http://127.0.0.1/secret"})
                self.assertEqual(ssrf_res.status_code, 400)
                self.assertIn("内网", ssrf_res.get_json()["error"])

            # Empty URL rejected with 400
            self.assertEqual(client.post("/api/projects/url-demo/import-url", json={"url": ""}).status_code, 400)

    def test_upload_html_file_works_in_stage1(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()
            client.post("/api/projects", json={"slug": "html-demo", "project_type": "markdown"})
            html_bytes = b"<html><head><title>Test</title></head><body><article><h1>Hello</h1><p>World content.</p></article></body></html>"
            res = client.post(
                "/api/projects/html-demo/upload",
                data={"files": (io.BytesIO(html_bytes), "article.html")},
                content_type="multipart/form-data",
            )
            self.assertEqual(res.status_code, 200, res.get_json())
            self.assertIn("inputs/article.html", res.get_json()["uploaded"])

    def test_export_cards_and_project_detail_cards_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()
            pdir = root / "projects" / "card-demo"
            pdir.mkdir(parents=True, exist_ok=True)
            _write_script(pdir, num_scenes=2)

            fake_card_mod = types.ModuleType("factory.card_export")

            def fake_export(project_dir, stage_dir, *, aspect="3:4"):
                cards_dir = Path(project_dir) / "output" / "cards"
                cards_dir.mkdir(parents=True, exist_ok=True)
                (cards_dir / "card_01.png").write_bytes(b"\x89PNG\r\n\x1a\n1")
                (cards_dir / "card_02.png").write_bytes(b"\x89PNG\r\n\x1a\n2")
                (Path(project_dir) / "output" / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\nc")
                (Path(project_dir) / "output" / "cards_pack.zip").write_bytes(b"PK\x03\x04")
                return {
                    "aspect": aspect,
                    "width": 1080,
                    "height": 1440,
                    "cover_path": "output/cover.png",
                    "cards": ["output/cards/card_01.png", "output/cards/card_02.png"],
                    "zip_path": "output/cards_pack.zip",
                    "count": 2,
                }

            fake_card_mod.export_knowledge_cards = fake_export
            with patch.dict(sys.modules, {"factory.card_export": fake_card_mod}):
                res = client.post("/api/projects/card-demo/export-cards", json={"aspect": "3:4"})
                self.assertEqual(res.status_code, 200, res.get_json())
                self.assertEqual(res.get_json()["count"], 2)
                self.assertEqual(res.get_json()["zip_path"], "output/cards_pack.zip")

            # Invalid aspect -> 400
            self.assertEqual(client.post("/api/projects/card-demo/export-cards", json={"aspect": "4:3"}).status_code, 400)

            # _project_detail exposes cards_pack and nested card PNG is servable
            detail = client.get("/api/projects/card-demo").get_json()
            self.assertIsNotNone(detail["cards_pack"])
            self.assertEqual(detail["cards_pack"]["count"], 2)
            self.assertEqual(detail["cards_pack"]["zip_path"], "output/cards_pack.zip")
            file_res = client.get("/api/projects/card-demo/files/output/cards/card_01.png")
            self.assertEqual(file_res.status_code, 200)
            file_res.close()

    def test_scene_diagnostics_surfaces_slow_visual_pace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()
            pdir = root / "projects" / "pace-demo"
            (pdir / "output").mkdir(parents=True, exist_ok=True)
            _write_script(pdir, num_scenes=2)
            (pdir / "output" / "qa_report.json").write_text(
                json.dumps(
                    {
                        "passed": True,
                        "checks": {
                            "visual_pace": {
                                "passed": True,
                                "status": "slow_pace_warning",
                                "max_static_sec": 9.0,
                                "weak_segments": [
                                    {"start_sec": 1, "end_sec": 10, "duration_sec": 9.0, "scene_id": "s02"}
                                ],
                            }
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            detail = client.get("/api/projects/pace-demo").get_json()
            s2_diags = detail["scene_diagnostics"].get("s02", [])
            self.assertTrue(any(d["code"] == "slow_visual_pace" and d["level"] == "warn" for d in s2_diags))
            self.assertIn("s02", detail["needs_attention_scene_ids"])

    def test_stage1_has_no_duplicate_visual_style_selectors(self):
        html = (REPO_ROOT / "factory" / "web" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('id="ctrl-md-theme"', html)
        self.assertNotIn('id="ctrl-draft-theme"', html)
        self.assertIn('id="ingest-url-input"', html)
        self.assertIn('id="btn-import-url"', html)
        self.assertIn('id="btn-rehearse-words"', html)
        self.assertIn('id="rehearse-dialog"', html)
        self.assertIn('id="btn-export-cards"', html)
        self.assertIn('id="btn-mute-review"', html)


if __name__ == "__main__":
    unittest.main()
