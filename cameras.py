"""Live camera monitoring on the server.

Each camera has a reader thread that keeps only the newest frame, makes small JPEG
previews for the wall and keeps a few seconds of them for event clips. One scheduler
thread shares the detector between all cameras: it samples each camera at its own rate,
runs YOLOX, the low-light gate and the dwell tracker, and records events.

A camera source is either a network stream (RTSP or HTTP) or a looped test clip played
back at real-time speed, so the wall can be demonstrated without camera hardware.
"""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import math
import secrets
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2  # noqa: E402
import imageio_ffmpeg  # noqa: E402
import numpy as np  # noqa: E402

from config import DEFAULT_CONFIDENCE, MAX_PROCESSED_SIDE, ROOT  # noqa: E402
from hls import HlsPlayer, Unsupported, first_frame, is_hls  # noqa: E402
from tracker import ParkingMonitor, region_overlap  # noqa: E402

log = logging.getLogger("uvicorn.error")

OBJECT_CHOICES = ("motorcycle", "bicycle", "car", "person")
DEFAULT_OBJECT = "motorcycle"
PREVIEW_FPS = 5
PREVIEW_SIDE = 640
FOCUS_SIDE = 1280
CLIP_AFTER_SECONDS = 2.0
CLIP_LEAD_SECONDS = 3.0
RING_SECONDS = 20
UNCHANGED_SECONDS = 2.0
STILL_PIXEL_LEVELS = 6
STILL_PIXEL_SHARE = 0.02
NO_SIGNAL_SECONDS = 3.0
SLOW_SAMPLING_SECONDS = 1.0
MAX_CAMERAS = 16
STREAM_SCHEMES = {"rtsp", "rtsps", "http", "https"}
PHONE_MAX_FPS = 15
DWELL_CHOICES = (3, 5, 10)


# ---------------------------------------------------------------- configuration


def test_clips(data=ROOT / "data"):
    """Bundled clips that may serve as test cameras, keyed by file name."""
    names = {}
    fixtures = data / "parking_fixtures.json"
    if fixtures.is_file():
        for fixture in json.loads(fixtures.read_text(encoding="utf-8-sig"))["fixtures"]:
            names[Path(fixture["file"]).name] = fixture["name"]
    return {path.name: names.get(path.name, path.stem) for path in sorted(data.glob("*.mp4"))}


