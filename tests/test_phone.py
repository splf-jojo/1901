"""Phone cameras: pairing, frame upload into a camera, and the certificate."""

import json
from pathlib import Path
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cameras import CameraManager, normalize_camera  # noqa: E402
from events import EventStore  # noqa: E402
from phone import MAX_FAILURES, PhoneServer, certificate  # noqa: E402

ZONE = [[0.3, 0.42], [0.44, 0.42], [0.46, 0.63], [0.3, 0.63]]
BOX = [0.33, 0.45, 0.4, 0.6]


class Reply:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    @property
    def text(self):
        return self.body.decode()

    def json(self):
        return json.loads(self.body)


class Client:
    """Talks HTTPS to the phone server and trusts only its own certificate."""

    def __init__(self, port, cert):
        self.base = f"https://127.0.0.1:{port}"
        self.context = ssl.create_default_context(cafile=str(cert))

    def request(self, method, path, content=None, json_body=None, headers=None):
        headers = dict(headers or {})
        if json_body is not None:
            content = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=content, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, context=self.context, timeout=10) as response:
                return Reply(response.status, response.read())
        except urllib.error.HTTPError as error:
            return Reply(error.code, error.read())

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, content=None, json=None, headers=None):
        return self.request("POST", path, content, json, headers)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def frame_bytes(seed):
    image = np.random.default_rng(seed).integers(0, 255, (360, 640, 3), dtype=np.uint8)
    return cv2.imencode(".jpg", image)[1].tobytes()


class PhoneCameras(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        (self.folder / "cameras.json").write_text('{"retention_days": 7, "cameras": []}', encoding="utf-8")
        self.store = EventStore(self.folder)

        def detect(image, detector, object_class, confidence):
            return {"boxes": [list(BOX)], "scores": [0.9], "quality": "usable"}

        self.manager = CameraManager(self.folder / "cameras.json", self.store, None, threading.Lock(), detect,
                                     self.folder)
        self.manager.load()
        self.manager.start()
        self.camera = self.manager.add({"name": "Hall phone", "source": {"type": "phone"}, "zone": ZONE,
                                        "dwell": 3, "sample_hz": 5, "object": "person"})
        self.code = self.camera["source"]["code"]
        port = free_port()
        self.server = PhoneServer(lambda: self.manager, ROOT / "web", self.folder, port)
        self.server.start()
        self.client = Client(port, self.folder / "phone-tls" / "phone-cert.pem")

    def tearDown(self):
        self.server.stop()
        self.manager.stop()
        self.store.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def send(self, seed, code=None):
        return self.client.post("/phone/frame", content=frame_bytes(seed),
                                headers={"Content-Type": "image/jpeg", "X-Pairing-Code": code or self.code})

    def test_code_is_kept_when_the_camera_is_edited(self):
        self.assertRegex(self.code, r"^\d{6}$")
        previous = self.manager.get(self.camera["id"]).settings
        edited = normalize_camera({"name": "Renamed", "source": {"type": "phone"}}, {}, previous)
        self.assertEqual(edited["source"]["code"], self.code)

    def test_page_and_pairing(self):
        page = self.client.get("/phone")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Pairing code", page.text)
        self.assertEqual(self.client.post("/phone/pair", json={"code": self.code}).json()["name"], "Hall phone")
        self.assertEqual(self.client.post("/phone/pair", json={"code": "12345"}).status_code, 403)
        self.assertEqual(self.client.post("/phone/pair", content=b"not json").status_code, 403)
        self.assertEqual(self.client.get("/api/cameras").status_code, 404)  # the console is not exposed

    def test_wrong_codes_pause_pairing(self):
        wrong = "000000" if self.code != "000000" else "111111"
        for _ in range(MAX_FAILURES):
            self.assertEqual(self.client.post("/phone/pair", json={"code": wrong}).status_code, 403)
        self.assertEqual(self.client.post("/phone/pair", json={"code": self.code}).status_code, 429)

    def test_frames_feed_the_camera_and_raise_an_event(self):
        self.assertEqual(self.manager.statuses()[0]["feed"], "connecting")
        self.assertEqual(self.send(1, code="999999" if self.code != "999999" else "888888").status_code, 403)
        self.assertEqual(self.client.post("/phone/frame", content=b"junk",
                                          headers={"X-Pairing-Code": self.code}).status_code, 422)
        deadline = time.monotonic() + 15
        seed = 0
        while time.monotonic() < deadline and not self.store.query():
            seed += 1
            self.assertEqual(self.send(seed).status_code, 204)
            time.sleep(0.1)
        status = self.manager.statuses()[0]
        self.assertEqual(status["feed"], "live")
        self.assertEqual(status["frame_size"], (640, 360))
        events = self.store.query()
        self.assertTrue(events, "no event from phone frames")
        self.assertEqual(events[0]["object_class"], "person")

    def test_turned_off_camera_refuses_frames(self):
        self.manager.update(self.camera["id"], {**self.camera, "enabled": False})
        self.assertEqual(self.send(1).status_code, 409)


class Certificate(unittest.TestCase):
    def test_self_signed_certificate_is_made_once(self):
        folder = Path(tempfile.mkdtemp())
        try:
            cert, key = certificate(folder)
            self.assertIn(b"BEGIN CERTIFICATE", cert.read_bytes())
            first = cert.read_bytes()
            certificate(folder)
            self.assertEqual(cert.read_bytes(), first)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
