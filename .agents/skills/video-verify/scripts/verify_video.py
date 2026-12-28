#!/usr/bin/env python3
"""Fail-closed media gate for narrated clips with a preapproved SRT and reference narration.
Technical pass is NOT semantic, visual, or publication approval.
"""
import argparse
import array
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

RATE = 8000
MIN_CORR = 0.75
AV_TOLERANCE_MS = 100
MAX_SECONDS = 900
STAMP = r"(\d{2}:\d{2}:\d{2},\d{3})"
CUE = re.compile(r"^(\d+)\n" + STAMP + r" --> " + STAMP + r"\n(.+)$", re.S)

def run(*args):
    p = subprocess.run(args, capture_output=True, timeout=180, check=False)
    if p.returncode or p.stderr.strip():
        raise ValueError(f"{args[0]} failed: {p.stderr.decode(errors='replace')[:500]}")
    return p.stdout

def stamp(s):
    h,m,rest=s.split(":")
    sec,ms=rest.split(",")
    if int(m)>=60 or int(sec)>=60:
        raise ValueError("invalid timestamp")
    return int(h)*3600000+int(m)*60000+int(sec)*1000+int(ms)

def parse(path, max_ms):
    blocks=re.split(r"\n\s*\n", Path(path).read_text(encoding="utf-8-sig").strip())
    result=[]; previous=0
    for i, block in enumerate(blocks,1):
        hit=CUE.fullmatch(block)
        if not hit:
            raise ValueError(f"invalid SRT cue {i}")
        n,a,b,text=hit.groups(); start,end=stamp(a),stamp(b)
        if int(n)!=i or not text.strip() or start<previous or end<=start or end>max_ms+AV_TOLERANCE_MS:
            raise ValueError(f"invalid SRT interval/empty cue {i}")
        result.append((start,end,text.strip()));previous=end
    return result

def digest(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):h.update(chunk)
    return h.hexdigest()

def duration_info(path):
    data=json.loads(run("ffprobe","-v","error","-show_entries","stream=codec_type,duration","-of","json",str(path)))
    result={}
    for st in data["streams"]:
        kind=st.get("codec_type")
        if kind in ("audio","video") and kind not in result:
            seconds=float(st.get("duration",0))
            if not math.isfinite(seconds) or not 0<seconds<=MAX_SECONDS:
                raise ValueError(f"invalid or unsupported {kind} duration")
            result[kind]=round(seconds*1000)
    return result

def decode_audio(path):
    data=run("ffmpeg","-v","error","-i",str(path),"-map","0:a:0","-ac","1","-ar",str(RATE),"-f","s16le","pipe:1")
    a=array.array("h");a.frombytes(data)
    if sys.byteorder!="little":a.byteswap()
    return a

def compare_signal(ref,out):
    n=min(len(ref),len(out))
    if n<RATE//4:
        return 0.0,0.0
    x,y=ref[:n],out[:n]
    sx,sy=sum(x),sum(y)
    xx=sum(v*v for v in x)-sx*sx/n
    yy=sum(v*v for v in y)-sy*sy/n
    xy=sum(a*b for a,b in zip(x,y))-sx*sy/n
    corr=xy/math.sqrt(xx*yy) if xx>0 and yy>0 else 0.0
    return corr,math.sqrt(sum(v*v for v in y)/n)

def verify(video,srt,expected_srt,reference_audio):
    report={"status":"FAIL","publish_ready":False,"checks":{},"errors":[],"limits":["Does not prove speech meaning, visual quality, exact on-screen subtitle text, or publication authorization.","Reference audio and expected SRT must be independently frozen before final rendering. This gate checks time-domain evidence, not ASR.","Timing or audio transformations beyond tolerance require review, not a relaxed threshold."]}
    try:
        if Path(srt).resolve()==Path(expected_srt).resolve() or os.path.samefile(srt,expected_srt):
            raise ValueError("expected and delivered SRT must be separate files")
        if Path(reference_audio).resolve()==Path(video).resolve() or os.path.samefile(reference_audio,video):
            raise ValueError("reference must be separate from video")
        report["sha256"]={k:digest(p) for k,p in {"video":video,"srt":srt,"expected_srt":expected_srt,"reference_audio":reference_audio}.items()}
        info=duration_info(video); refinfo=duration_info(reference_audio)
        v,a=info.get("video",0),info.get("audio",0)
        rd=refinfo.get("audio",0)
        if not v or not a or not rd or abs(v-a)>AV_TOLERANCE_MS or abs(v-rd)>AV_TOLERANCE_MS:
            raise ValueError(f"missing or mismatched A/V/reference duration: {v}/{a}/{rd}ms")
        report["checks"]["durations_ms"]={"video":v,"audio":a,"reference":rd}
        cues=parse(srt,v); expected=parse(expected_srt,v)
        if cues!=expected:
            raise ValueError("SRT differs from preapproved text or timing")
        report["checks"]["subtitle_cues"]=len(cues)
        run("ffmpeg","-v","error","-i",str(video),"-map","0:v:0","-map","0:a:0","-f","null",os.devnull)
        report["checks"]["full_decode"]=True
        ref=decode_audio(reference_audio); delivered=decode_audio(video)
        scores=[]
        for i,(start,end,_) in enumerate(cues,1):
            left,right=round(start*RATE/1000),round(end*RATE/1000)
            x,y=ref[left:right],delivered[left:right]
            corr,rms=compare_signal(x,y)
            scores.append({"cue":i,"corr":round(corr,4),"rms_pcm":round(rms,2),"passed":corr>=MIN_CORR and rms>32})
        report["checks"]["narration_cues"]=scores
        if not scores or not all(s["passed"] for s in scores):
            raise ValueError("reference narration missing, altered, misaligned or too quiet in one or more cues")
        report["status"]="TECHNICAL_PASS_REVIEW_REQUIRED"
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as e:
        report["errors"].append(str(e))
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("video","srt","expected-srt","reference-audio"):
        p.add_argument("--"+k,required=True)
    a=p.parse_args()
    r=verify(a.video,a.srt,a.expected_srt,a.reference_audio)
    print(json.dumps(r,ensure_ascii=False,indent=2))
    return 0 if r["status"]=="TECHNICAL_PASS_REVIEW_REQUIRED" else 1

if __name__=="__main__":sys.exit(main())
