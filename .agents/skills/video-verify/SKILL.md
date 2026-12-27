---
name: video-verify
description: Verify narrated video deliverables before presenting them as finished. Use for original-PPT lecture recording or concept videos with an approved script, Chinese narration, timed subtitles, and a final MP4. Not for intentionally silent clips or music-only deliverables.
---

# Narrated video verification

1. Before render, lock the source and script revision, the narration reference (full timeline PCM audio before effects/mixing) and separately generated expected SRT. Record SHA-256 hashes before render. For PPT preserve mode, compare page order, original slides and speaker notes against authorized input; do not rewrite accepted notes to make tests pass. For free-form video check source claims and terms. Do not infer publication or paid TTS permission from the task.
2. For normal factory projects use the existing `python3 -m factory.cli qa PROJECT` and inspect failures. The companion gate does not replace existing scene, layout, coverage, manifest or build QA.
3. For final narrated MP4, run from repo root (Python standard library plus FFmpeg/FFprobe; <=15 min pilot):
   ```bash
   python3 .agents/skills/video-verify/scripts/verify_video.py \
     --video FINAL.mp4 --srt FINAL.srt \
     --expected-srt FROZEN.srt --reference-audio NARRATION.wav
   ```
   Use separate expected/final files; don't derive the expected SRT/audio from final output. Compare output reference hashes to the pre-render record. The script decodes A/V, compares durations and exact timed caption cues, then checks waveform agreement for each cue. Nonzero audio alone is insufficient. Do not loosen thresholds to force a pass; fix affected output or mark inconclusive for manual review. Intentional time-stretch or complex mixing may cause conservative rejection. Missing evidence is not a pass.
4. Technical pass means **review required**, never publish-ready. Independently review actual rendered picture and sound, including narration meaning/accuracy, Mandarin term pronunciation, alignment of visible subtitles and highlights, no clipping or distracting music, dynamic visual explanation, legibility and pacing. For PPT compare actual rendered page/order and exact script; for concept video ask a reviewer to explain the taught principle. If no reviewer/ASR or source unavailable, mark unverified instead of inferring semantics from waveform. User acceptance is separate from an agent's quality score. Only deliver as a preview if unresolved gates remain.
5. Record task/asset hash, source revision, tool/model, checks and failures, wall time, measured cost or unknown, retry count, human rework/acceptance, and evidence links. Commit only reviewed reusable findings/metadata; do not upload narration, private source documents or raw customer materials to a knowledge repo. Publishing and paid services require their own authorization.

## Self-test

`python3 -m unittest discover -s tests -p test_video_verify.py -v` runs synthetic technical checks (not speech or visual-quality tests). Historical reference-aligned assets are better as separate local regression cases; do not commit private media.
