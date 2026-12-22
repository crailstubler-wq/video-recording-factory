from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

_SWIFT_OCR_SOURCE = r"""
import Foundation
import Vision
import AppKit

struct OcrItem: Codable {
    let text: String
    let x: Double
    let y: Double
    let w: Double
    let h: Double
}

guard CommandLine.arguments.count >= 2 else {
    print("[]")
    exit(0)
}

let imgPath = CommandLine.arguments[1]
guard let nsImg = NSImage(contentsOfFile: imgPath),
      let cgImg = nsImg.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    print("[]")
    exit(0)
}

var items: [OcrItem] = []
let request = VNRecognizeTextRequest { req, _ in
    guard let obs = req.results as? [VNRecognizedTextObservation] else { return }
    for o in obs {
        guard let top = o.topCandidates(1).first else { continue }
        let txt = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
        if txt.isEmpty { continue }
        let bb = o.boundingBox
        // Vision coordinates have bottom-left origin; convert to top-left 0..100 percentages
        let x = max(0.0, min(100.0, Double(bb.origin.x) * 100.0))
        let y = max(0.0, min(100.0, (1.0 - Double(bb.origin.y) - Double(bb.size.height)) * 100.0))
        let w = max(1.0, min(100.0 - x, Double(bb.size.width) * 100.0))
        let h = max(1.0, min(100.0 - y, Double(bb.size.height) * 100.0))
        items.append(OcrItem(text: txt, x: (x * 10).rounded() / 10, y: (y * 10).rounded() / 10, w: (w * 10).rounded() / 10, h: (h * 10).rounded() / 10))
    }
}
request.recognitionLevel = .accurate
request.recognitionLanguages = ["zh-Hans", "en-US"]
request.usesLanguageCorrection = true

let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
try? handler.perform([request])

items.sort { a, b in
    if abs(a.y - b.y) > 2.5 { return a.y < b.y }
    return a.x < b.x
}

let encoder = JSONEncoder()
if let data = try? encoder.encode(items), let json = String(data: data, encoding: .utf8) {
    print(json)
} else {
    print("[]")
}
"""

_COMPILED_BIN: Optional[Path] = None


def _ensure_ocr_binary() -> Optional[Path]:
    global _COMPILED_BIN
    if sys.platform != "darwin":
        return None
    if _COMPILED_BIN is not None and _COMPILED_BIN.is_file():
        return _COMPILED_BIN
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None

    digest = hashlib.sha256(_SWIFT_OCR_SOURCE.encode("utf-8")).hexdigest()[:12]
    cache_dir = Path(tempfile.gettempdir()) / "video_recording_factory_ocr"
    cache_dir.mkdir(parents=True, exist_ok=True)
    bin_path = cache_dir / f"vision_ocr_{digest}"
    if bin_path.is_file():
        _COMPILED_BIN = bin_path
        return bin_path

    src_path = cache_dir / f"vision_ocr_{digest}.swift"
    tmp_bin = cache_dir / f"vision_ocr_{digest}.tmp"
    try:
        src_path.write_text(_SWIFT_OCR_SOURCE, encoding="utf-8")
        res = subprocess.run(
            [swiftc, "-O", str(src_path), "-o", str(tmp_bin)],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if res.returncode != 0 or not tmp_bin.is_file():
            return None
        tmp_bin.replace(bin_path)
        _COMPILED_BIN = bin_path
        return bin_path
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        tmp_bin.unlink(missing_ok=True)


def ocr_image_offline(image_path: Path) -> List[Dict[str, object]]:
    """Run free macOS native Apple Vision OCR returning text blocks with {x, y, w, h} percentages."""
    image_path = Path(image_path)
    if not image_path.is_file():
        return []
    binary = _ensure_ocr_binary()
    if binary is None:
        return []
    try:
        res = subprocess.run(
            [str(binary), str(image_path)],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if res.returncode != 0:
            return []
        parsed = json.loads((res.stdout or "").strip() or "[]")
        if not isinstance(parsed, list):
            return []
        results: List[Dict[str, object]] = []
        for item in parsed:
            if not isinstance(item, dict) or not str(item.get("text") or "").strip():
                continue
            results.append(
                {
                    "text": str(item["text"]).strip(),
                    "bbox": {
                        "x": float(item.get("x", 0.0)),
                        "y": float(item.get("y", 0.0)),
                        "w": max(1.0, float(item.get("w", 10.0))),
                        "h": max(1.0, float(item.get("h", 5.0))),
                    },
                }
            )
        return results
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
