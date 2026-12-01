"""Camera settings, the event store, and one end-to-end run of the camera manager."""

from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cameras import CameraManager, mask_url, normalize_camera, test_clips, zone_problem  # noqa: E402
from events import EventStore  # noqa: E402

CLIPS = {"street_demo.mp4": "Passing traffic", "parking_demo.mp4": "Staged stop"}
ZONE = [[0.3, 0.42], [0.44, 0.42], [0.46, 0.63], [0.3, 0.63]]


def camera(**changes):
    base = {"name": "Gate", "source": {"type": "clips", "files": ["street_demo.mp4"], "offset": 0},
            "zone": ZONE, "dwell": 5, "confidence": 0.35, "sample_hz": 4}
    base.update(changes)
    return base


class Settings(unittest.TestCase):
    def test_valid_camera_is_normalized(self):
        settings = normalize_camera(camera(), CLIPS)
        self.assertRegex(settings["id"], r"^cam-[0-9a-f]{8}$")
        self.assertEqual(settings["zone"], ZONE)
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["object"], "motorcycle")
        self.assertEqual(normalize_camera(camera(object="person"), CLIPS)["object"], "person")

    def test_bad_values_are_rejected_with_a_reason(self):
        cases = {
            "name": camera(name=""),
            "clip": camera(source={"type": "clips", "files": ["../../secret.mp4"]}),
            "scheme": camera(source={"type": "stream", "url": "file:///C:/Windows/win.ini"}),
            "dwell": camera(dwell=7),
            "confidence": camera(confidence=0.99),
            "rate": camera(sample_hz=50),
            "zone": camera(zone=[[0, 0], [1, 1], [1, 0], [0, 1]]),
            "object": camera(object="truck"),
        }
        for label, raw in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                normalize_camera(raw, CLIPS)

    def test_zone_rules(self):
        self.assertIsNone(zone_problem([]))
        self.assertIsNone(zone_problem(ZONE))
        self.assertIn("cross", zone_problem([[0, 0], [1, 1], [1, 0], [0, 1]]))
        self.assertIn("small", zone_problem([[0.5, 0.5], [0.501, 0.5], [0.5, 0.501]]))
        self.assertIn("3 to 24", zone_problem([[0, 0], [1, 1]]))

    def test_stream_password_is_masked_and_kept(self):
        url = "rtsp://admin:hunter2@192.168.1.20:554/stream1"
        self.assertEqual(mask_url(url), "rtsp://admin:••••@192.168.1.20:554/stream1")
        saved = normalize_camera(camera(source={"type": "stream", "url": url}), CLIPS)
        edited = normalize_camera(camera(name="Gate 2", source={"type": "stream", "url": mask_url(url)}),
                                  CLIPS, saved)
        self.assertEqual(edited["source"]["url"], url)
        self.assertEqual(edited["id"], saved["id"])

    def test_bundled_clips_are_listed(self):
        clips = test_clips()
        self.assertEqual(clips.get("parking_demo.mp4"), "Staged stop")


