// Replays tracker sequences through the browser tracker for tests/test_tracker.py.
// stdin: {"cases": [{"dwell": 5, "zone": [[x, y], ...], "steps": [{"time": 0, "boxes": [...]}]}],
//         "overlaps": [{"zone": [...], "box": [...]}]}
import { readFileSync } from "node:fs";
import { ParkingMonitor } from "../web/parking.mjs";
import { regionOverlap } from "../web/region.mjs";

const { cases = [], overlaps = [] } = JSON.parse(readFileSync(0, "utf8"));
const replays = cases.map(({ dwell, zone, steps }) => {
  const monitor = new ParkingMonitor({ dwellSeconds: dwell });
  return steps.map(({ time, boxes, reset }) => {
    if (reset) monitor.reset();
    return monitor.update(boxes, time, box => regionOverlap(zone, box));
  });
});
const areas = overlaps.map(({ zone, box }) => regionOverlap(zone, box));
process.stdout.write(JSON.stringify({ replays, areas }));