def _segments_cross(a, b, c, d):
    def turn(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    d1, d2, d3, d4 = turn(a, b, c), turn(a, b, d), turn(c, d, a), turn(c, d, b)
    return d1 * d2 < 0 and d3 * d4 < 0


def zone_problem(points):
    """Return why a zone cannot be used, or None. An empty zone is allowed (not set yet)."""
    if not points:
        return None
    if not isinstance(points, list) or not 3 <= len(points) <= 24:
        return "A zone needs 3 to 24 points"
    for point in points:
        if (not isinstance(point, (list, tuple)) or len(point) != 2
                or not all(isinstance(v, (int, float)) and math.isfinite(v) and 0 <= v <= 1
                           for v in point)):
            return "Zone points must be pairs of numbers from 0 to 1"
    count = len(points)
    for i in range(count):
        for j in range(i + 1, count):
            if j == i + 1 or (i == 0 and j == count - 1):
                continue
            if _segments_cross(points[i], points[(i + 1) % count], points[j], points[(j + 1) % count]):
                return "Zone edges must not cross"
    area = sum(points[i][0] * points[(i + 1) % len(points)][1]
               - points[(i + 1) % len(points)][0] * points[i][1] for i in range(len(points)))
    if abs(area) / 2 <= 0.0001:
        return "The zone is too small"
    return None


def mask_url(url):
    """Hide the password in a stream URL before it is shown or sent to the browser."""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return urlunsplit(parts._replace(netloc=f"{parts.username}:••••@{host}"))


def normalize_camera(raw, clips, previous=None):
    """Validate one camera definition from the browser or the config file."""
    if not isinstance(raw, dict):
        raise ValueError("Camera settings must be an object")
    name = str(raw.get("name", "")).strip()
    if not 1 <= len(name) <= 60:
        raise ValueError("Give the camera a name of 1 to 60 characters")
    source = raw.get("source") or {}
    kind = source.get("type")
    if kind == "stream":
        url = str(source.get("url", "")).strip()
        if previous and previous["source"].get("type") == "stream" and url == mask_url(previous["source"]["url"]):
            url = previous["source"]["url"]  # the browser only ever saw the masked form
        parts = urlsplit(url)
        if parts.scheme.lower() not in STREAM_SCHEMES or not parts.hostname or len(url) > 500:
            raise ValueError("Use an rtsp://, rtsps://, http:// or https:// stream address")
        source = {"type": "stream", "url": url}
    elif kind == "clips":
        files = source.get("files") or []
        if not isinstance(files, list) or not 1 <= len(files) <= 6 or any(f not in clips for f in files):
            raise ValueError("Choose 1 to 6 bundled test clips")
        offset = source.get("offset", 0)
        if not isinstance(offset, (int, float)) or not 0 <= offset <= 600:
            raise ValueError("The clip start offset must be 0 to 600 seconds")
        source = {"type": "clips", "files": list(files), "offset": float(offset)}
    elif kind == "phone":
        code = (previous or {}).get("source", {}).get("code")
        if not (previous and previous["source"].get("type") == "phone" and code):
            code = f"{secrets.randbelow(10 ** 6):06d}"
        source = {"type": "phone", "code": code}
    else:
        raise ValueError("Choose a stream address, a phone or a test clip")
    zone = raw.get("zone") or []
    problem = zone_problem(zone)
    if problem:
        raise ValueError(problem)
    dwell = raw.get("dwell", 5)
    if dwell not in DWELL_CHOICES:
        raise ValueError("Dwell must be 3, 5 or 10 seconds")
    confidence = raw.get("confidence", DEFAULT_CONFIDENCE)
    if not isinstance(confidence, (int, float)) or not 0.15 <= confidence <= 0.85:
        raise ValueError("Confidence must be between 0.15 and 0.85")
    sample_hz = raw.get("sample_hz", 4)
    if not isinstance(sample_hz, (int, float)) or not 1 <= sample_hz <= 10:
        raise ValueError("Sample rate must be 1 to 10 per second")
    target = raw.get("object", DEFAULT_OBJECT)
    if target not in OBJECT_CHOICES:
        raise ValueError("Choose what to detect: motorcycle, bicycle, car or person")
    camera_id = raw.get("id") or (previous or {}).get("id") or "cam-" + uuid4().hex[:8]
    if not re.fullmatch(r"[a-z0-9-]{1,40}", camera_id):
        raise ValueError("Invalid camera id")
    return {"id": camera_id, "name": name, "enabled": bool(raw.get("enabled", True)),
            "source": source, "zone": [[float(x), float(y)] for x, y in zone],
            "dwell": dwell, "confidence": round(float(confidence), 2),
            "sample_hz": float(sample_hz), "object": target}


# ---------------------------------------------------------------- media helpers


def fit(frame, side):
    height, width = frame.shape[:2]
    scale = min(1, side / max(height, width))
    if scale >= 1:
        return frame
    return cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))),
                      interpolation=cv2.INTER_AREA)


def jpeg(frame, quality):
    ok, data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return data.tobytes() if ok else None


def thumbnail(image, box, size=(320, 200)):
    """Crop around a normalized box so a small preview shows the vehicle, not the street."""
    height, width = image.shape[:2]
    x1, y1, x2, y2 = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    aspect = size[0] / size[1]
    crop_h = max((y2 - y1) * 2.2, (x2 - x1) * 2.2 / aspect, 90)
    crop_h = min(crop_h, height, width / aspect)
    crop_w = crop_h * aspect
    cx = min(max((x1 + x2) / 2, crop_w / 2), width - crop_w / 2)
    cy = min(max((y1 + y2) / 2, crop_h / 2), height - crop_h / 2)
    left, top = round(cx - crop_w / 2), round(cy - crop_h / 2)
    crop = image[top:top + round(crop_h), left:left + round(crop_w)].copy()
    if not crop.size:
        return None
    bx1, by1 = round(x1 - left), round(y1 - top)
    bx2, by2 = round(x2 - left), round(y2 - top)
    cv2.rectangle(crop, (bx1, by1), (bx2, by2), (0, 0, 0), max(2, round(crop.shape[1] / 110)))
    cv2.rectangle(crop, (bx1, by1), (bx2, by2), (107, 100, 255), max(1, round(crop.shape[1] / 220)))
    return jpeg(cv2.resize(crop, size, interpolation=cv2.INTER_AREA), 82)


