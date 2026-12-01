"""Local media viewer, live camera wall and GPU detection API."""

import argparse
from contextlib import asynccontextmanager
import json
import logging
import mimetypes
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal
from uuid import uuid4

import cv2
from fastapi import FastAPI, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import imageio_ffmpeg
import numpy as np
import uvicorn

from config import DEFAULT_CONFIDENCE, DEMO, MAX_IMAGE_BYTES, MAX_PIXELS, MAX_VIDEO_BYTES, MODEL, ROOT
from cameras import CameraManager
from detector import YoloXDetector
from events import EventStore
from security import LocalOnly
from wall_api import wall_routes


# Windows can map .mjs to text/plain in the registry, and browsers refuse to run module
# scripts served that way. Register the JavaScript types explicitly.
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/javascript", ".js")

ObjectClass = Literal["motorcycle", "car", "bicycle", "person"]
OBJECT_CLASSES = ("motorcycle", "car", "bicycle", "person")
PHOTO_TYPES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_TYPES = {".mp4", ".webm", ".mov", ".avi", ".mkv"}
WEB_TYPES = PHOTO_TYPES | {".mp4", ".webm"}


class RevalidatedFiles(StaticFiles):
    """Static files the browser must revalidate, so an update is never served stale."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def media_entry(key: str, label: str, path: Path):
    kind = "image" if path.suffix.lower() in PHOTO_TYPES else "video"
    return {"id": key, "name": label, "kind": kind, "url": f"/media/{key}"}


def read_photo(data: bytes):
    try:
        frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        frame = None
    if frame is None or frame.shape[0] * frame.shape[1] > MAX_PIXELS:
        raise HTTPException(415, "Invalid image")
    return frame


def make_browser_video(source: Path, destination: Path):
    capture = cv2.VideoCapture(str(source))
    try:
        valid, frame = capture.read()
        if not valid:
            raise HTTPException(415, "Invalid video")
        if frame.shape[0] * frame.shape[1] > MAX_PIXELS:
            raise HTTPException(415, "Video resolution is too large")
        codec = int(capture.get(cv2.CAP_PROP_FOURCC)).to_bytes(4, "little", signed=True).lower()
        pixel_format = int(capture.get(cv2.CAP_PROP_CODEC_PIXEL_FORMAT)).to_bytes(4, "little", signed=True)
        browser_codecs = {".mp4": {b"h264", b"avc1", b"av01"}, ".webm": {b"av01", b"vp09", b"vp90", b"vp80", b"vp08"}}
        if codec in browser_codecs.get(source.suffix, ()) and pixel_format in {b"I420", b"NV12"}:
            return source
    finally:
        capture.release()

    try:
        subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-i", str(source),
             "-map", "0:v:0", "-map", "0:a:0?", "-vf", "scale='max(2,trunc(min(1920,iw)/2)*2)':-2",
             "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-movflags", "+faststart", str(destination)],
            check=True, capture_output=True, timeout=180, cwd=destination.parent,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(415, "Invalid video") from exc
    return destination


def detect_frame(image, detector, object_class, confidence):
    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if cv2.mean(gray)[0] < 26:
        return {"boxes": [], "scores": [], "quality": "low-light"}
    detections = detector.detect(image)
    objects = [item for item in detections if item.label == object_class and item.confidence >= confidence]
    boxes = [[x1 / width, y1 / height, x2 / width, y2 / height]
             for item in objects for x1, y1, x2, y2 in (item.box,)]
    return {"boxes": boxes, "scores": [round(item.confidence, 4) for item in objects],
            "quality": "usable"}


def create_app(uploads=ROOT / "data" / "uploads", *, gpu=True, cameras=True, data=ROOT / "data",
               phone_port=None):
    uploads = Path(uploads)
    data = Path(data)
    detector_lock = Lock()

    @asynccontextmanager
    async def lifespan(application):
        cv2.setNumThreads(2)
        application.state.detector = YoloXDetector(MODEL, confidence=.15, class_names=OBJECT_CLASSES, gpu=gpu)
        detector = application.state.detector
        application.state.device_name = detector.model.device_name if gpu else "CPU (OpenCV)"
        if not gpu:
            logging.getLogger("uvicorn.error").info("YOLOX: OpenCV CPU")
        application.state.events = EventStore(data)
        application.state.cameras = None
        if cameras:
            manager = CameraManager(data / "cameras.json", application.state.events, detector,
                                    detector_lock, detect_frame, data)
            manager.load()
            manager.start()
            application.state.cameras = manager
        application.state.phone = None
        if cameras and phone_port:
            from phone import PhoneServer  # needs the cryptography package only when used
            application.state.phone = PhoneServer(lambda: application.state.cameras, ROOT / "web", data, phone_port)
            application.state.phone.start()
        try:
            with TemporaryDirectory(prefix="campus-obstruction-", ignore_cleanup_errors=True) as session:
                application.state.session_uploads = Path(session)
                yield
        finally:
            if application.state.phone is not None:
                application.state.phone.stop()
            if application.state.cameras is not None:
                application.state.cameras.stop()
            application.state.events.close()

    application = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    application.add_middleware(LocalOnly)
    application.mount("/static", RevalidatedFiles(directory=ROOT / "web"), name="static")
    application.include_router(wall_routes(ROOT / "web"))

    fixtures_path = ROOT / "data" / "parking_fixtures.json"
    library = {}
    if fixtures_path.is_file():
        fixtures = json.loads(fixtures_path.read_text(encoding="utf-8-sig"))["fixtures"]
        for fixture in fixtures:
            key = fixture["id"]
            path = ROOT / "data" / Path(fixture["file"]).name
            entry = media_entry(key, fixture["name"], path)
            entry.update(roi=fixture["roi"], dwell=fixture["dwell"], confidence=DEFAULT_CONFIDENCE)
            library[key] = (entry, path)
    else:
        library["demo"] = (media_entry("demo", "Street footage", DEMO), DEMO)

    def stored_upload(key, root):
        if len(key) != 32 or any(char not in "0123456789abcdef" for char in key):
            return None
        directory = root / key
        try:
            info = json.loads((directory / "name.json").read_text(encoding="utf-8"))
            extension = info["extension"]
            path = directory / ("media" + extension)
            if extension in WEB_TYPES and path.is_file():
                entry = media_entry(key, info["name"], path)
                entry["storage"] = "kept" if root == uploads else "session"
                return entry, path
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return None

    @application.get("/")
    def index():
        return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-cache"})

    @application.get("/api/media")
    def list_media():
        entries = [entry for entry, _ in library.values()]
        for root in (uploads, application.state.session_uploads):
            for directory in sorted(root.glob("*"), key=lambda item: item.name):
                item = stored_upload(directory.name, root)
                if item:
                    entries.append(item[0])
        return entries

    @application.get("/media/{key}")
    def serve_media(key: str):
        item = library.get(key) or stored_upload(key, uploads) or stored_upload(key, application.state.session_uploads)
        if item is None:
            raise HTTPException(404, "Media not found")
        return FileResponse(item[1], headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @application.post("/api/media")
    def upload_media(file: UploadFile, keep: bool = Form(False)):
        name = Path(file.filename or "").name
        extension = Path(name).suffix.lower()
        if extension not in PHOTO_TYPES | VIDEO_TYPES:
            raise HTTPException(415, "Unsupported file")
        limit = MAX_IMAGE_BYTES if extension in PHOTO_TYPES else MAX_VIDEO_BYTES
        if file.size is not None and file.size > limit:
            raise HTTPException(413, "File is too large")
        root = uploads if keep else application.state.session_uploads
        root.mkdir(parents=True, exist_ok=True)
        key = uuid4().hex
        with TemporaryDirectory(dir=root, prefix=".upload-") as working:
            folder = Path(working)
            source = folder / ("source" + extension)
            with source.open("wb") as destination:
                shutil.copyfileobj(file.file, destination)
            if source.stat().st_size > limit:
                raise HTTPException(413, "File is too large")
            if extension in PHOTO_TYPES:
                read_photo(source.read_bytes())
            else:
                source = make_browser_video(source, folder / "converted.mp4")
            media_dir = folder / "ready"
            media_dir.mkdir()
            saved = media_dir / ("media" + source.suffix)
            source.rename(saved)
            (media_dir / "name.json").write_text(
                json.dumps({"name": name, "extension": saved.suffix}, ensure_ascii=False), encoding="utf-8")
            media_dir.rename(root / key)
        return stored_upload(key, root)[0]

    @application.post("/api/detect")
    def detect(frame: UploadFile, object_class: ObjectClass, confidence: float = Query(.35, ge=.15, le=.85)):
        data = frame.file.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            raise HTTPException(413, "Frame is too large")
        image = read_photo(data)
        with detector_lock:
            return detect_frame(image, application.state.detector, object_class, confidence)

    return application


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--cpu", action="store_true", help="run inference with OpenCV on the CPU")
    parser.add_argument("--no-cameras", action="store_true", help="do not start the live camera wall")
    parser.add_argument("--phone", action="store_true",
                        help="let phones on this network join as cameras through their browser (HTTPS)")
    parser.add_argument("--phone-port", type=int, default=7871)
    parser.add_argument("--no-system-proxy", action="store_true",
                        help="open internet streams directly instead of through the Windows proxy")
    args = parser.parse_args()
    if not args.no_system_proxy:
        from netproxy import apply_system_proxy
        proxy = apply_system_proxy()
        if proxy:
            print(f"Internet camera streams use the proxy {proxy} (start with --no-system-proxy to turn this off)")
    uvicorn.run(create_app(gpu=not args.cpu, cameras=not args.no_cameras,
                           phone_port=args.phone_port if args.phone else None),
                host="127.0.0.1", port=args.port)
