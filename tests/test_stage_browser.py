import tempfile
from io import BytesIO
import unittest
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import Error as PlaywrightError, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
CHROME = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')


class TestStageBrowser(unittest.TestCase):
    def test_templates_seek_and_deck_layout(self):
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
            image = Path(tmp) / 'slide.png'
            Image.new('RGB', (400, 300), (36, 99, 235)).save(image)
            scenes = [
                {'template': 'slide_deck', 'slide_image': image.as_uri(), 'framing': 'safe'},
                {'template': 'hero', 'tag': 'OPENING', 'title': '开场', 'subtitle': '副标题'},
                {'template': 'section', 'chapter_number': '01', 'title': '章节', 'chapters': ['章节', '结尾']},
                {'template': 'bullets', 'title': '要点', 'items': [{'title': '一'}, {'title': '二'}]},
                {'template': 'split_media', 'title': '图文', 'media_path': image.as_uri(), 'media_side': 'left', 'media_caption': '配图', 'items': [{'title': '一'}, {'title': '二'}]},
                {'template': 'flow', 'title': '流程', 'items': [{'title': '一'}, {'title': '二'}]},
                {'template': 'comparison', 'title': '对比', 'left_title': '旧', 'right_title': '新', 'rows': [{'dimension': '速度', 'left': '慢', 'right': '快'}]},
                {'template': 'quote_code', 'title': '代码', 'code': 'first\nsecond', 'notes': ['注解']},
                {'template': 'summary', 'title': '总结', 'items': [{'title': '指标', 'value': '99%', 'detail': '说明'}]},
            ]
            timeline = {'duration_ms': 4000, 'beats': [
                {'beat_index': 0, 'reveal_index': 0, 'spotlight': {'x': 20, 'y': 20, 'w': 40, 'h': 40}, 'highlight_lines': [1], 'local_start_ms': 200, 'local_end_ms': 2000, 'anim_end_ms': 650},
                {'beat_index': 1, 'reveal_index': 1, 'spotlight': {'x': 50, 'y': 30, 'w': 20, 'h': 20}, 'highlight_lines': [2], 'local_start_ms': 2000, 'local_end_ms': 3800, 'anim_end_ms': 2450},
            ], 'subtitles': [
                {'text': '第一句', 'local_start_ms': 200, 'local_end_ms': 1900},
                {'text': '第二句', 'local_start_ms': 2000, 'local_end_ms': 3700},
            ]}
            options = {'headless': True}
            if CHROME.exists():
                options['executable_path'] = str(CHROME)
            browser = playwright.chromium.launch(**options)
            page = browser.new_page(viewport={'width': 1920, 'height': 1080}, device_scale_factor=1)
            errors = []
            page.on('pageerror', lambda err: errors.append(str(err)))
            page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
            page.goto((ROOT / 'stage/index.html').as_uri(), wait_until='load')
            try:
                for aspect, width, height in [('16:9', 1920, 1080), ('9:16', 1080, 1920)]:
                    page.set_viewport_size({'width': width, 'height': height})
                    page.evaluate('cfg => __setupStage(cfg)', {'width': width, 'height': height, 'aspect_ratio': aspect, 'theme': 'tech-dark', 'burn_subtitles': True, 'total_scenes': len(scenes)})
                    for idx, scene in enumerate(scenes):
                        with self.subTest(aspect=aspect, template=scene['template']):
                            page.evaluate('a => __loadScene(a.scene, a.timeline, a.idx)', {'scene': scene, 'timeline': timeline, 'idx': idx})
                            page.evaluate('''() => Promise.all([...document.images].map(i => i.decode()))''')
                            page.evaluate('__seek(1000)')
                            self.assertEqual(page.locator('#subtitle-pill').inner_text(), '第一句')
                            before = page.screenshot(animations='disabled')
                            before_dom = page.locator('#stage-root').evaluate('(el) => el.outerHTML')
                            page.evaluate('__seek(2600)')
                            self.assertEqual(page.locator('#subtitle-pill').inner_text(), '第二句')
                            self.assert_template_content(page, scene)
                            if scene['template'] in ('bullets', 'split_media', 'flow'):
                                self.assertEqual(page.locator('.anim-item.is-active').count(), 1)
                                self.assertEqual(page.locator('.anim-item.is-active').get_attribute('data-idx'), '1')
                            if scene['template'] == 'quote_code':
                                self.assertEqual(page.locator('.code-line.is-hl').get_attribute('data-line'), '2')
                            page.evaluate('__seek(1000)')
                            self.assertEqual(before_dom, page.locator('#stage-root').evaluate('(el) => el.outerHTML'))
                            after = page.screenshot(animations='disabled')
                            diff = ImageChops.difference(Image.open(BytesIO(before)).convert('RGB'), Image.open(BytesIO(after)).convert('RGB'))
                            self.assertLessEqual(max(channel[1] for channel in diff.getextrema()), 4)
                            page.evaluate('__seek(1900)')
                            self.assertFalse(page.locator('#subtitle-pill').is_visible())
                            if scene['template'] == 'slide_deck':
                                self.assert_deck(page, width, height)
                    page.evaluate('cfg => __setupStage(cfg)', {'theme': 'biz-light', 'burn_subtitles': False})
                    self.assertFalse(page.locator('#subtitle-band').is_visible())
                    page.evaluate('cfg => __setupStage(cfg)', {'theme': 'warm-paper', 'burn_subtitles': True})
                    page.evaluate('a => __loadScene(a.scene, a.timeline, 0)', {'scene': {**scenes[0], 'framing': 'full'}, 'timeline': timeline})
                    self.assertEqual(page.locator('#scene-canvas').bounding_box()['height'], height)
                    # Quote mode exercises the alternative branch of quote_code.
                    page.evaluate('a => __loadScene(a.scene, a.timeline, 0)', {'scene': {'template': 'quote_code', 'quote': '<金句>', 'author': '作者'}, 'timeline': timeline})
                    self.assertIn('<金句>', page.locator('.quote-card').inner_text())
                    self.assertIn('作者', page.locator('.quote-card').inner_text())

                    # Dense bullets & 22-line code must auto-fit cleanly with zero subtitle overlap
                    dense_bullets = {
                        'template': 'bullets',
                        'title': '超长多卡片防溢出测试',
                        'items': [{'title': f'核心要点 {i}', 'detail': '这是一段较长的说明文字，用于验证自动缩放保护不会撞进字幕区。'} for i in range(1, 7)],
                    }
                    dense_timeline = {
                        'duration_ms': 6000,
                        'beats': [
                            {'beat_index': i, 'reveal_index': i, 'local_start_ms': 200 + i * 900, 'local_end_ms': 1100 + i * 900, 'anim_end_ms': 550 + i * 900}
                            for i in range(6)
                        ],
                        'subtitles': timeline['subtitles'],
                    }
                    page.evaluate('a => __loadScene(a.scene, a.timeline, 0)', {'scene': dense_bullets, 'timeline': dense_timeline})
                    page.evaluate('__seek(1000)')
                    audit_bullets = page.evaluate('() => window.__auditLayout()')
                    self.assertTrue(audit_bullets['ok'], audit_bullets)
                    self.assertTrue(audit_bullets['coverage']['ok'], audit_bullets)
                    self.assertFalse(audit_bullets['subtitle_overlap'])

                    long_code = {
                        'template': 'quote_code',
                        'title': '长代码自动缩字测试',
                        'code': '\n'.join(f'line_{i:02d} = compute_value({i})  # comment' for i in range(1, 23)),
                        'notes': ['代码自动缩放不裁切'],
                    }
                    page.evaluate('a => __loadScene(a.scene, a.timeline, 0)', {'scene': long_code, 'timeline': timeline})
                    page.evaluate('__seek(1000)')
                    audit_code = page.evaluate('() => window.__auditLayout()')
                    self.assertTrue(audit_code['ok'], audit_code)

                    for scene in (*scenes, {**scenes[0], 'framing': 'full'}):
                        with self.subTest(aspect=aspect, subtitle_template=scene['template'], framing=scene.get('framing')):
                            self.assert_subtitle_fits_or_fails(page, scene, width, height)
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def assert_deck(self, page, width, height):
        canvas = page.locator('#scene-canvas').bounding_box()
        band = page.locator('#subtitle-band').bounding_box()
        self.assertAlmostEqual(canvas['height'], height * .88, delta=1)
        self.assertAlmostEqual(band['y'], height * .88, delta=1)
        page.evaluate('__seek(1000)')
        geometry = page.evaluate('''() => {
            const img = document.querySelector('.deck-img-box img');
            const b = img.getBoundingClientRect(), spot = document.querySelector('#deck-spotlight').getBoundingClientRect();
            const scale = Math.min(b.width / img.naturalWidth, b.height / img.naturalHeight);
            return {x: b.x + (b.width - img.naturalWidth * scale) / 2,
                    y: b.y + (b.height - img.naturalHeight * scale) / 2,
                    w: img.naturalWidth * scale, h: img.naturalHeight * scale,
                    sx: spot.x, sy: spot.y, sw: spot.width, sh: spot.height};
        }''')
        self.assertAlmostEqual(geometry['sx'], geometry['x'] + geometry['w'] * .2, delta=1)
        self.assertAlmostEqual(geometry['sy'], geometry['y'] + geometry['h'] * .2, delta=1)
        self.assertAlmostEqual(geometry['sw'], geometry['w'] * .4, delta=1)
        self.assertAlmostEqual(geometry['sh'], geometry['h'] * .4, delta=1)
    def assert_template_content(self, page, scene):
        selectors = {
            'hero': [('.scene-tag', 'OPENING'), ('.hero-title', '开场'), ('.hero-subtitle', '副标题')],
            'section': [('.chapter-big-num', '01'), ('.chapter-pill.is-current', '章节'), ('.chapter-pills', '结尾')],
            'bullets': [('.scene-title', '要点'), ('.bullets-list', '一'), ('.bullets-list', '二')],
            'split_media': [('.scene-title', '图文'), ('.media-caption', '配图'), ('.bullets-list', '二')],
            'flow': [('.scene-title', '流程'), ('.flow-track', 'STEP 01'), ('.flow-track', '二')],
            'comparison': [('.cmp-table', '旧'), ('.cmp-table', '新'), ('.cmp-table', '速度'), ('.cmp-table', '慢'), ('.cmp-table', '快')],
            'quote_code': [('.code-box', 'first'), ('.code-box', 'second'), ('.bullets-list', '注解')],
            'summary': [('.metric-card', '99%'), ('.metric-card', '指标'), ('.metric-card', '说明')],
        }
        if scene['template'] in ('slide_deck', 'split_media'):
            image = page.locator('#scene-canvas img')
            self.assertTrue(image.evaluate('(img) => img.complete && img.naturalWidth === 400 && img.naturalHeight === 300'))
            self.assertEqual(image.get_attribute('src'), scene.get('slide_image', scene.get('media_path')))
        for selector, expected in selectors.get(scene['template'], []):
            self.assertIn(expected, page.locator(selector).inner_text())

    def assert_subtitle_fits_or_fails(self, page, scene, width, height):
        long_text = '长字幕测试' * 12 + 'ABCDEFGHIJ' * 3
        impossible = '无法容纳' * 3000
        timeline = {'duration_ms': 4000, 'beats': [], 'subtitles': [
            {'index': 1, 'text': long_text, 'local_start_ms': 200, 'local_end_ms': 1800},
            {'index': 2, 'text': impossible, 'local_start_ms': 2000, 'local_end_ms': 3800},
        ]}
        page.evaluate('a => __loadScene(a.scene, a.timeline, 0)', {'scene': {**scene, 'id': 'subtitle_check'}, 'timeline': timeline})
        page.evaluate('__seek(1000)')
        pill = page.locator('#subtitle-pill')
        self.assertEqual(pill.inner_text(), long_text)
        dimensions = pill.evaluate('''el => {
            const p = el.getBoundingClientRect(), b = el.parentElement.getBoundingClientRect();
            return {p: {x:p.x, y:p.y, right:p.right, bottom:p.bottom},
                    b: {x:b.x, y:b.y, right:b.right, bottom:b.bottom},
                    sw:el.scrollWidth, cw:el.clientWidth, sh:el.scrollHeight, ch:el.clientHeight};
        }''')
        p, b = dimensions['p'], dimensions['b']
        self.assertGreaterEqual(p['x'], max(0, b['x']) - .1)
        self.assertGreaterEqual(p['y'], max(0, b['y']) - .1)
        self.assertLessEqual(p['right'], min(width, b['right']) + .1)
        self.assertLessEqual(p['bottom'], min(height, b['bottom']) + .1)
        self.assertLessEqual(dimensions['sw'], dimensions['cw'])
        self.assertLessEqual(dimensions['sh'], dimensions['ch'])
        with self.assertRaisesRegex(PlaywrightError, '字幕无法完整放入安全区.*subtitle_check.*字幕 2'):
            page.evaluate('__seek(2600)')
        self.assertFalse(pill.is_visible())
        page.evaluate('__seek(1000)')
        self.assertEqual(pill.inner_text(), long_text)
        page.evaluate('() => { __setupStage({burn_subtitles:false}); __seek(2600); }')
        self.assertFalse(pill.is_visible())
        page.evaluate('() => __setupStage({burn_subtitles:true})')


if __name__ == '__main__':
    unittest.main()