def encode_clip(frames, fps, destination):
    """Encode JPEG frames as an H.264 MP4 the browser can play."""
    temporary = destination.with_suffix(".part.mp4")
    process = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-y",
         "-f", "image2pipe", "-framerate", f"{fps:.3f}", "-c:v", "mjpeg", "-i", "-",
         "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(temporary)],
        input=b"".join(frames), capture_output=True, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if process.returncode:
        temporary.unlink(missing_ok=True)
        raise RuntimeError(process.stderr.decode(errors="replace")[-300:])
    temporary.replace(destination)


def open_stream(url, timeout_ms=None):
    if timeout_ms is None:
        # HLS fetches a playlist and then multi-second chunks over the internet (often through a
        # proxy); cameras on the local network answer far faster.
        timeout_ms = 20000 if urlsplit(url).path.lower().endswith(".m3u8") else 5000
    return cv2.VideoCapture(url, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, timeout_ms,
                                                  cv2.CAP_PROP_READ_TIMEOUT_MSEC, timeout_ms])


def probe_source(source, clips, data=ROOT / "data", timeout=8):
    """Open a source once and return a JPEG of its first frame, for 'Test connection'."""
    if source["type"] == "phone":
        raise ValueError("A phone camera has no address to test. Save, then open the phone page.")
    if source["type"] == "stream" and is_hls(source["url"]):
        try:
            frame = first_frame(source["url"], timeout=max(timeout, 25))
            return jpeg(fit(frame, FOCUS_SIDE), 85), frame.shape[1], frame.shape[0]
        except Unsupported:
            pass  # fall back to FFmpeg below
    if source["type"] == "clips":
        capture = cv2.VideoCapture(str(data / source["files"][0]))
    else:
        capture = open_stream(source["url"], max(int(timeout * 1000), 20000)
                              if urlsplit(source["url"]).path.lower().endswith(".m3u8") else int(timeout * 1000))
    try:
        ok, frame = capture.read() if capture.isOpened() else (False, None)
    finally:
        capture.release()
    if not ok:
        raise ValueError("No picture from this source. Check the address, network and credentials.")
    return jpeg(fit(frame, FOCUS_SIDE), 85), frame.shape[1], frame.shape[0]


# ---------------------------------------------------------------- one camera


