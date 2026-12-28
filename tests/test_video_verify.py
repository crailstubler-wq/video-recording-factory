import importlib.util
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).parents[1] / ".agents/skills/video-verify/scripts/verify_video.py"

def ff(*args):
    subprocess.run(["ffmpeg","-y","-v","error",*map(str,args)],check=True,capture_output=True)

@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg required")
class Gate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = pathlib.Path(cls.tmp.name)
        cls.reference=cls.root/"reference.wav"
        ff("-f","lavfi","-i","sine=frequency=440:sample_rate=16000:duration=2",cls.reference)
        cls.expected=cls.root/"expected.srt"
        cls.expected.write_text("1\n00:00:00,000 --> 00:00:01,000\n第一句\n\n2\n00:00:01,000 --> 00:00:02,000\n第二句\n",encoding="utf-8")
        cls.ok=cls.root/"ok.mp4"
        ff("-f","lavfi","-i","testsrc2=size=80x48:rate=10:duration=2","-i",cls.reference,"-c:v","libx264","-c:a","aac","-shortest",cls.ok)
        cls.tone=cls.root/"tone.mp4"
        ff("-i",cls.ok,"-f","lavfi","-i","sine=frequency=1000:sample_rate=16000:duration=2","-map","0:v","-map","1:a","-c:v","copy","-c:a","aac","-shortest",cls.tone)
        cls.mute=cls.root/"mute.mp4"
        ff("-i",cls.ok,"-map","0:v","-c","copy",cls.mute)
        cls.silent=cls.root/"silent.mp4"
        ff("-i",cls.ok,"-f","lavfi","-i","anullsrc=r=16000:cl=mono","-map","0:v","-map","1:a","-c:v","copy","-c:a","aac","-shortest",cls.silent)
        cls.final=cls.root/"final.srt"
        cls.final.write_text(cls.expected.read_text(),encoding="utf-8")
        cls.changed=cls.root/"changed.srt"
        cls.changed.write_text(cls.expected.read_text().replace("第二句","错误句"),encoding="utf-8")
        cls.shifted=cls.root/"shifted.srt"
        cls.shifted.write_text(cls.expected.read_text().replace("00:00:01,000","00:00:01,500"),encoding="utf-8")
    @classmethod
    def tearDownClass(cls): cls.tmp.cleanup()
    def run_gate(self,video,srt=None):
        self.assertTrue(SCRIPT.is_file(),"verify-video implementation missing")
        p=subprocess.run(["python3",str(SCRIPT),"--video",str(video),"--srt",str(srt or self.final),"--expected-srt",str(self.expected),"--reference-audio",str(self.reference)],capture_output=True,text=True)
        return p.returncode,json.loads(p.stdout)
    def test_matching_reference_technical_only(self):
        rc,r=self.run_gate(self.ok);self.assertEqual(rc,0);self.assertEqual(r["status"],"TECHNICAL_PASS_REVIEW_REQUIRED");self.assertFalse(r["publish_ready"])
    def test_effects_only_fails(self):
        rc,r=self.run_gate(self.tone);self.assertNotEqual(rc,0);self.assertEqual(r["status"],"FAIL")
    def test_no_audio_stream_fails(self):
        rc,r=self.run_gate(self.mute);self.assertNotEqual(rc,0);self.assertEqual(r["status"],"FAIL")
    def test_silent_audio_stream_fails(self):
        rc,r=self.run_gate(self.silent);self.assertNotEqual(rc,0);self.assertEqual(r["status"],"FAIL")
    def test_subtitle_text_change_fails(self):
        rc,r=self.run_gate(self.ok,self.changed);self.assertNotEqual(rc,0)
    def test_same_subtitle_file_fails(self):
        rc,r=self.run_gate(self.ok,self.expected);self.assertNotEqual(rc,0)
    def test_subtitle_timing_change_fails(self):
        rc,r=self.run_gate(self.ok,self.shifted);self.assertNotEqual(rc,0)
