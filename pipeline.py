"""Local media IO, OpenCV processing, YOLOX inference and traceable evidence."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

import cv2
import imageio_ffmpeg
import numpy as np

from config import (DEFAULT_CONFIDENCE, DEFAULT_OVERLAP, DEFAULT_PERSISTENCE, DEFAULT_ROI,
                    IMAGE_EXTENSIONS, MAX_IMAGE_BYTES, MAX_PIXELS, MAX_PROCESSED_SIDE,
                    MAX_VIDEO_BYTES, MAX_VIDEO_SECONDS, MODEL, ROOT, VIDEO_EXTENSIONS)
from detector import YoloXDetector
from scene_rules import describe_scene, validate_roi

cv2.setNumThreads(2)


def save_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_roi(text):
    try:
        return validate_roi(json.loads(text) if isinstance(text, str) else text)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid ROI JSON. Use normalized vertices such as [[0.1,0.2],[0.9,0.2],[0.5,0.9]]. " + str(exc)) from exc


class MediaSource:
    """Validated JPG/PNG or a bounded recorded video; always release captures."""
    def __init__(self, path):
        if not path:
            raise ValueError("Choose an image or recorded video first.")
        self.path = Path(path)
        if not self.path.is_file():
            raise ValueError("The selected media file is unavailable. Upload it again.")
        suffix = self.path.suffix.lower()
        if suffix not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
            raise ValueError("Use JPG, PNG, MP4, MOV, AVI or MKV.")
        self.is_image = suffix in IMAGE_EXTENSIONS
        self.capture = None
        self.image = None
        self.fps = None
        self.expected_frames = 1
        size_limit = MAX_IMAGE_BYTES if self.is_image else MAX_VIDEO_BYTES
        if self.path.stat().st_size > size_limit:
            raise ValueError(f"File exceeds the {'15' if self.is_image else '200'} MB limit.")
        if self.is_image:
            self.image = cv2.imdecode(np.fromfile(self.path, dtype=np.uint8), cv2.IMREAD_COLOR)
            if self.image is None:
                raise ValueError("Cannot decode this image. Check its contents, not only its extension.")
            self.height, self.width = self.image.shape[:2]
        else:
            self.capture = cv2.VideoCapture(str(self.path))
            if not self.capture.isOpened():
                self.close()
                raise ValueError("Cannot open this video. Try a valid MP4 recording.")
            self.fps = float(self.capture.get(cv2.CAP_PROP_FPS))
            self.width = int(self.capture.get(cv2.CAP_PROP_FRAME_WIDTH))
            self.height = int(self.capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
            self.expected_frames = int(self.capture.get(cv2.CAP_PROP_FRAME_COUNT))
            if not math.isfinite(self.fps) or self.fps <= 0 or self.expected_frames < 1:
                self.close()
                raise ValueError("Video timing or frame-count metadata is invalid.")
            if self.expected_frames / self.fps > MAX_VIDEO_SECONDS:
                self.close()
                raise ValueError(f"Video exceeds {MAX_VIDEO_SECONDS} seconds. Trim a demonstration clip first.")
        if self.width <= 0 or self.height <= 0 or self.width * self.height > MAX_PIXELS:
            self.close()
            raise ValueError("Media has invalid dimensions or exceeds 20 megapixels per frame.")

    def frames(self):
        if self.is_image:
            yield self.image.copy()
        else:
            while True:
                ok, frame = self.capture.read()
                if not ok:
                    break
                if frame.shape[:2] != (self.height, self.width):
                    raise ValueError("Video dimensions changed. Reconfigure the ROI for a stable camera view.")
                yield frame

    def close(self):
        if self.capture is not None:
            self.capture.release()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def prepare_frame(frame):
    h, w = frame.shape[:2]
    scale = min(1.0, MAX_PROCESSED_SIDE / max(h, w))
    return cv2.resize(frame, (max(1, round(w * scale)), max(1, round(h * scale)))) if scale < 1 else frame.copy()


def preview_media(path):
    with MediaSource(path) as source:
        first = next(source.frames(), None)
        if first is None:
            raise ValueError("The video contains no decodable frames.")
        frame = prepare_frame(first)
        info = {"kind": "image" if source.is_image else "video", "width": source.width,
                "height": source.height, "fps": source.fps, "frames": source.expected_frames}
        return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), info


def draw_roi(frame, roi, numbered=False):
    image = frame.copy()
    h, w = image.shape[:2]
    vertices = np.asarray([(round(x * (w - 1)), round(y * (h - 1))) for x, y in roi], np.int32)
    if len(vertices) >= 3:
        overlay = image.copy()
        cv2.fillPoly(overlay, [vertices], (210, 135, 35))
        image = cv2.addWeighted(overlay, 0.16, image, 0.84, 0)
        cv2.polylines(image, [vertices], True, (250, 190, 60), 2, cv2.LINE_AA)
    elif len(vertices) >= 2:
        cv2.polylines(image, [vertices], False, (250, 190, 60), 2, cv2.LINE_AA)
    if numbered:
        for index, (x, y) in enumerate(vertices):
            cv2.circle(image, (int(x), int(y)), 5, (40, 240, 250), -1)
            cv2.putText(image, str(index + 1), (int(x) + 7, max(18, int(y) - 6)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (40, 240, 250), 2, cv2.LINE_AA)
    return image


def annotate(frame, roi, record):
    image = draw_roi(frame, roi)
    h, w = image.shape[:2]
    occupied_labels = []
    for item in record["scene"]["detections"] or record["detections"]:
        x1, y1, x2, y2 = map(round, item["bbox"])
        color = (55, 110, 255) if item.get("in_roi") else (80, 220, 190)
        cv2.rectangle(image, (x1, y1), (x2, y2), color, 2)
        overlap_text = f'{item["overlap_ratio"]:.2f}' if "overlap_ratio" in item else "unverified"
        short_id = item["id"].split("_")[-1]
        text = f'{short_id} {item["confidence"]:.2f}'
        if item.get("in_roi"):
            text += f' r={overlap_text}'
        (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.37, 1)
        tx, ty = max(0, min(x1, w - tw - 7)), max(52, y1 - 5)
        for attempt in range(12):
            label_box = (tx, ty - th - 3, tx + tw + 5, ty + 3)
            collision = any(label_box[0] < b[2] and label_box[2] > b[0]
                            and label_box[1] < b[3] and label_box[3] > b[1] for b in occupied_labels)
            if not collision:
                break
            ty = min(h - 5, max(52, y1) + (attempt + 1) * 16)
        occupied_labels.append(label_box)
        cv2.rectangle(image, (tx, ty - th - 3), (tx + tw + 5, ty + 3), (25, 30, 40), -1)
        cv2.putText(image, text, (tx + 2, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.37, color, 1, cv2.LINE_AA)
    state = record["scene"]["state"]
    cv2.rectangle(image, (0, 0), (w, 34), (25, 30, 40), -1)
    label = f'{state} | frame {record["frame_index"]} | t={record["time_s"] if record["time_s"] is not None else "image"}'
    cv2.putText(image, label, (9, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (245, 245, 245), 1, cv2.LINE_AA)
    return image


def write_image(path, image):
    path = Path(path)
    ok, encoded = cv2.imencode(path.suffix, image)
    if not ok:
        raise OSError(f"Cannot encode {path.name}")
    encoded.tofile(path)


def save_snapshot(directory, original, processed, annotated, record, roi):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    write_image(directory / "original.jpg", original)
    write_image(directory / "processed.jpg", draw_roi(processed, roi))
    write_image(directory / "gray.png", cv2.cvtColor(processed, cv2.COLOR_BGR2GRAY))
    h, w = processed.shape[:2]
    xs, ys = zip(*roi)
    crop = processed[max(0, int(min(ys) * h)):min(h, math.ceil(max(ys) * h)),
                     max(0, int(min(xs) * w)):min(w, math.ceil(max(xs) * w))]
    if crop.size:
        write_image(directory / "roi_crop.jpg", crop)
    write_image(directory / "annotated.jpg", annotated)
    save_json(directory / "record.json", record)


def make_record(frame, detections, roi, confidence, min_overlap, persistence,
                previous_streak=0, frame_index=0, fps=None, original_shape=None,
                evidence_valid=True, quality_note=""):
    record = {
        "schema_version": 1, "frame_index": frame_index,
        "time_s": round(frame_index / fps, 6) if fps else None,
        "model": MODEL.name, "device": "cpu", "conf_threshold": confidence,
        "original_shape_hw": list(original_shape or frame.shape[:2]),
        "processed_shape_hw": list(frame.shape[:2]),
        "bbox_coordinate_space": "processed image pixels; xyxy",
        "roi_normalized": roi, "min_overlap": min_overlap, "persistence_frames": persistence,
        "evidence_valid": evidence_valid, "quality_note": quality_note,
        "detections": [{"id": f"f{frame_index:04d}_d{i:02d}", "class": d.label,
                        "class_id": d.class_id, "confidence": d.confidence,
                        "bbox": list(d.box)} for i, d in enumerate(detections)],
    }
    record["scene"] = describe_scene(record, roi, min_overlap, persistence, previous_streak)
    return record


def encode_browser_video(raw_path, output_path):
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(raw_path), "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "23",
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p",
               "-movflags", "+faststart", str(output_path)]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if completed.returncode:
        raise RuntimeError("Could not encode the annotated video. " + completed.stderr[-500:])
    raw_path.unlink()


def analyze_media(path, roi=DEFAULT_ROI, confidence=DEFAULT_CONFIDENCE,
                  min_overlap=DEFAULT_OVERLAP, persistence=DEFAULT_PERSISTENCE,
                  max_frames=500, evidence_valid=True, quality_note="", model_path=MODEL,
                  output_root=None, progress=None):
    started = time.perf_counter()
    if not path:
        raise ValueError("Choose an image or recorded video first.")
    roi = parse_roi(roi)
    if not 0.01 <= confidence <= 1 or not 0 <= min_overlap <= 1:
        raise ValueError("Confidence must be 0.01–1 and overlap must be 0–1.")
    if int(persistence) != persistence or not 1 <= persistence <= 100:
        raise ValueError("Persistence must be an integer from 1 to 100.")
    if int(max_frames) != max_frames or not 1 <= max_frames <= 3000:
        raise ValueError("Frame limit must be an integer from 1 to 3000.")
    persistence, max_frames = int(persistence), int(max_frames)
    model_path = Path(model_path)
    if not model_path.is_file() or model_path.stat().st_size < 1_000_000:
        raise ValueError("YOLOX model is missing. Restore the ONNX file in models/ from the backup archive.")
    with MediaSource(path) as source:
        frames = source.frames()
        first = next(frames, None)
        if first is None:
            raise ValueError("No decodable frames were found.")
        detector = YoloXDetector(model_path, confidence=confidence)
        detector.detect(prepare_frame(first))  # one warm-up, excluded from recorded times
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ_") + uuid.uuid4().hex[:8]
        directory = Path(output_root or ROOT / "outputs") / run_id
        directory.mkdir(parents=True)
        input_dir = directory / "input"
        input_dir.mkdir()
        saved_input = input_dir / ("media" + source.path.suffix.lower())
        shutil.copyfile(source.path, saved_input)
        save_json(directory / "settings.json", {
            "roi": roi, "confidence": confidence, "min_overlap": min_overlap,
            "persistence": persistence, "max_frames": max_frames,
            "evidence_valid": evidence_valid, "quality_note": quality_note,
        })
        writer = None
        first_processed = prepare_frame(first)
        h, w = first_processed.shape[:2]
        raw_video = directory / "annotated_raw.mp4"
        if not source.is_image:
            writer = cv2.VideoWriter(str(raw_video), cv2.VideoWriter_fourcc(*"mp4v"), source.fps, (w, h))
            if not writer.isOpened():
                raise RuntimeError("Cannot create the annotated video.")
        histogram, times, streak = {}, [], 0
        selected = None
        intervals = []
        count = 0
        seen_snapshots = set()
        try:
            with (directory / "frames.jsonl").open("w", encoding="utf-8") as records, \
                 (directory / "frames.csv").open("w", newline="", encoding="utf-8") as csv_file:
                rows = csv.DictWriter(csv_file, fieldnames=["frame_index", "time_s", "state", "count",
                    "in_roi_count", "presence_streak", "fired_rules", "detector_call_seconds"])
                rows.writeheader()
                frame = first
                while frame is not None and count < max_frames:
                    processed = prepare_frame(frame)
                    call_start = time.perf_counter()
                    detections = detector.detect(processed)
                    elapsed = time.perf_counter() - call_start
                    record = make_record(processed, detections, roi, confidence, min_overlap,
                        persistence, streak, count, source.fps, frame.shape[:2], evidence_valid, quality_note)
                    record["detector_call_seconds"] = elapsed
                    scene = record["scene"]
                    streak = scene["presence_streak"]
                    state = scene["state"]
                    histogram[state] = histogram.get(state, 0) + 1
                    if not intervals or intervals[-1]["state"] != state:
                        intervals.append({"state": state, "start_frame": count, "end_frame": count,
                                          "start_time_s": record["time_s"], "end_time_s": record["time_s"]})
                    else:
                        intervals[-1].update(end_frame=count, end_time_s=record["time_s"])
                    times.append(elapsed)
                    records.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
                    rows.writerow({"frame_index": count, "time_s": record["time_s"], "state": state,
                        "count": len(scene["detections"]), "in_roi_count": scene["in_roi_count"],
                        "presence_streak": streak,
                        "fired_rules": ",".join(r["id"] for r in scene["rules"] if r["fired"]),
                        "detector_call_seconds": elapsed})
                    annotated = annotate(processed, roi, record)
                    if writer is not None:
                        writer.write(annotated)
                    if selected is None or (selected["scene"]["state"] != "PERSISTENT_PRESENCE" and state == "PERSISTENT_PRESENCE"):
                        selected = record
                        save_snapshot(directory / "selected", frame, processed, annotated, record, roi)
                    if state not in seen_snapshots:
                        save_snapshot(directory / "cases" / state.lower(), frame, processed, annotated, record, roi)
                        seen_snapshots.add(state)
                    count += 1
                    if progress and (count == 1 or count % 10 == 0):
                        progress(min(count / min(source.expected_frames, max_frames), 1), desc=f"Frame {count}: {state}")
                    frame = next(frames, None) if count < max_frames else None
        finally:
            if writer is not None:
                writer.release()
        video = None
        if writer is not None:
            video = directory / "annotated.mp4"
            if progress:
                progress(0.99, desc="Encoding browser video and saving evidence")
            encode_browser_video(raw_video, video)
        limited = count < source.expected_frames and count == max_frames
        decode_failure = count < min(source.expected_frames, max_frames)
        summary = {
            "run_id": run_id, "input_filename": source.path.name, "input_sha256": file_hash(saved_input),
            "model": model_path.name, "model_sha256": file_hash(model_path), "device": "cpu",
            "frames_processed": count, "source_frames": source.expected_frames,
            "source_fps": source.fps, "frame_limit_reached": limited, "decode_failure": decode_failure,
            "coverage": "partial" if limited or decode_failure else "complete",
            "status_counts": histogram, "intervals": intervals,
            "selected_frame": selected["frame_index"],
            "median_detector_call_seconds": float(np.median(times)),
            "timing_boundary": "YoloXDetector.detect: preprocessing, OpenCV DNN forward and postprocessing; excludes model loading, external frame resize, IO, rules and video encoding",
            "warmup_runs_excluded": 1, "opencv_threads": 2,
            "app_wall_seconds": time.perf_counter() - started,
            "interpretation_limit": "Presence of broad motorcycle category, not proof of moped subtype or road obstruction.",
        }
        save_json(directory / "summary.json", summary)
        archive = directory / "evidence.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
            for file in directory.rglob("*"):
                if file.is_file() and file != archive and "input" not in file.relative_to(directory).parts:
                    bundle.write(file, file.relative_to(directory))
        return {"directory": str(directory), "source": str(saved_input), "summary": summary,
                "record": selected, "video": str(video) if video else None, "archive": str(archive)}


def inspect_frame(run, index):
    directory = Path(run["directory"])
    index = int(index)
    record = None
    with (directory / "frames.jsonl").open(encoding="utf-8") as records:
        for line_number, line in enumerate(records):
            if line_number == index:
                record = json.loads(line)
                break
    if record is None:
        raise ValueError("Choose a frame that was processed in this run.")
    with MediaSource(run["source"]) as source:
        if source.is_image:
            frame = source.image
        else:
            source.capture.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = source.capture.read()
            if not ok:
                raise ValueError("Could not reopen the selected source frame.")
    processed = prepare_frame(frame)
    roi = record["roi_normalized"]
    return frame, draw_roi(processed, roi), annotate(processed, roi, record), record
