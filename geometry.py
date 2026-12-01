"""Pure geometry and temporal decisions for the monitored road region."""

from dataclasses import dataclass
from typing import Iterable

Point = tuple[float, float]
Box = tuple[float, float, float, float]  # x1, y1, x2, y2


def polygon_area(points: Iterable[Point]) -> float:
    pts = list(points)
    if len(pts) < 3:
        return 0.0
    return abs(sum(pts[i][0] * pts[(i + 1) % len(pts)][1]
                   - pts[(i + 1) % len(pts)][0] * pts[i][1]
                   for i in range(len(pts)))) / 2.0


def _clip_edge(points: list[Point], inside, intersection) -> list[Point]:
    if not points:
        return []
    result: list[Point] = []
    previous = points[-1]
    for current in points:
        previous_inside = inside(previous)
        current_inside = inside(current)
        if current_inside != previous_inside:
            result.append(intersection(previous, current))
        if current_inside:
            result.append(current)
        previous = current
    return result


def polygon_box_overlap_ratio(polygon: Iterable[Point], box: Box) -> float:
    """Intersection area divided by object box area, in [0, 1]."""
    x1, y1, x2, y2 = box
    box_area = (x2 - x1) * (y2 - y1)
    if box_area <= 0:
        return 0.0
    clipped = list(polygon)
    for axis, bound, keep_greater in ((0, x1, True), (0, x2, False),
                                       (1, y1, True), (1, y2, False)):
        def inside(p: Point, axis=axis, bound=bound, keep_greater=keep_greater) -> bool:
            return p[axis] >= bound if keep_greater else p[axis] <= bound

        def intersection(a: Point, b: Point, axis=axis, bound=bound) -> Point:
            delta = b[axis] - a[axis]
            fraction = 0.0 if delta == 0 else (bound - a[axis]) / delta
            return (a[0] + fraction * (b[0] - a[0]),
                    a[1] + fraction * (b[1] - a[1]))

        clipped = _clip_edge(clipped, inside, intersection)
    return min(1.0, polygon_area(clipped) / box_area)


def scale_roi(normalized: Iterable[Point], width: int, height: int) -> list[Point]:
    points = list(normalized)
    if len(points) < 3 or any(not (0 <= x <= 1 and 0 <= y <= 1) for x, y in points):
        raise ValueError("ROI must have at least 3 points, each coordinate in [0, 1]")
    if polygon_area(points) < 1e-6:
        raise ValueError("ROI polygon has zero area")
    turns = []
    for index in range(len(points)):
        a, b, c = (points[index - 1], points[index], points[(index + 1) % len(points)])
        cross = ((b[0] - a[0]) * (c[1] - b[1])
                 - (b[1] - a[1]) * (c[0] - b[0]))
        if abs(cross) > 1e-9:
            turns.append(cross > 0)
    if not turns or any(turn != turns[0] for turn in turns):
        raise ValueError("ROI must be a convex polygon with ordered vertices")
    return [(x * width, y * height) for x, y in points]


@dataclass
class DebouncedBarrier:
    """Switches on/off only after a configurable run of agreeing frames."""

    on_frames: int = 3
    off_frames: int = 5
    blocked: bool = False
    _on_count: int = 0
    _off_count: int = 0

    def __post_init__(self) -> None:
        if self.on_frames < 1 or self.off_frames < 1:
            raise ValueError("on_frames and off_frames must be positive")

    def update(self, raw_blocked: bool) -> bool:
        if raw_blocked:
            self._on_count += 1
            self._off_count = 0
            if self._on_count >= self.on_frames:
                self.blocked = True
        else:
            self._off_count += 1
            self._on_count = 0
            if self._off_count >= self.off_frames:
                self.blocked = False
        return self.blocked
