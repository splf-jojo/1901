"""Evaluate the shipped parking fixture clips with the app's detector and tracker."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from time import perf_counter

import cv2


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import OBJECT_CLASSES, detect_frame, read_photo
from config import DEFAULT_CONFIDENCE, MAX_PROCESSED_SIDE, MODEL
from detector import YoloXDetector


def collect_samples(path, sample_rate, detector, confidence):
    capture = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    if not capture.isOpened():
        raise ValueError(f"Could not open fixture {path}")

    frames = []
    next_slot = 0
    previous_time = -1.0
    try:
        while capture.grab():
            seconds = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if not math.isfinite(seconds) or seconds < 0 or seconds <= previous_time:
                raise ValueError(f"Missing or non-increasing source timestamp in {path.name}")
            previous_time = seconds
            if seconds + 1e-9 < next_slot / sample_rate:
                continue

            ok, image = capture.retrieve()
            if not ok:
                raise ValueError(f"Could not decode {path.name} at {seconds:.3f} s")
            height, width = image.shape[:2]
            scale = min(MAX_PROCESSED_SIDE / max(height, width), 1)
            if scale < 1:
                size = tuple(max(1, math.floor(length * scale + 0.5)) for length in (width, height))
                image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
            ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 87])
            if not ok:
                raise ValueError(f"Could not encode {path.name} at {seconds:.3f} s")
            image = read_photo(encoded.tobytes())

            start = perf_counter()
            result = detect_frame(image, detector, "motorcycle", confidence)
            milliseconds = (perf_counter() - start) * 1000
            frames.append({"time": seconds, "latency_ms": milliseconds, **result})
            next_slot = math.floor((seconds + 1e-9) * sample_rate) + 1
    finally:
        capture.release()

    if not frames:
        raise ValueError(f"No frames decoded from {path.name}")
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=ROOT / "data" / "parking_fixtures.json")
    parser.add_argument("--output", type=Path, help="write the same summary JSON to this file")
    parser.add_argument("--sample-rate", type=float, default=10, help="target frames per source second")
    parser.add_argument("--confidence", type=float, default=DEFAULT_CONFIDENCE)
    parser.add_argument("--cpu", action="store_true", help="run inference with OpenCV on the CPU")
    args = parser.parse_args()
    if not math.isfinite(args.sample_rate) or args.sample_rate <= 0:
        parser.error("--sample-rate must be a positive number")
    if not 0.15 <= args.confidence <= 0.85:
        parser.error("--confidence must be between 0.15 and 0.85")
    node = shutil.which("node")
    if node is None:
        parser.error("Node.js is required to run the browser's parking tracker")

    manifest = json.loads(args.fixtures.read_text(encoding="utf-8-sig"))
    if not manifest["fixtures"]:
        parser.error("the fixture manifest has no cases")
    cv2.setNumThreads(2)
    detector = YoloXDetector(MODEL, confidence=0.15, class_names=OBJECT_CLASSES, gpu=not args.cpu)
    device = (platform.processor() or platform.machine()) if args.cpu else detector.model.device_name
    cases = []
    for fixture in manifest["fixtures"]:
        path = args.fixtures.parent / fixture["file"]
        print(f"Evaluating {fixture['name']} on {device}", file=sys.stderr)
        with path.open("rb") as video:
            digest = hashlib.file_digest(video, "sha256").hexdigest()
        frames = collect_samples(path, args.sample_rate, detector, args.confidence)
        cases.append({**fixture, "media_sha256": digest, "frames": frames})

    raw = subprocess.run(
        [node, str(ROOT / "tools" / "score.mjs")], input=json.dumps({"cases": cases}),
        check=True, capture_output=True, encoding="utf-8",
    )
    report = {
        "method": "Fixture replay with YOLOX and the browser parking tracker. The staged stop holds the entire frame.",
        "scope": "Controlled replay checks. No field accuracy or live-camera performance measured.",
        "model": MODEL.name,
        "object_class": "motorcycle",
        "backend": "OpenCV CPU" if args.cpu else "ONNX Runtime DirectML",
        "device": device,
        "confidence_threshold": args.confidence,
        "target_sample_rate_hz": args.sample_rate,
        "sampling": "First source frame at or after each elapsed sampling slot, with each frame used at most once.",
        "latency": "detect_frame wall time for usable samples, including preprocessing and postprocessing. Excludes decode, client-like resize and JPEG encoding, HTTP, tracking, and rendering. No warmup samples discarded.",
        "cases": json.loads(raw.stdout),
    }
    output = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output, encoding="utf-8")
    print(output, end="")
    return int(any(case["expectations_met"] is False for case in report["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