class Store(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.store = EventStore(self.folder)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def add(self, **changes):
        values = dict(camera_id="cam-a", camera_name="Gate", test_source=True, dwell_s=5.1,
                      threshold_s=5, score=0.8, confidence_threshold=0.35, overlap=0.5,
                      box=[0.1, 0.1, 0.2, 0.2], zone=ZONE, unchanged_feed=False, snapshot=b"jpeg")
        values.update(changes)
        return self.store.add(**values)

    def test_review_flow_and_counts(self):
        event = self.add()
        self.assertEqual(event["state"], "pending")
        self.assertTrue((self.store.folder(event["id"]) / "snapshot.jpg").is_file())
        reviewed = self.store.review(event["id"], "confirmed", "Blocking the ramp")
        self.assertEqual((reviewed["state"], reviewed["note"]), ("confirmed", "Blocking the ramp"))
        self.assertIsNotNone(reviewed["reviewed_at"])
        self.assertEqual(self.store.counts()["totals"]["confirmed"], 1)
        self.assertIsNone(self.store.review(event["id"], "pending")["reviewed_at"])
        with self.assertRaises(ValueError):
            self.store.review(event["id"], "approved")

    def test_filters(self):
        self.add(camera_id="cam-a")
        other = self.add(camera_id="cam-b")
        self.store.review(other["id"], "dismissed")
        self.assertEqual(len(self.store.query(camera_id="cam-a")), 1)
        self.assertEqual(len(self.store.query(state="dismissed")), 1)
        self.assertEqual(len(self.store.query(since=time.time() + 60)), 0)

    def test_delete_and_retention_remove_evidence(self):
        kept, old = self.add(), self.add()
        self.store._db.execute("UPDATE events SET created_at = ? WHERE id = ?", (time.time() - 9 * 86400, old["id"]))
        self.store._db.commit()
        self.assertEqual(self.store.purge_older_than(7), 1)
        self.assertFalse(self.store.folder(old["id"]).exists())
        self.assertTrue(self.store.delete(kept["id"]))
        self.assertFalse(self.store.folder(kept["id"]).exists())
        self.assertEqual(self.store.query(), [])

    def test_csv_export_neutralizes_formulas(self):
        event = self.add(camera_name="=HYPERLINK(\"http://x\")")
        self.store.review(event["id"], note="+cmd")
        csv_text = EventStore.export(self.store.query(), "csv")
        self.assertIn("'=HYPERLINK", csv_text)
        self.assertIn("'+cmd", csv_text)
        self.assertIn('"format_version": 2', EventStore.export(self.store.query(), "json"))


class ManagerEndToEnd(unittest.TestCase):
    """A test-clip camera with a detector stub that always sees a parked scooter."""

    def test_event_snapshot_and_clip_are_recorded(self):
        folder = Path(tempfile.mkdtemp())
        for name in ("street_demo.mp4", "parking_fixtures.json"):
            shutil.copyfile(ROOT / "data" / name, folder / name)
        (folder / "cameras.json").write_text(
            '{"retention_days": 7, "cameras": [{"id": "cam-test", "name": "Gate", "source": '
            '{"type": "clips", "files": ["street_demo.mp4"], "offset": 0}, "zone": '
            '[[0.3, 0.42], [0.44, 0.42], [0.46, 0.63], [0.3, 0.63]], "dwell": 3, '
            '"confidence": 0.35, "sample_hz": 5, "object": "person"}]}', encoding="utf-8")
        box = [0.33, 0.45, 0.4, 0.6]
        seen = []

        def detect(image, detector, object_class, confidence):
            seen.append(object_class)
            return {"boxes": [list(box)], "scores": [0.9], "quality": "usable"}

        store = EventStore(folder)
        manager = CameraManager(folder / "cameras.json", store, None, threading.Lock(), detect, folder)
        manager.load()
        manager.start()
        try:
            deadline = time.monotonic() + 20
            events = []
            while time.monotonic() < deadline:
                events = store.query()
                if events and events[0]["has_clip"]:
                    break
                time.sleep(0.2)
            status = manager.statuses()[0]
        finally:
            manager.stop()
            store.close()
        try:
            self.assertEqual(status["feed"], "live")
            self.assertTrue(events, "no event was recorded")
            event = events[0]
            self.assertGreaterEqual(event["dwell_s"], 3)
            self.assertEqual(set(seen), {"person"})
            self.assertEqual(event["object_class"], "person")
            self.assertEqual(event["box"], box)
            self.assertTrue(event["has_snapshot"])
            self.assertTrue(event["has_clip"], "the clip was not encoded")
            clip = folder / "events" / event["id"] / "clip.mp4"
            self.assertGreater(clip.stat().st_size, 1000)
            self.assertTrue((folder / "events" / event["id"] / "thumb.jpg").is_file())
        finally:
            shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