class Camera:
    def __init__(self, settings, manager):
        self.manager = manager
        self.lock = threading.Lock()
        self.push_lock = threading.Lock()  # one phone frame at a time
        self.stop_event = threading.Event()
        self.settings = settings
        self.monitor = ParkingMonitor(settings["dwell"])
        self.feed_state = "connecting"
        self.error = ""
        self.latest = None  # (frame, time, sequence)
        self.taken_sequence = 0
        self.frame_size = None
        self.last_frame_at = None
        self.previous_sample = None
        self.unchanged_since = None
        self.preview = (0, None)
        self.focus_preview = (0, None)
        self.focus_viewers = 0
        self.last_preview_at = -math.inf
        self.ring = deque(maxlen=PREVIEW_FPS * RING_SECONDS)
        self.pending_clips = []
        self.next_due = 0.0
        self.sample_times = deque(maxlen=12)
        self.tracks = []
        self.quality = None
        self.thread = None
        self.hls = None  # the HlsPlayer while an internet stream is playing
        self.stream_error = None  # why the last attempt to read the source failed

    # -- settings

    @property
    def id(self):
        return self.settings["id"]

    def configure(self, settings):
        source_changed = settings["source"] != self.settings["source"]
        with self.lock:
            self.settings = settings
            self.monitor = ParkingMonitor(settings["dwell"])
            self.tracks = []
        return source_changed

    # -- reader thread

    def start(self):
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._read_forever, name=f"camera-{self.id}", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=7)

    def _set_feed(self, state, error=""):
        with self.lock:
            self.feed_state = state
            self.error = error

    def _read_forever(self):
        if self.settings["source"]["type"] == "phone":
            self._set_feed("connecting", "Waiting for the phone")
            self.stop_event.wait()  # frames arrive through push_frame
            return
        backoff = 1.0
        while not self.stop_event.is_set():
            source = self.settings["source"]
            self.stream_error = None
            try:
                delivered = (self._play_clips(source) if source["type"] == "clips"
                             else self._read_stream(source["url"]))
            except Exception as exc:  # keep the camera alive whatever the decoder does
                log.warning("Camera %s: %s", self.id, exc)
                delivered = False
            if self.stop_event.is_set():
                break
            backoff = 1.0 if delivered else min(backoff * 2, 30)
            self._set_feed("reconnecting", "" if delivered else (self.stream_error or "No picture from this source"))
            self.stop_event.wait(backoff)

    def push_frame(self, frame):
        """A frame sent by the phone page. Returns False when this camera is not accepting."""
        if self.settings["source"]["type"] != "phone" or self.stop_event.is_set() or not self.settings["enabled"]:
            return False
        if not self.push_lock.acquire(blocking=False):
            return True  # another frame is being handled; drop this one
        try:
            now = time.monotonic()
            with self.lock:
                too_soon = self.last_frame_at is not None and now - self.last_frame_at < 1 / PHONE_MAX_FPS
            if not too_soon:
                self._on_frame(frame, now)
        finally:
            self.push_lock.release()
        return True

    def _read_stream(self, url):
        if is_hls(url):
            player = HlsPlayer(url, self._on_frame, self.stop_event)
            self.hls = player
            try:
                delivered = player.run()
                if not delivered and player.fatal:
                    self.stream_error = str(player.fatal)
                return delivered
            except Unsupported as exc:
                log.info("Camera %s: %s; using FFmpeg's reader", self.id, exc)
            finally:
                self.hls = None
        capture = open_stream(url)
        delivered = False
        # HLS (most public traffic cameras) arrives a few seconds of video at a time. Play
        # each burst back at its own timestamps so dwell timing and the still check see
        # real time; RTSP and MJPEG already arrive in real time.
        paced = urlsplit(url).path.lower().endswith(".m3u8")
        clock = last_pts = None
        try:
            if not capture.isOpened():
                return False
            while not self.stop_event.is_set():
                ok, frame = capture.read()
                if not ok:
                    break
                delivered = True
                if paced:
                    pts = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
                    step = pts - last_pts if last_pts is not None else None
                    if step is None or not 0 < step < 1:
                        fps = capture.get(cv2.CAP_PROP_FPS)
                        step = 1 / fps if math.isfinite(fps) and 1 <= fps <= 60 else 1 / 25
                    last_pts = pts
                    clock = time.monotonic() if clock is None else clock + step
                    delay = clock - time.monotonic()
                    if delay > 0:
                        self.stop_event.wait(min(delay, 1))
                    elif delay < -0.5:  # waited for the next chunk; carry on from now
                        clock = time.monotonic()
                self._on_frame(frame, time.monotonic())
        finally:
            capture.release()
        return delivered

    def _play_clips(self, source):
        delivered = False
        offset = source["offset"]
        while not self.stop_event.is_set():
            for name in source["files"]:
                capture = cv2.VideoCapture(str(self.manager.data / name))
                try:
                    if not capture.isOpened():
                        return delivered
                    fps = capture.get(cv2.CAP_PROP_FPS)
                    period = 1 / fps if math.isfinite(fps) and fps > 0 else 1 / 25
                    if offset:
                        capture.set(cv2.CAP_PROP_POS_MSEC, offset * 1000)
                        offset = 0
                    deadline = time.monotonic()
                    while not self.stop_event.is_set():
                        ok, frame = capture.read()
                        if not ok:
                            break
                        delivered = True
                        deadline += period
                        delay = deadline - time.monotonic()
                        if delay > 0:
                            self.stop_event.wait(delay)
                        elif delay < -0.5:
                            deadline = time.monotonic()
                        self._on_frame(frame, time.monotonic())
                finally:
                    capture.release()
                if self.stop_event.is_set():
                    break
        return delivered

    def _on_frame(self, frame, now):
        # A frame is "still" when under 2% of a sparse pixel grid changed by more than 6 levels.
        # Compression flicker stays far below that; live traffic changes 5% or more.
        sample = frame[::16, ::16].astype(np.int16)
        unchanged = (self.previous_sample is not None and self.previous_sample.shape == sample.shape
                     and (np.abs(sample - self.previous_sample).max(axis=2) > STILL_PIXEL_LEVELS).mean()
                     < STILL_PIXEL_SHARE)
        self.previous_sample = sample
        preview_due = now - self.last_preview_at >= 1 / PREVIEW_FPS - 0.005
        small = small_jpeg = focus_jpeg = None
        if preview_due:
            self.last_preview_at = now
            small = fit(frame, PREVIEW_SIDE)
            small_jpeg = jpeg(small, 72)
            if self.focus_viewers:
                focus_jpeg = jpeg(fit(frame, FOCUS_SIDE), 82)
        finished = []
        with self.lock:
            self.feed_state = "live"
            self.error = ""
            sequence = (self.latest[2] if self.latest else 0) + 1
            self.latest = (frame, now, sequence)
            self.frame_size = (frame.shape[1], frame.shape[0])
            self.last_frame_at = now
            self.unchanged_since = (self.unchanged_since or now) if unchanged else None
            if small_jpeg:
                self.preview = (self.preview[0] + 1, small_jpeg)
                self.ring.append((now, small_jpeg))
                if focus_jpeg:
                    self.focus_preview = (self.focus_preview[0] + 1, focus_jpeg)
                for clip in self.pending_clips:
                    clip["frames"].append((now, small_jpeg))
            finished = [clip for clip in self.pending_clips if now >= clip["until"]]
            self.pending_clips = [clip for clip in self.pending_clips if now < clip["until"]]
        for clip in finished:
            self.manager.finish_clip(clip)

    # -- scheduler side

    def take_frame(self):
        with self.lock:
            if not self.latest or self.latest[2] == self.taken_sequence:
                return None
            self.taken_sequence = self.latest[2]
            return self.latest

    def flush_stale_clips(self, now):
        with self.lock:
            stale = [clip for clip in self.pending_clips if now >= clip["until"] + 3]
            self.pending_clips = [clip for clip in self.pending_clips if clip not in stale]
        for clip in stale:
            self.manager.finish_clip(clip)

    def unchanged_for(self, now):
        with self.lock:
            return 0 if self.unchanged_since is None else now - self.unchanged_since

    def status(self, now):
        with self.lock:
            settings = self.settings
            feed = self.feed_state
            if not settings["enabled"]:
                feed = "disabled"
            elif feed == "live" and self.last_frame_at is not None and now - self.last_frame_at > NO_SIGNAL_SECONDS:
                feed = "no-signal"
            gaps = [b - a for a, b in zip(self.sample_times, list(self.sample_times)[1:])]
            sample_gap = (sum(gaps) / len(gaps)) if gaps else None
            unchanged = self.unchanged_since is not None and now - self.unchanged_since >= UNCHANGED_SECONDS
            source = settings["source"]
            if source["type"] == "clips":
                label = " → ".join(self.manager.clips.get(f, f) for f in source["files"])
            elif source["type"] == "phone":
                label = f"Phone camera · pairing code {source['code']}"
            else:
                label = mask_url(source["url"])
            return {
                "id": settings["id"], "name": settings["name"], "enabled": settings["enabled"],
                "source": ({**source, "url": mask_url(source["url"])} if source["type"] == "stream"
                           else source),
                "source_label": label, "test_source": source["type"] == "clips",
                "zone": settings["zone"], "dwell": settings["dwell"],
                "confidence": settings["confidence"], "sample_hz": settings["sample_hz"],
                "object": settings.get("object", DEFAULT_OBJECT), "feed": feed, "error": self.error, "quality": self.quality,
                "unchanged_feed": unchanged, "zone_set": bool(settings["zone"]),
                "frame_size": self.frame_size, "tracks": self.tracks,
                "sample_gap": round(sample_gap, 3) if sample_gap else None,
                "slow_sampling": bool(sample_gap and sample_gap > SLOW_SAMPLING_SECONDS),
                "network": self.hls.network_status() if self.hls else None,
            }


