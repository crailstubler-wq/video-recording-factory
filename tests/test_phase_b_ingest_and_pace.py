import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from factory.ai_director import _build_director_prompt, _sanitize_ai_scenes
from factory.ingest import DOC_EXTS, extract_text_from_file, ingest_project_inputs
from factory.qa import run_qa_checks
from factory.schema import TimelineManifest
from factory.web_extract import extract_html_article, fetch_and_extract_url


SAMPLE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>大模型架构解析</title>
  <meta property="og:title" content="大模型推理架构解析">
  <meta name="author" content="张三, 李四">
  <meta property="article:published_time" content="2026-12-20T10:00:00Z">
  <style>.ad { display: block; }</style>
  <script>window.__evil = 1; console.log("strip me");</script>
</head>
<body>
  <nav><a href="/home">首页导航噪音</a></nav>
  <header>顶部全站横幅噪音</header>
  <main>
    <article>
      <h1>大模型推理架构解析</h1>
      <p>本文拆解 KV Cache 与并发调度的核心设计。</p>
      <h2>关键优化手段</h2>
      <ul>
        <li>PagedAttention 减少显存碎片</li>
        <li>Continuous Batching 提升吞吐量</li>
      </ul>
      <blockquote>好的调度器决定吞吐上限。</blockquote>
      <pre><code class="language-python">def schedule(batch):
    return sorted(batch, key=lambda x: x.priority)</code></pre>
      <img src="/assets/kv-cache.png" alt="KV Cache 示意图">
      <aside>侧边栏广告噪音</aside>
    </article>
  </main>
  <footer>版权页脚噪音 © 2026</footer>
