import { readFileSync } from "node:fs";
import { ParkingMonitor } from "../web/parking.mjs";
import { regionOverlap } from "../web/region.mjs";

const round = (value, places) => Number(value.toFixed(places));

function percentile(sorted, fraction) {
  if (!sorted.length) return null;
  const index = (sorted.length - 1) * fraction;
  const lower = Math.floor(index);
  return round(sorted[lower] + (sorted[Math.ceil(index)] - sorted[lower]) * (index - lower), 2);
}

function score({ id, name, file, roi, dwell, frames, expected = {}, notes, media_sha256 }) {
  const monitor = new ParkingMonitor({ dwellSeconds: dwell });
  const overlaps = box => regionOverlap(roi, box);
  const qualityCounts = new Map();
  const latencies = [];
  const events = [];
  let candidateFrames = 0;
  let candidateInRegionFrames = 0;
  let firstCandidateInRegionSeconds = null;
  let maxDwell = 0;

  for (const frame of frames) {
    const { time, boxes, scores, quality, latency_ms } = frame;
    qualityCounts.set(quality, (qualityCounts.get(quality) ?? 0) + 1);
    if (quality !== "usable") {
      monitor.reset();
      continue;
    }
    latencies.push(latency_ms);
    if (boxes.length) candidateFrames++;
    const observations = monitor.update(boxes, time, overlaps);
    if (observations.tracks.some(track => track.state !== "outside")) {
      candidateInRegionFrames++;
      firstCandidateInRegionSeconds ??= round(time, 3);
    }
    for (const track of observations.tracks) maxDwell = Math.max(maxDwell, track.seconds);
    for (const event of observations.events) {
      events.push({
        track_id: event.id,
        source_time_seconds: round(event.time, 3),
        dwell_seconds: round(event.seconds, 3),
        confidence: scores?.[boxes.indexOf(event.box)] ?? null,
        bbox_xyxy_normalized: event.box.map(value => round(value, 6)),
      });
    }
  }

  const checks = {};
  if (Number.isInteger(expected.parking_events)) checks.parking_events = events.length === expected.parking_events;
  if (typeof expected.quality === "string") checks.quality = qualityCounts.get(expected.quality) === frames.length;
  const comparisons = Object.values(checks);
  latencies.sort((a, b) => a - b);
  return {
    id, name, file, media_sha256, notes,
    roi,
    dwell_threshold_seconds: dwell,
    sampled_frames: frames.length,
    usable_frames: latencies.length,
    abstained_frames: frames.length - latencies.length,
    quality_counts: Object.fromEntries(qualityCounts),
    candidate_frames: candidateFrames,
    candidate_in_roi_frames: candidateInRegionFrames,
    first_candidate_in_roi_seconds: firstCandidateInRegionSeconds,
    max_stationary_dwell_seconds: round(maxDwell, 3),
    parking_event_count: events.length,
    first_event: events[0] ?? null,
    events,
    usable_backend_latency_ms: { p50: percentile(latencies, 0.5), p95: percentile(latencies, 0.95) },
    expected,
    expectation_checks: checks,
    expectations_met: comparisons.length ? comparisons.every(Boolean) : null,
  };
}

const { cases } = JSON.parse(readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(cases.map(score)));