# ---------------------------------------------------------------- all cameras


class CameraManager:
    def __init__(self, config_path, store, detector, detector_lock, detect, data=ROOT / "data"):
        self.config_path = Path(config_path)
        self.store = store
        self.detector = detector
        self.detector_lock = detector_lock
        self.detect = detect
        self.data = Path(data)
        self.clips = test_clips(self.data)
        self.cameras = {}
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.encoder = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clip")
        self.inference_log = deque(maxlen=400)
        self.retention_days = 7
        self.revision = 0
        self.scheduler = None

    # -- configuration file

    def load(self):
        if not self.config_path.is_file():
            example = self.data / "cameras.example.json"
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(example, self.config_path)
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.retention_days = int(raw.get("retention_days", 7))
        for item in raw.get("cameras", [])[:MAX_CAMERAS]:
            try:
                settings = normalize_camera(item, self.clips)
            except ValueError as exc:
                log.warning("Skipping camera %s: %s", item.get("name"), exc)
                continue
            self.cameras[settings["id"]] = Camera(settings, self)

    def save(self):
        with self.lock:
            data = {"retention_days": self.retention_days,
                    "cameras": [camera.settings for camera in self.cameras.values()]}
            temporary = self.config_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.config_path)
            self.revision += 1

    # -- lifecycle

    def start(self):
        self.store.purge_older_than(self.retention_days)
        for camera in self.cameras.values():
            if camera.settings["enabled"]:
                camera.start()
        self.scheduler = threading.Thread(target=self._schedule, name="camera-scheduler", daemon=True)
        self.scheduler.start()

    def stop(self):
        self.stop_event.set()
        for camera in list(self.cameras.values()):
            camera.stop()
        if self.scheduler:
            self.scheduler.join(timeout=5)
        self.encoder.shutdown(wait=True, cancel_futures=False)

    # -- editing

    def add(self, raw):
        with self.lock:
            if len(self.cameras) >= MAX_CAMERAS:
                raise ValueError(f"The wall supports up to {MAX_CAMERAS} cameras")
            settings = normalize_camera({**raw, "id": None}, self.clips)
            camera = Camera(settings, self)
            self.cameras[settings["id"]] = camera
            self.save()
        if settings["enabled"]:
            camera.start()
        return camera.status(time.monotonic())

    def update(self, camera_id, raw):
        with self.lock:
            camera = self.cameras.get(camera_id)
            if camera is None:
                raise KeyError(camera_id)
            settings = normalize_camera({**raw, "id": camera_id}, self.clips, camera.settings)
            was_enabled = camera.settings["enabled"]
            source_changed = camera.configure(settings)
            self.save()
        if was_enabled and (source_changed or not settings["enabled"]):
            camera.stop()
            with camera.lock:
                camera.latest, camera.preview, camera.feed_state = None, (camera.preview[0] + 1, None), "connecting"
        if settings["enabled"] and (source_changed or not was_enabled):
            camera.start()
        return camera.status(time.monotonic())

    def phone_camera(self, code):
        with self.lock:
            return next((c for c in self.cameras.values()
                         if c.settings["source"].get("type") == "phone"
                         and secrets.compare_digest(c.settings["source"]["code"], code)), None)

    def remove(self, camera_id):
        with self.lock:
            camera = self.cameras.pop(camera_id, None)
            if camera is None:
                raise KeyError(camera_id)
            self.save()
        camera.stop()

    def set_retention(self, days):
        if not isinstance(days, int) or not 1 <= days <= 90:
            raise ValueError("Keep evidence for 1 to 90 days")
        self.retention_days = days
        self.save()
        self.store.purge_older_than(days)

    # -- views

    def statuses(self):
        now = time.monotonic()
        with self.lock:
            cameras = list(self.cameras.values())
        return [camera.status(now) for camera in cameras]

    def get(self, camera_id):
        with self.lock:
            return self.cameras.get(camera_id)

    def load_fraction(self, window=5.0):
        now = time.monotonic()
        busy = sum(duration for finished, duration in list(self.inference_log) if now - finished <= window)
        return min(1.0, busy / window)

    # -- scheduling and detection

    def _schedule(self):
        last_purge = time.monotonic()
        while not self.stop_event.is_set():
            now = time.monotonic()
            with self.lock:
                cameras = [c for c in self.cameras.values() if c.settings["enabled"]]
            for camera in cameras:
                camera.flush_stale_clips(now)
            due = [c for c in cameras if c.next_due <= now]
            chosen = None
            for camera in sorted(due, key=lambda c: c.next_due):
                taken = camera.take_frame()
                if taken:
                    chosen = camera, taken
                    break
            if chosen is None:
                waits = [c.next_due - now for c in cameras if c.next_due > now]
                self.stop_event.wait(min([0.01] + waits) if waits else 0.01)
            else:
                camera, (frame, frame_time, _) = chosen
                camera.next_due = now + 1 / camera.settings["sample_hz"]
                try:
                    self._process(camera, frame, frame_time)
                except Exception:
                    log.exception("Camera %s: detection failed", camera.id)
            if now - last_purge > 3600:
                last_purge = now
                self.store.purge_older_than(self.retention_days)

    def _process(self, camera, frame, frame_time):
        settings = camera.settings
        image = fit(frame, MAX_PROCESSED_SIDE)
        started = time.perf_counter()
        with self.detector_lock:
            result = self.detect(image, self.detector, settings.get("object", DEFAULT_OBJECT), settings["confidence"])
        self.inference_log.append((time.monotonic(), time.perf_counter() - started))
        zone = settings["zone"]
        events = []
        with camera.lock:
            if camera.settings is not settings:
                return  # settings changed during detection; this sample belongs to the old ones
            camera.sample_times.append(frame_time)
            camera.quality = result["quality"]
            if result["quality"] != "usable":
                camera.monitor.reset()
                camera.tracks = []
            elif not zone:
                camera.monitor.reset()
                camera.tracks = [{"id": None, "box": box, "state": "outside", "seconds": 0}
                                 for box in result["boxes"]]
            else:
                observed = camera.monitor.update(result["boxes"], frame_time,
                                                 lambda box: region_overlap(zone, box))
                camera.tracks = observed["tracks"]
                events = observed["events"]
        for event in events:
            self._record(camera, settings, result, event, image, frame_time)

    def _record(self, camera, settings, result, event, image, frame_time):
        box = event["box"]
        score = result["scores"][result["boxes"].index(box)]
        record = self.store.add(
            camera_id=settings["id"], camera_name=settings["name"],
            test_source=settings["source"]["type"] == "clips", dwell_s=event["seconds"],
            threshold_s=settings["dwell"], score=score,
            confidence_threshold=settings["confidence"],
            object_class=settings.get("object", DEFAULT_OBJECT), overlap=region_overlap(settings["zone"], box), box=box, zone=settings["zone"],
            unchanged_feed=camera.unchanged_for(frame_time) >= UNCHANGED_SECONDS,
            snapshot=jpeg(image, 85), thumbnail=thumbnail(image, box))
        lead = settings["dwell"] + CLIP_LEAD_SECONDS
        with camera.lock:
            frames = [item for item in camera.ring if item[0] >= frame_time - lead]
            camera.pending_clips.append({"event_id": record["id"], "frames": frames,
                                         "until": frame_time + CLIP_AFTER_SECONDS})
        log.info("Event on %s after %.1f s (score %.2f)", settings["name"], event["seconds"], score)

    def finish_clip(self, clip):
        frames = clip["frames"]
        if len(frames) < 2:
            return
        duration = frames[-1][0] - frames[0][0]
        fps = max(1.0, min(30.0, (len(frames) - 1) / duration)) if duration > 0 else PREVIEW_FPS
        folder = self.store.folder(clip["event_id"])

        def work():
            try:
                folder.mkdir(parents=True, exist_ok=True)
                encode_clip([data for _, data in frames], fps, folder / "clip.mp4")
                self.store.mark_clip(clip["event_id"])
            except Exception as exc:
                log.warning("Clip for event %s failed: %s", clip["event_id"], exc)

        try:
            self.encoder.submit(work)
        except RuntimeError:
            pass  # shutting down