</body>
</html>
"""


def _make_video_fixture(root: Path, *, duration_sec: int = 10, animated: bool = False):
    output_dir = root / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = output_dir / f"{root.name}.mp4"
    video_src = (
        f"testsrc2=size=160x90:rate=30:duration={duration_sec}"
        if animated
        else f"color=c=0x1e293b:s=160x90:r=30:d={duration_sec}"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            video_src,
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=48000:duration={duration_sec}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            str(mp4_path),
        ],
        check=True,
    )
    total_ms = duration_sec * 1000
    manifest = TimelineManifest.model_validate(
        {
            "fps": 30,
            "width": 160,
            "height": 90,
            "total_samples": duration_sec * 24000,
            "total_duration_ms": total_ms,
            "total_frames": duration_sec * 30,
            "scenes": [
                {
                    "scene_id": "s01",
                    "scene_index": 0,
                    "start_sample": 0,
                    "end_sample": duration_sec * 24000,
                    "start_ms": 0,
                    "end_ms": total_ms,
                    "duration_ms": total_ms,
                    "frame_count": duration_sec * 30,
                    "audio_path": "work/scenes_audio/s01.wav",
                    "beats": [{"beat_id": "b1", "beat_index": 0, "local_start_ms": 100, "local_end_ms": total_ms - 100, "anim_end_ms": 580}],
                    "subtitles": [
                        {
                            "index": 1,
                            "text": "节奏检测字幕",
                            "local_start_ms": 100,
                            "local_end_ms": total_ms - 100,
                            "global_start_ms": 100,
                            "global_end_ms": total_ms - 100,
                        }
                    ],
                }
            ],
        }
    )
    srt_path = output_dir / f"{root.name}.srt"
    srt_path.write_text(f"1\n00:00:00,100 --> 00:00:{duration_sec - 1:02d},900\n节奏检测字幕\n", encoding="utf-8")
    return mp4_path, manifest, srt_path


class TestWebExtractAndIngest(unittest.TestCase):
    def test_extract_html_article_strips_boilerplate_and_keeps_structure(self):
        with patch("factory.web_extract._probe_webxtract", return_value=False):
            art = extract_html_article(SAMPLE_HTML, url="https://example.com/posts/llm")
        self.assertEqual(art["backend"], "python_fallback")
        self.assertEqual(art["title"], "大模型推理架构解析")
        self.assertEqual(art["authors"], ["张三", "李四"])
        self.assertEqual(art["published_at"], "2026-12-20T10:00:00Z")
        self.assertEqual(art["images"], ["https://example.com/assets/kv-cache.png"])
        self.assertEqual(len(art["code_blocks"]), 1)
        self.assertIn("def schedule(batch):", art["code_blocks"][0])
        self.assertIn("## 关键优化手段", art["markdown"])
        self.assertIn("- PagedAttention 减少显存碎片", art["markdown"])
        self.assertIn("> 好的调度器决定吞吐上限。", art["markdown"])
        for noise in ("strip me", "首页导航噪音", "顶部全站横幅噪音", "侧边栏广告噪音", "版权页脚噪音"):
            self.assertNotIn(noise, art["markdown"])
            self.assertNotIn(noise, art["text"])

    def test_fetch_and_extract_url_blocks_ssrf_and_saves_public_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "url-proj"
            pdir.mkdir(parents=True)

            for bad_url in (
                "http://127.0.0.1/admin",
                "http://localhost:8080/api",
                "http://169.254.169.254/latest/meta-data",
                "http://10.0.0.5/secret",
                "http://[::1]/local",
                "file:///etc/passwd",
            ):
                with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                    fetch_and_extract_url(bad_url, pdir)

            # DNS resolving to private IP must also be rejected
            with patch("factory.web_extract.socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.9", 80))]):
                with self.assertRaises(ValueError):
                    fetch_and_extract_url("https://rebind.example.com/post", pdir)

            # Redirect to loopback must be blocked
            redir_resp = MagicMock()
            redir_resp.status_code = 302
            redir_resp.headers = {"location": "http://127.0.0.1/secret"}
            redir_resp.__enter__.return_value = redir_resp
            mock_client = MagicMock()
            mock_client.__enter__.return_value = mock_client
            mock_client.stream.return_value = redir_resp

            public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
            with patch("factory.web_extract.socket.getaddrinfo", return_value=public_dns), \
                 patch("factory.web_extract.httpx.Client", return_value=mock_client):
                with self.assertRaises(ValueError):
                    fetch_and_extract_url("https://example.com/redir", pdir)

            # Successful public HTTP 200 saves sanitized .md inside inputs/
            ok_resp = MagicMock()
            ok_resp.status_code = 200
            ok_resp.headers = {"content-type": "text/html; charset=utf-8"}
            ok_resp.encoding = "utf-8"
            ok_resp.url = "https://example.com/posts/llm"
            ok_resp.iter_bytes.return_value = [SAMPLE_HTML.encode("utf-8")]
            ok_resp.__enter__.return_value = ok_resp
            mock_client.stream.return_value = ok_resp

            with patch("factory.web_extract.socket.getaddrinfo", return_value=public_dns), \
                 patch("factory.web_extract.httpx.Client", return_value=mock_client), \
                 patch("factory.web_extract._probe_webxtract", return_value=False):
                res = fetch_and_extract_url("https://example.com/posts/llm", pdir)

            self.assertEqual(res["url"], "https://example.com/posts/llm")
            self.assertTrue(res["saved_file"].startswith("inputs/"))
            self.assertTrue(res["saved_file"].endswith(".md"))
            saved_path = pdir / res["saved_file"]
            self.assertTrue(saved_path.is_file())
            saved_txt = saved_path.read_text(encoding="utf-8")
            self.assertIn("大模型推理架构解析", saved_txt)
            self.assertIn("PagedAttention 减少显存碎片", saved_txt)
            self.assertNotIn("首页导航噪音", saved_txt)

    def test_ingest_parses_html_file(self):
        self.assertIn(".html", DOC_EXTS)
        self.assertIn(".htm", DOC_EXTS)
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "html-ingest"
            (pdir / "inputs").mkdir(parents=True)
            html_file = pdir / "inputs" / "article.html"
            html_file.write_text(SAMPLE_HTML, encoding="utf-8")

            with patch("factory.web_extract._probe_webxtract", return_value=False):
                extracted = extract_text_from_file(html_file)
                out_md = ingest_project_inputs(pdir)

            self.assertIn("大模型推理架构解析", extracted)
            self.assertNotIn("strip me", extracted)
            context = out_md.read_text(encoding="utf-8")
            self.assertIn("inputs/article.html", context)
            self.assertIn("Continuous Batching", context)
            self.assertNotIn("侧边栏广告噪音", context)


class TestVisualPaceAndDirectorPhaseB(unittest.TestCase):
    def test_qa_visual_pace_detects_static_video_and_passes_animated(self):
        with tempfile.TemporaryDirectory() as tmp:
            static_dir = Path(tmp) / "static-vid"
            _mp4, manifest_s, srt_s = _make_video_fixture(static_dir, duration_sec=10, animated=False)
            rep_static = run_qa_checks(static_dir, manifest_s, srt_s)
            vp_static = rep_static["checks"]["visual_pace"]
            self.assertTrue(vp_static["passed"])
            self.assertEqual(vp_static["status"], "slow_pace_warning")
            self.assertGreaterEqual(vp_static["max_static_sec"], 8)
            self.assertTrue(vp_static["weak_segments"])
            self.assertEqual(vp_static["weak_segments"][0]["scene_id"], "s01")
            self.assertTrue(vp_static["warnings"])

            anim_dir = Path(tmp) / "anim-vid"
            _mp4_a, manifest_a, srt_a = _make_video_fixture(anim_dir, duration_sec=6, animated=True)
            rep_anim = run_qa_checks(anim_dir, manifest_a, srt_a)
            vp_anim = rep_anim["checks"]["visual_pace"]
            self.assertTrue(vp_anim["passed"])
            self.assertEqual(vp_anim["status"], "ok")
            self.assertEqual(vp_anim["weak_segments"], [])

    def test_director_supports_metric_chart_keyword_morph_and_icon_sanitization(self):
        prompt = _build_director_prompt(
            project_name="demo",
            brief="视觉化指标与概念转折",
            style="lecture",
            aspect_ratio="9:16",
            docs=[("inputs/doc.md", "准确率从 62% 提升到 91%。")],
            images=[],
        )
        self.assertIn("18 类动态图文模板", prompt)
        self.assertIn("metric_chart", prompt)

        # Numeric JSON values returned by LLMs for items[].value / rows[] / chapter_number must coerce cleanly
        from factory.schema import VideoScript

        coerced_scenes = _sanitize_ai_scenes(
            [
                {
                    "id": "s16",
                    "template": "metric_chart",
                    "title": "指标对比",
                    "chapter_number": 3,
                    "chart_unit": "%",
                    "items": [
                        {"title": "方案 A", "value": 100, "detail": "满分表现", "badge": 1},
                        {"title": "方案 B", "value": 100.0, "detail": None},
                        {"title": "方案 C", "value": 0, "detail": "基线"},
                    ],
                    "beats": [{"id": "b01", "lines": [{"text": "对比三组方案指标。"}]}],
                },
                {
                    "id": "s17",
                    "template": "comparison",
                    "title": "数值对照",
                    "rows": [{"dimension": "延迟", "left": 1200, "right": 3}],
                    "beats": [{"id": "b01", "lines": [{"text": "延迟显著下降。"}]}],
                },
            ],
            valid_images=set(),
        )
        vs = VideoScript.model_validate({"meta": {"title": "coercion-test"}, "scenes": coerced_scenes})
        self.assertEqual([it.value for it in vs.scenes[0].items], ["100", "100", "0"])
        self.assertEqual(vs.scenes[0].chapter_number, "3")
        self.assertEqual(vs.scenes[1].rows[0].left, "1200")
        self.assertEqual(vs.scenes[1].rows[0].right, "3")
        self.assertIn("keyword_morph", prompt)
        self.assertIn("brain, cpu, shield", prompt)

        cleaned = _sanitize_ai_scenes(
            [
                {
                    "id": "s01",
                    "template": "metric_chart",
                    "title": "指标对比",
                    "icon": "CHART",
                    "chart_unit": "%",
                    "chart_max": "100",
                    "items": [
                        {"title": "基线", "value": "62%", "icon": "clock"},
                        {"title": "优化", "value": "91%", "icon": "<script>xss</script>"},
                    ],
                    "beats": [{"id": "b01", "lines": ["准确率提升至 91%。"]}],
                },
                {
                    "id": "s02",
                    "template": "keyword_morph",
                    "morph_prefix": "大模型并不是在",
                    "morph_from": "检索答案",
                    "morph_to": "预测下一个词",
                    "morph_suffix": "。",
                    "chart_max": -5,
                    "beats": [{"id": "b01", "lines": ["它是在预测下一个词。"]}],
                },
            ],
            valid_images=set(),
            valid_sources={"inputs/doc.md"},
        )
        self.assertEqual([s["template"] for s in cleaned], ["metric_chart", "keyword_morph"])
        self.assertEqual(cleaned[0]["icon"], "chart")
        self.assertEqual(cleaned[0]["chart_max"], 100.0)
        self.assertEqual(cleaned[0]["items"][0]["icon"], "clock")
        self.assertNotIn("icon", cleaned[0]["items"][1])
        self.assertEqual(cleaned[1]["morph_from"], "检索答案")
        self.assertEqual(cleaned[1]["morph_to"], "预测下一个词")
        self.assertNotIn("chart_max", cleaned[1])


if __name__ == "__main__":
    unittest.main()
