"""Server-side port of web/parking.mjs and web/region.mjs.

The camera wall times every camera on the server, so the browser tracker needs an exact
Python twin. tests/test_tracker.py replays the same sequences through both versions and
requires identical tracks and events.
"""

import math

MIN_ZONE_OVERLAP = 0.15
MIN_EVIDENCE_FRAMES = 3
MAX_SAMPLE_GAP = 1.25
MAX_OCCLUSION_GAP = 0.75
MAX_STATIONARY_DRIFT = 0.22
MAX_STATIONARY_SIZE_CHANGE = 1.35
FLOAT_TOLERANCE = 1e-9


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def valid_box(box):
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(_finite(v) for v in box):
        return False
    x1, y1, x2, y2 = box
    return x1 >= 0 and y1 >= 0 and x2 <= 1 and y2 <= 1 and x2 > x1 and y2 > y1


def footprint(box):
    x1, y1, x2, y2 = box
    return {"x": (x1 + x2) / 2, "y": (y1 + y2) / 2, "width": x2 - x1, "height": y2 - y1}


def center_distance(a, b):
    dx = (a["x"] - b["x"]) / min(a["width"], b["width"])
    dy = (a["y"] - b["y"]) / min(a["height"], b["height"])
    return math.hypot(dx, dy)


def size_change(a, b):
    return max(a["width"] / b["width"], b["width"] / a["width"],
               a["height"] / b["height"], b["height"] / a["height"])


def intersection_over_union(a, b):
    intersection = (max(0, min(a[2], b[2]) - max(a[0], b[0]))
                    * max(0, min(a[3], b[3]) - max(a[1], b[1])))
    return intersection / ((a[2] - a[0]) * (a[3] - a[1])
                           + (b[2] - b[0]) * (b[3] - b[1]) - intersection)


def stationary(a, b):
    return (center_distance(a, b) <= MAX_STATIONARY_DRIFT
            and size_change(a, b) <= MAX_STATIONARY_SIZE_CHANGE)


def region_overlap(points, box):
    """Share of the box area inside the zone polygon, in [0, 1]."""
    x1, y1, x2, y2 = box
    if x2 <= x1 or y2 <= y1:
        return 0
    clipped = [list(point) for point in points]
    for axis, bound, direction in ((0, x1, 1), (0, x2, -1), (1, y1, 1), (1, y2, -1)):
        if len(clipped) < 3:
            return 0
        clipped_next = []
        previous = clipped[-1]
        for point in clipped:
            inside = (point[axis] - bound) * direction >= 0
            previous_inside = (previous[axis] - bound) * direction >= 0
            if inside != previous_inside:
                proportion = (bound - previous[axis]) / (point[axis] - previous[axis])
                clipped_next.append([value + proportion * (point[index] - value)
                                     for index, value in enumerate(previous)])
            if inside:
                clipped_next.append(point)
            previous = point
        clipped = clipped_next
    twice_area = 0
    for index, (x, y) in enumerate(clipped):
        next_x, next_y = clipped[(index + 1) % len(clipped)]
        twice_area = twice_area + x * next_y - y * next_x
    return min(1, abs(twice_area) / (2 * (x2 - x1) * (y2 - y1)))


class _Track:
    __slots__ = ("id", "anchor", "seconds", "frames", "alerted", "box", "footprint", "last_time")

    def __init__(self, track_id):
        self.id = track_id
        self.anchor = None
        self.seconds = 0
        self.frames = 0
        self.alerted = False
        self.box = None
        self.footprint = None
        self.last_time = None


def _match_tracks(tracks, detections, time, previous_time):
    candidates = []
    order = 0
    for track in tracks:
        gap = MAX_SAMPLE_GAP if track.last_time == previous_time else MAX_OCCLUSION_GAP
        if time - track.last_time > gap:
            continue
        for index, detection in enumerate(detections):
            if size_change(track.footprint, detection["footprint"]) > 2.5:
                continue
            iou = intersection_over_union(track.box, detection["box"])
            distance = center_distance(track.footprint, detection["footprint"])
            if iou >= 0.2 or distance <= 0.6:
                candidates.append((iou + 0.2 / (1 + distance), order, track, index))
                order += 1
    # JavaScript's sort is stable, so equal scores keep insertion order here too.
    candidates.sort(key=lambda item: (-item[0], item[1]))
    matches = {}
    matched_tracks = set()
    for _, _, track, index in candidates:
        if id(track) in matched_tracks or index in matches:
            continue
        matched_tracks.add(id(track))
        matches[index] = track
    return matches


def _identify_state(track, detection, inside, time, previous_time, dwell_seconds):
    if not inside:
        track.anchor = None
        track.seconds = 0
        track.frames = 0
        track.alerted = False
        return "outside"
    moved = track.anchor is not None and (
        not stationary(track.anchor, detection["footprint"])
        or not stationary(track.footprint, detection["footprint"]))
    if track.anchor is None or moved:
        track.anchor = detection["footprint"]
        track.seconds = 0
        track.frames = 1
        track.alerted = False
        return "moving" if moved else "pending"
    if track.last_time == previous_time:
        track.seconds += time - track.last_time
    track.frames += 1
    if track.seconds + FLOAT_TOLERANCE >= dwell_seconds and track.frames >= MIN_EVIDENCE_FRAMES:
        return "alert"
    return "pending"


class ParkingMonitor:
    def __init__(self, dwell_seconds=5):
        if not _finite(dwell_seconds) or dwell_seconds <= 0:
            raise ValueError("dwell_seconds must be a positive number")
        self.dwell_seconds = dwell_seconds
        self._next_id = 1
        self.reset()

    def reset(self):
        self._tracks = []
        self._visible = []
        self._last_time = None

    def update(self, boxes, time, overlaps):
        """Same contract as ParkingMonitor.update in web/parking.mjs."""
        if not _finite(time) or time < 0 or not isinstance(boxes, list) or not callable(overlaps):
            self.reset()
            return {"tracks": [], "events": []}
        if time == self._last_time:
            return {"tracks": self._visible, "events": []}
        if self._last_time is not None and (time < self._last_time
                                            or time - self._last_time > MAX_SAMPLE_GAP):
            self.reset()

        detections = [{"box": box, "footprint": footprint(box)} for box in boxes if valid_box(box)]
        matches = _match_tracks(self._tracks, detections, time, self._last_time)
        next_tracks = []
        events = []
        visible = []
        for index, detection in enumerate(detections):
            track = matches.get(index)
            if track is None:
                track = _Track(self._next_id)
                self._next_id += 1
            overlap = overlaps(detection["box"])
            inside = (_finite(overlap) and overlap + FLOAT_TOLERANCE >= MIN_ZONE_OVERLAP
                      and overlap <= 1 + FLOAT_TOLERANCE)
            state = _identify_state(track, detection, inside, time, self._last_time,
                                    self.dwell_seconds)
            track.box = detection["box"]
            track.footprint = detection["footprint"]
            track.last_time = time
            next_tracks.append(track)
            if state == "alert" and not track.alerted:
                track.alerted = True
                events.append({"id": track.id, "box": track.box, "seconds": track.seconds,
                               "time": time})
            visible.append({"id": track.id, "box": track.box, "state": state,
                            "seconds": track.seconds})

        for track in self._tracks:
            if track.last_time != time and time - track.last_time <= MAX_OCCLUSION_GAP:
                next_tracks.append(track)
        self._tracks = next_tracks
        self._visible = visible
        self._last_time = time
        return {"tracks": visible, "events": events}
