const MIN_ZONE_OVERLAP = 0.15;
const MIN_EVIDENCE_FRAMES = 3;
const MAX_SAMPLE_GAP = 1.25;
const MAX_OCCLUSION_GAP = 0.75;
const MAX_STATIONARY_DRIFT = 0.22;
const MAX_STATIONARY_SIZE_CHANGE = 1.35;
const FLOAT_TOLERANCE = 1e-9;

function validBox(box) {
  if (!Array.isArray(box) || box.length !== 4 || !box.every(Number.isFinite)) return false;
  const [x1, y1, x2, y2] = box;
  return x1 >= 0 && y1 >= 0 && x2 <= 1 && y2 <= 1 && x2 > x1 && y2 > y1;
}

function footprint([x1, y1, x2, y2]) {
  return { x: (x1 + x2) / 2, y: (y1 + y2) / 2, width: x2 - x1, height: y2 - y1 };
}

function centerDistance(a, b) {
  const dx = (a.x - b.x) / Math.min(a.width, b.width);
  const dy = (a.y - b.y) / Math.min(a.height, b.height);
  return Math.hypot(dx, dy);
}

function sizeChange(a, b) {
  return Math.max(a.width / b.width, b.width / a.width, a.height / b.height, b.height / a.height);
}

function intersectionOverUnion(a, b) {
  const intersection = Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0]))
    * Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
  return intersection / ((a[2] - a[0]) * (a[3] - a[1])
    + (b[2] - b[0]) * (b[3] - b[1]) - intersection);
}

function stationary(a, b) {
  return centerDistance(a, b) <= MAX_STATIONARY_DRIFT
    && sizeChange(a, b) <= MAX_STATIONARY_SIZE_CHANGE;
}

function matchTracks(tracks, detections, time, previousTime) {
  const candidates = [];
  for (const track of tracks) {
    const gap = track.lastTime === previousTime ? MAX_SAMPLE_GAP : MAX_OCCLUSION_GAP;
    if (time - track.lastTime > gap) continue;
    for (const detection of detections) {
      if (sizeChange(track.footprint, detection.footprint) > 2.5) continue;
      const iou = intersectionOverUnion(track.box, detection.box);
      const distance = centerDistance(track.footprint, detection.footprint);
      if (iou >= 0.2 || distance <= 0.6) {
        candidates.push({ track, detection, score: iou + 0.2 / (1 + distance) });
      }
    }
  }

  // Assign the strongest matches first so each detection and previous track is used once.
  candidates.sort((a, b) => b.score - a.score);
  const matches = new Map();
  const matchedTracks = new Set();
  for (const { track, detection } of candidates) {
    if (matchedTracks.has(track) || matches.has(detection)) continue;
    matchedTracks.add(track);
    matches.set(detection, track);
  }
  return matches;
}

function identifyState(track, detection, inside, time, previousTime, dwellSeconds) {
  if (!inside) {
    track.anchor = null;
    track.seconds = 0;
    track.frames = 0;
    track.alerted = false;
    return "outside";
  }

  // The fixed anchor catches slow cumulative movement across individually small steps.
  const moved = track.anchor && (!stationary(track.anchor, detection.footprint)
    || !stationary(track.footprint, detection.footprint));
  if (!track.anchor || moved) {
    track.anchor = detection.footprint;
    track.seconds = 0;
    track.frames = 1;
    track.alerted = false;
    return moved ? "moving" : "pending";
  }

  // Keep a briefly hidden track's identity, but exclude that interval from dwell.
  if (track.lastTime === previousTime) track.seconds += time - track.lastTime;
  track.frames += 1;
  return track.seconds + FLOAT_TOLERANCE >= dwellSeconds && track.frames >= MIN_EVIDENCE_FRAMES
    ? "alert" : "pending";
}

export class ParkingMonitor {
  #dwellSeconds;
  #tracks = [];
  #visibleTracks = [];
  #lastTime = null;
  #nextId = 1;

  constructor({ dwellSeconds = 5 } = {}) {
    if (!Number.isFinite(dwellSeconds) || dwellSeconds <= 0) {
      throw new RangeError("dwellSeconds must be a positive number");
    }
    this.#dwellSeconds = dwellSeconds;
  }

  reset() {
    this.#tracks = [];
    this.#visibleTracks = [];
    this.#lastTime = null;
  }

  // Time is the decoded frame's timestamp in seconds. Coordinates are normalized xyxy.
  // Supply confidence-filtered boxes for one class. Reset the tracker when the class changes.
  update(boxes, time, overlaps) {
    if (!Number.isFinite(time) || time < 0 || !Array.isArray(boxes) || typeof overlaps !== "function") {
      this.reset();
      return { tracks: [], events: [] };
    }
    if (time === this.#lastTime) return { tracks: this.#visibleTracks, events: [] };
    if (this.#lastTime !== null && (time < this.#lastTime || time - this.#lastTime > MAX_SAMPLE_GAP)) {
      this.reset();
    }

    const detections = boxes.filter(validBox).map(box => ({ box, footprint: footprint(box) }));
    const matches = matchTracks(this.#tracks, detections, time, this.#lastTime);
    const nextTracks = [];
    const events = [];
    const visibleTracks = detections.map(detection => {
      const track = matches.get(detection) ?? { id: this.#nextId++ };
      const overlap = overlaps(detection.box);
      const inside = Number.isFinite(overlap) && overlap + FLOAT_TOLERANCE >= MIN_ZONE_OVERLAP
        && overlap <= 1 + FLOAT_TOLERANCE;
      const state = identifyState(track, detection, inside, time, this.#lastTime, this.#dwellSeconds);
      track.box = detection.box;
      track.footprint = detection.footprint;
      track.lastTime = time;
      nextTracks.push(track);
      const { id, box, seconds } = track;
      if (state === "alert" && !track.alerted) {
        track.alerted = true;
        events.push({ id, box, seconds, time });
      }
      return { id, box, state, seconds };
    });

    for (const track of this.#tracks) {
      if (track.lastTime !== time && time - track.lastTime <= MAX_OCCLUSION_GAP) nextTracks.push(track);
    }
    this.#tracks = nextTracks;
    this.#visibleTracks = visibleTracks;
    this.#lastTime = time;
    return { tracks: visibleTracks, events };
  }
}
