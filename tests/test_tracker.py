"""The Python tracker must make the same decisions as the browser tracker.

Run with:  .venv\\Scripts\\python.exe -B -m unittest discover -s tests
"""

import json
import math
from pathlib import Path
import random
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracker import ParkingMonitor, region_overlap  # noqa: E402

ZONE = [[0.3, 0.42], [0.44, 0.42], [0.46, 0.63], [0.3, 0.63]]


def random_box(rng):
    width, height = rng.uniform(0.03, 0.3), rng.uniform(0.03, 0.3)
    x, y = rng.uniform(0, 1 - width), rng.uniform(0, 1 - height)
    return [x, y, x + width, y + height]


def random_sequence(rng):
    """Mix of parked, passing, jittering, hidden and invalid objects with irregular time."""
    objects = []
    for _ in range(rng.randint(1, 4)):
        box = random_box(rng)
        if rng.random() < 0.6:  # start near the zone so dwell timing actually happens
            box = [0.3 + rng.uniform(-0.05, 0.08), 0.42 + rng.uniform(-0.05, 0.1)]
            box += [box[0] + rng.uniform(0.04, 0.1), box[1] + rng.uniform(0.05, 0.12)]
        objects.append({"box": box, "speed": rng.choice([0, 0, 0.002, 0.02, 0.06]),
                        "jitter": rng.choice([0, 0.002, 0.01]), "drop": rng.choice([0, 0.1, 0.3])})
    steps, time = [], rng.uniform(0, 3)
    for _ in range(rng.randint(20, 90)):
        boxes = []
        for item in objects:
            x1, y1, x2, y2 = item["box"]
            shift = item["speed"] + rng.uniform(-item["jitter"], item["jitter"])
            item["box"] = [x1 + shift, y1, x2 + shift, y2]
            if rng.random() >= item["drop"]:
                boxes.append([round(v, 6) for v in item["box"]])
        if rng.random() < 0.03:
            boxes.append([0.6, 0.2, 0.4, 0.5])  # inverted box: both trackers must drop it
        rng.shuffle(boxes)
        step = {"time": round(time, 4), "boxes": boxes}
        if rng.random() < 0.02:
            step["reset"] = True
        steps.append(step)
        roll = rng.random()
        time += (0 if roll < 0.04 else -1.5 if roll < 0.06 else 2.0 if roll < 0.09
                 else rng.uniform(0.08, 0.6))
        time = max(time, 0)
    return {"dwell": rng.choice([1, 2, 3, 5]), "zone": ZONE, "steps": steps}


def replay_python(case):
    monitor = ParkingMonitor(case["dwell"])
    results = []
    for step in case["steps"]:
        if step.get("reset"):
            monitor.reset()
        results.append(monitor.update(step["boxes"], step["time"],
                                      lambda box: region_overlap(case["zone"], box)))
    return results


def close(a, b):
    if isinstance(a, float) or isinstance(b, float):
        return isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(a - b) <= 1e-9
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(close(a[key], b[key]) for key in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(close(x, y) for x, y in zip(a, b))
    return a == b


@unittest.skipIf(shutil.which("node") is None, "Node.js is needed to run the browser tracker")
class BrowserParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = random.Random(1901)
        cls.cases = [random_sequence(rng) for _ in range(300)]
        cls.overlap_inputs = []
        for _ in range(500):
            points = [[rng.random(), rng.random()] for _ in range(rng.randint(3, 7))]
            cls.overlap_inputs.append({"zone": points, "box": random_box(rng)})
        cls.overlap_inputs.append({"zone": ZONE, "box": [0.31, 0.43, 0.4, 0.6]})
        payload = json.dumps({"cases": cls.cases, "overlaps": cls.overlap_inputs})
        output = subprocess.run(["node", str(ROOT / "tools" / "parity.mjs")], input=payload,
                                capture_output=True, encoding="utf-8", check=True).stdout
        cls.browser = json.loads(output)

    def test_overlap_matches(self):
        for given, expected in zip(self.overlap_inputs, self.browser["areas"]):
            self.assertTrue(close(region_overlap(given["zone"], given["box"]), expected), given)

    def test_tracks_and_events_match(self):
        events = 0
        for number, (case, expected) in enumerate(zip(self.cases, self.browser["replays"])):
            actual = replay_python(case)
            for step, (mine, theirs) in enumerate(zip(actual, expected)):
                self.assertTrue(close(mine, theirs), f"case {number} step {step}: {mine} != {theirs}")
            events += sum(len(result["events"]) for result in actual)
        self.assertGreater(events, 20, "the random cases should exercise alerts")


class TrackerBasics(unittest.TestCase):
    def test_stationary_box_alerts_once(self):
        monitor = ParkingMonitor(5)
        box = [0.2, 0.2, 0.4, 0.4]
        events = [monitor.update([box], float(t), lambda _: 0.5)["events"] for t in range(8)]
        self.assertEqual([len(e) for e in events], [0, 0, 0, 0, 0, 1, 0, 0])

    def test_invalid_dwell_rejected(self):
        with self.assertRaises(ValueError):
            ParkingMonitor(0)


if __name__ == "__main__":
    unittest.main()
