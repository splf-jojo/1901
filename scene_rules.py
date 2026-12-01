"""Three transparent rules. No network, language model or identity inference."""
from __future__ import annotations

import math
from collections import Counter

from geometry import polygon_box_overlap_ratio, scale_roi

LIMITATION = (
    "Motorcycle is a broad model category, not a verified moped subtype. "
    "Boxes can be missed or mislabelled. Presence does not prove a road is blocked, "
    "a vehicle is parked, or that consecutive detections are the same vehicle."
)


def validate_roi(points, width=100, height=100):
    try:
        vertices = [[float(x), float(y)] for x, y in points]
        if not all(math.isfinite(v) for p in vertices for v in p):
            raise ValueError("non-finite coordinate")
        if len({tuple(p) for p in vertices}) != len(vertices):
            raise ValueError("duplicate vertices")
        for i, a in enumerate(vertices):
            b = vertices[(i + 1) % len(vertices)]
            sides = [(b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
                     for c in vertices]
            if any(s > 1e-10 for s in sides) and any(s < -1e-10 for s in sides):
                raise ValueError("self-intersecting or non-convex polygon")
        if width <= 0 or height <= 0:
            raise ValueError("invalid image dimensions")
        scale_roi(vertices, width, height)
        return vertices
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            "ROI needs at least 3 distinct vertices in perimeter order, "
            "forming a convex polygon. Coordinates must be finite numbers from 0 to 1."
        ) from exc


def describe_scene(record, roi, min_overlap=0.15, persistence=3, previous_streak=0):
    """Return evidence + rule decisions, without mutating the detector record.

    Geometry uses processed-image xyxy pixels. Edge-only contact has zero area.
    R3 measures uninterrupted *presence*, never object identity or parking.
    Empty/invalid evidence resets the streak and produces an explicit refusal.
    """
    if not 0 <= min_overlap <= 1 or persistence < 1 or previous_streak < 0:
        raise ValueError("Invalid overlap, persistence or previous streak")
    rules = [
        {"id": "R1", "name": "Presence in ROI", "fired": False,
         "text_template": "N motorcycle detection(s) meet the ROI criterion. The area may be occupied.",
         "trigger": f"At least one motorcycle box has positive ROI overlap >= {min_overlap:g}.",
         "non_trigger": "No qualifying box, or spatial evidence is unavailable."},
        {"id": "R2", "name": "Detections below ROI criterion", "fired": False,
         "text_template": "Motorcycles are outside or below the overlap criterion; road clearance is unverified.",
         "trigger": "Motorcycles were detected, but none meets R1.",
         "non_trigger": "R1 fires, or no valid motorcycle detection is available."},
        {"id": "R3", "name": "Persistent detected presence", "fired": False,
         "text_template": "Presence detected for K consecutive frames; this does not prove stationary obstruction.",
         "trigger": f"R1 fires in at least {persistence} consecutive processed frames.",
         "non_trigger": "Streak is shorter, interrupted, or evidence is insufficient."},
    ]
    result = {"state": "INSUFFICIENT_INFORMATION", "rules": rules,
              "presence_streak": 0, "detections": [], "counts": {},
              "in_roi_count": 0, "limitation": LIMITATION}

    def refuse(reason):
        result["description"] = [f"Insufficient information. {reason}", LIMITATION]
        result["refusal_reason"] = reason
        return result

    try:
        shape = record.get("processed_shape_hw")
        if not shape or len(shape) != 2:
            return refuse("Processed-image size metadata is missing.")
        h, w = map(int, shape)
        polygon = scale_roi(validate_roi(roi, w, h), w, h)
        if record.get("bbox_coordinate_space") != "processed image pixels; xyxy":
            return refuse("Bounding-box coordinate space is missing or unsupported.")
        if record.get("evidence_valid", True) is not True:
            return refuse(record.get("quality_note", "Visible evidence was marked unusable."))
        detections = record.get("detections")
        if not detections:
            return refuse("No retained motorcycle detections. This does not establish an empty road.")
        kept = []
        for index, item in enumerate(detections):
            if item.get("class") != "motorcycle":
                continue
            box = list(map(float, item["bbox"]))
            score = float(item["confidence"])
            if len(box) != 4 or not all(math.isfinite(v) for v in box + [score]):
                return refuse("A detection has invalid coordinates or confidence.")
            x1, y1, x2, y2 = box
            if not (0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h and 0 <= score <= 1):
                return refuse("A detection lies outside its declared coordinate space.")
            overlap = polygon_box_overlap_ratio(polygon, box)
            kept.append({**item, "id": item.get("id", f"d{index}"),
                         "overlap_ratio": overlap,
                         "in_roi": overlap > 0 and overlap >= min_overlap})
    except (TypeError, ValueError, KeyError, OverflowError):
        return refuse("ROI or detection metadata cannot support a spatial judgment.")
    if not kept:
        return refuse("No supported motorcycle detections are available.")
    inside = [d for d in kept if d["in_roi"]]
    streak = previous_streak + 1 if inside else 0
    rules[0]["fired"] = bool(inside)
    rules[1]["fired"] = not inside
    rules[2]["fired"] = streak >= persistence
    for rule in rules:
        rule["evidence_ids"] = [d["id"] for d in (inside if rule["id"] != "R2" else kept)]
    messages = []
    if inside:
        messages.append(
            f"[R1] {len(inside)} motorcycle detection(s) meet the ROI overlap criterion. "
            "The selected road area may be occupied by this vehicle category."
        )
        if rules[2]["fired"]:
            messages.append(
                f"[R3] Motorcycle presence has been detected in the ROI for {streak} "
                "consecutive processed frames. This is not proof of stationary obstruction."
            )
        state = "PERSISTENT_PRESENCE" if rules[2]["fired"] else "IN_ZONE"
    else:
        messages.append(
            f"[R2] {len(kept)} motorcycle detection(s) are outside the ROI or below its "
            "overlap threshold. The ROI presence rule did not fire; road clearance is unverified."
        )
        state = "NO_ROI_TRIGGER"
    for rule in rules:
        rule["expected_text"] = next((m for m in messages if m.startswith(f'[{rule["id"]}]')), "")
    result.update(state=state, detections=kept,
                  counts=dict(Counter(d["class"] for d in kept)), in_roi_count=len(inside),
                  presence_streak=streak, description=messages + [LIMITATION])
    return result


def format_description(result, include_limitation=True):
    messages = result["description"]
    if not include_limitation:
        messages = [message for message in messages if message != result.get("limitation")]
    return f'**{result["state"].replace("_", " ")}**\n\n' + "\n\n".join(messages)
