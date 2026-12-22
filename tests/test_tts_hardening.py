import base64
import io
import json
import multiprocessing
import os
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from factory.config import FactoryConfig, ResolvedVoice
from factory.tts.base import TTSProvider, is_valid_wav, write_pcm16_to_wav
from factory.tts.volc_clone import clone_personal_voice, validate_custom_speaker_id
from factory.tts.volcengine import VolcengineTTSProvider


def wav_bytes():
    out = io.BytesIO()
    with wave.open(out, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b'\x01\x10' * 500)
    return out.getvalue()


class CountingProvider(TTSProvider):
    def _synthesize_to_wav(self, text, dst_wav):
        with (self.cache_dir / 'calls').open('a') as f:
            f.write('call\n')
        time.sleep(0.15)
        write_pcm16_to_wav(b'\x01\x10' * 500, dst_wav)


def synth_worker(directory, start, queue):
    try:
        provider = CountingProvider(Path(directory), ResolvedVoice(profile='x', provider='test', voice='v'))
        start.wait()
        queue.put(str(provider.synthesize('same')))
    except Exception as exc:
        queue.put(repr(exc))


def response(body, status=200):
    obj = MagicMock()
    obj.status_code = status
    obj.headers = {}
    obj.json.return_value = body
    return obj


class HardeningTests(unittest.TestCase):
    def test_process_lock_rechecks_cache_and_repairs_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = multiprocessing.get_context('spawn')
            event = ctx.Event()
            queue = ctx.Queue()
            processes = [ctx.Process(target=synth_worker, args=(tmp, event, queue)) for _ in range(4)]
            for p in processes:
                p.start()
            event.set()
            results = [queue.get(timeout=20) for _ in processes]
            for p in processes:
                p.join(20)
                self.assertEqual(p.exitcode, 0)
            self.assertEqual(len(set(results)), 1)
            self.assertTrue(is_valid_wav(Path(results[0])))
            self.assertEqual((Path(tmp) / 'calls').read_text().count('call'), 1)
            Path(results[0]).write_bytes(b'bad' * 100)
            provider = CountingProvider(Path(tmp), ResolvedVoice(profile='x', provider='test', voice='v'))
            self.assertTrue(is_valid_wav(provider.synthesize('same')))
            self.assertEqual((Path(tmp) / 'calls').read_text().count('call'), 2)

    def test_speed_and_invalid_wavs(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice = ResolvedVoice(profile='x', provider='test', voice='v')
            a = CountingProvider(Path(tmp), voice, 1.001)
            b = CountingProvider(Path(tmp), voice, 1.002)
            self.assertNotEqual(a.cache_path_for('hello'), b.cache_path_for('hello'))
            path = Path(tmp) / 'broken.wav'
            path.write_bytes(wav_bytes()[:-10])
            self.assertFalse(is_valid_wav(path))
            with patch.object(a, '_synthesize_to_wav', side_effect=lambda _, p: p.write_bytes(b'x' * 200)):
                with self.assertRaises(RuntimeError):
                    a.synthesize('bad')
            self.assertFalse(a.cache_path_for('bad').exists())

    def test_incomplete_volc_stream_never_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.env').write_text('VOLC_API_KEY=fake\n')
            cfg = FactoryConfig.from_root(root)
            p = VolcengineTTSProvider(root / 'cache', cfg.resolve_voice(profile='pro'), 1, cfg)
            stream = MagicMock()
            stream.status_code = 200
            stream.headers = {}
            stream.iter_lines.return_value = [json.dumps({'code': 0, 'data': base64.b64encode(b'\x01\x10' * 100).decode()})]
            stream.__enter__.return_value = stream
            with patch.object(p.client, 'stream', return_value=stream) as call:
                with self.assertRaisesRegex(ValueError, '完成标记'):
                    p.synthesize('unfinished')
                self.assertEqual(call.call_count, 1)
            self.assertFalse(p.cache_path_for('unfinished').exists())
            p.close()

    def test_custom_id_official_reservations(self):
        for cid in ['DiT_voice123', 'BVvoice123', 'zh_voice123', 'moon_voice123', 'test_bigtts_cc', 'name_voice_tob', 'custom_voice_1\n', ' custom_voice1']:
            with self.subTest(cid=cid), self.assertRaises(ValueError):
                validate_custom_speaker_id(cid)
        for cid in ['custom_voice01', 'ZH_voice123', 'studio_voice01']:
            self.assertEqual(validate_custom_speaker_id(cid), cid)

    def test_registration_status_and_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.env').write_text('VOLC_API_KEY=fake\n')
            sample = root / 'sample.wav'
            sample.write_bytes(wav_bytes())
            cfg = FactoryConfig.from_root(root)
            for status in (0, 3, 5, '2', True):
                with self.subTest(status=status), patch('httpx.post', return_value=response({'status': status})):
                    with self.assertRaises(RuntimeError):
                        clone_personal_voice(cfg, sample, alias='voice', speaker_id='S_123')
            # Training in progress (status=1) polls /get_voice without re-uploading audio
            with patch('factory.tts.volc_clone.time.sleep') as sleep, patch(
                'httpx.post',
                side_effect=[
                    response({'status': 1, 'speaker_id': 'S_123'}),
                    response({'status': 1}),
                    response({'status': 2}),
                ],
            ) as post:
                entry = clone_personal_voice(cfg, sample, alias='voice', speaker_id='S_123')
                self.assertEqual(entry['speaker_id'], 'S_123')
                self.assertEqual([c.args[0].rsplit('/', 1)[-1] for c in post.call_args_list],
                                 ['voice_clone', 'get_voice', 'get_voice'])
                self.assertEqual(sleep.call_count, 1)
            # Polling past deadline raises TimeoutError with recovery notice and never re-uploads
            clock = iter([0.0, 0.0, 100.0, 100.0])
            with patch('factory.tts.volc_clone.time.monotonic', side_effect=lambda: next(clock)), \
                 patch('factory.tts.volc_clone.time.sleep'), \
                 patch('httpx.post', side_effect=[response({'status': 1}), response({'status': 1})]) as post:
                with self.assertRaisesRegex(TimeoutError, '暂勿重新上传训练'):
                    clone_personal_voice(cfg, sample, alias='voice_timeout', speaker_id='S_timeout')
                self.assertEqual([c.args[0].rsplit('/', 1)[-1] for c in post.call_args_list],
                                 ['voice_clone', 'get_voice'])
            self.assertIsNone(cfg.registry.find_by_speaker_id('S_timeout'))
            # Transient query timeout retries cleanly; HTTP error fails fast without registering
            with patch('factory.tts.volc_clone.time.sleep'), patch(
                'httpx.post',
                side_effect=[response({'status': 1, 'speaker_id': 'S_retry'}), httpx.ReadTimeout('slow'), response({'status': 4})],
            ) as post:
                entry = clone_personal_voice(cfg, sample, alias='voice_retry', speaker_id='S_retry')
                self.assertEqual(entry['speaker_id'], 'S_retry')
                self.assertEqual(post.call_count, 3)
            with patch('httpx.post', side_effect=[response({'status': 1}), httpx.ConnectError('down')]):
                with self.assertRaisesRegex(RuntimeError, '状态查询失败'):
                    clone_personal_voice(cfg, sample, alias='voice_err', speaker_id='S_err')
            self.assertIsNone(cfg.registry.find_by_speaker_id('S_err'))
            with patch('httpx.post', side_effect=[response({'status': 1}), response({'status': 3})]):
                with self.assertRaisesRegex(RuntimeError, 'status=3'):
                    clone_personal_voice(cfg, sample, alias='voice_fail', speaker_id='S_fail')
            self.assertIsNone(cfg.registry.find_by_speaker_id('S_fail'))
            with patch('httpx.post', return_value=response({'status': 4, 'speaker_id': 'S_123'})):
                entry = clone_personal_voice(cfg, sample, alias='voice', speaker_id='S_123')
                self.assertEqual(entry['speaker_id'], 'S_123')
            body = {'status': 2, 'speaker_id': 'S_123', 'speaker_status': [{'model_type': 5, 'demo_audio': 'https://example.com/demo'}]}
            for content, expected in [(b'RIFFnot audio', False), (wav_bytes(), True)]:
                download = MagicMock(status_code=200, content=content)
                with patch('httpx.post', side_effect=[response({}), response(body)]), patch('httpx.get', return_value=download):
                    entry = clone_personal_voice(cfg, sample, alias='voice', speaker_id='S_123')
                self.assertEqual(bool(entry['demo_audio_path']), expected)
                if expected:
                    self.assertTrue(is_valid_wav(Path(entry['demo_audio_path'])))


if __name__ == '__main__':
    unittest.main()
