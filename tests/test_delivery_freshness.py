import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.schema import load_script, save_script
from factory.stage_gate import _inspect_script
from factory.web.server import create_app
from test_phase_b_web_features import _write_script


class TestDeliveryFreshness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.project = root / "projects" / "freshness"
        self.output = self.project / "output"
        self.output.mkdir(parents=True)
        _write_script(self.project)
        (root / "stage").mkdir()
        (root / "stage" / "index.html").touch()
        self.client = create_app(root_dir=root).test_client()
        self.url = "/api/projects/freshness"

    def view(self, *, summary=False):
        if summary:
            return self.client.get("/api/projects").get_json()["projects"][0]
        return self.client.get(self.url).get_json()

    def test_script_edit_flags_old_video_and_subtitle_but_preserves_downloads(self):
        _, _, script_hash, voice_hash = _inspect_script(self.project)
        (self.output / "freshness.mp4").write_bytes(b"mp4")
        (self.output / "freshness.srt").write_bytes(b"srt")
        (self.output / "qa_report.json").write_text(json.dumps({
            "passed": True, "script_hash": script_hash, "voice_hash": voice_hash,
        }))
        self.view(summary=True)  # Populate the persistent summary cache.
        path = self.project / "script.yaml"
        script = load_script(path)
        script.scenes[0].title = "新版标题"
        save_script(script, path)

        for project in (self.view(), self.view(summary=True)):
            self.assertEqual(project.get("video_status"), "stale")
            self.assertEqual(project.get("subtitle_status"), "stale")
            self.assertEqual(project.get("qa_status"), "stale")
            self.assertIsNone(project["qa_passed"])
        for filename in ("freshness.mp4", "freshness.srt"):
            with self.client.get(f"{self.url}/files/output/{filename}?download=1") as response:
                self.assertEqual(response.status_code, 200)

    def test_hashless_project_is_downloadable_with_unknown_freshness(self):
        (self.output / "freshness.mp4").write_bytes(b"mp4")
        (self.output / "cards_pack.zip").write_bytes(b"legacy")
        (self.output / "qa_report.json").write_text('{"passed": true}')
        detail = self.view()
        self.assertEqual(detail.get("video_status"), "unknown")
        self.assertEqual(detail.get("qa_status"), "unknown")
        self.assertEqual(detail.get("cards_status"), "unknown")
        self.assertTrue(detail["stage_state"]["all_completed"])
        self.assertEqual(detail["outputs"]["burned_mp4"], "output/freshness.mp4")
        self.assertEqual(detail["cards_pack"]["zip_path"], "output/cards_pack.zip")

    def test_summary_cache_notices_new_and_removed_legacy_subtitle_and_cards(self):
        self.assertEqual(self.view(summary=True).get("cards_status"), "missing")
        (self.output / "freshness.srt").write_bytes(b"srt")
        (self.output / "cards_pack.zip").write_bytes(b"old")
        summary = self.view(summary=True)
        self.assertEqual(summary.get("subtitle_status"), "unknown")
        self.assertEqual(summary.get("cards_status"), "unknown")
        (self.output / "cards_pack.zip").unlink()
        self.assertEqual(self.view(summary=True).get("cards_status"), "missing")

    def test_legacy_qa_with_known_hashes_surfaces_advisory_checks(self):
        _, _, script_hash, voice_hash = _inspect_script(self.project)
        (self.output / "freshness.mp4").write_bytes(b"mp4")
        (self.output / "qa_report.json").write_text(json.dumps({
            "passed": True, "script_hash": script_hash, "voice_hash": voice_hash,
            "checks": {"duration_target": {"passed": True, "warnings": ["时长偏差"]}},
        }))
        detail = self.view()
        self.assertEqual(detail.get("qa_status"), "warning")
        self.assertTrue(detail["qa_passed"])


    @staticmethod
    def render_stub(project_dir, stage_index, script, cards_dir, aspect, check_cancelled):
        card = cards_dir / "card_01.png"
        card.write_bytes(b"sample card")
        return [card]

    def wait_task(self, task_id):
        for _ in range(100):
            task = self.client.get(f"/api/tasks/{task_id}").get_json()
            if task["status"] not in {"queued", "running"}:
                return task
            time.sleep(0.02)
        self.fail("card export did not finish")

    def test_async_export_is_current_and_material_change_invalidates_warm_summary(self):
        inputs = self.project / "inputs"
        inputs.mkdir()
        source = inputs / "image.png"
        source.write_bytes(b"original")
        with patch("factory.card_export._render_cards", side_effect=self.render_stub):
            response = self.client.post(f"{self.url}/export-cards", json={"async": True, "aspect": "9:16"})
            self.assertEqual(response.status_code, 202)
            task = response.get_json()
            self.assertEqual(task["kind"], "card_export")
            done = self.wait_task(task["id"])
        self.assertEqual(done["status"], "succeeded", done)
        self.assertEqual(done["outputs"]["cards_status"], "current")
        self.assertEqual(self.view()["cards_pack"]["aspect"], "9:16")
        self.assertEqual(self.view(summary=True)["cards_status"], "current")
        source.write_bytes(b"changed in place")
        self.assertEqual(self.view(summary=True)["cards_status"], "stale")
        self.assertEqual(self.view()["cards_pack"]["zip_path"], "output/cards_pack.zip")

    def test_cancelled_async_export_preserves_previous_pack(self):
        zip_path = self.output / "cards_pack.zip"
        zip_path.write_bytes(b"previous pack")
        started = threading.Event()
        resume = threading.Event()

        def slow_render(*args):
            started.set()
            if not resume.wait(3):
                raise TimeoutError("test did not release renderer")
            return self.render_stub(*args)

        with patch("factory.card_export._render_cards", side_effect=slow_render):
            task = self.client.post(f"{self.url}/export-cards", json={"async": True}).get_json()
            try:
                self.assertTrue(started.wait(2))
                self.client.post(f"/api/tasks/{task['id']}/cancel")
            finally:
                resume.set()
            self.assertEqual(self.wait_task(task["id"])["status"], "cancelled")
        self.assertEqual(zip_path.read_bytes(), b"previous pack")


if __name__ == "__main__":
    unittest.main()
