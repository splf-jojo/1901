import test from "node:test";
import assert from "node:assert/strict";
import { ParkingMonitor } from "../web/parking.mjs";

const inside = () => 0.15;
const outside = () => 0.149;
const scooter = [0.2, 0.2, 0.4, 0.4];
const shifted = (box, dx) => [box[0] + dx, box[1], box[2] + dx, box[3]];

test("stationary overlap triggers after five evidenced seconds and once per episode", () => {
  const monitor = new ParkingMonitor();
  const start = monitor.update([scooter], 0, inside);
  assert.deepEqual(start.tracks.map(({state, seconds}) => [state, seconds]), [["pending", 0]]);
  const id = start.tracks[0].id;
  for (let time = 1; time < 5; time++) {
    const wobble = shifted(scooter, time % 2 ? 0.008 : -0.008);
    const result = monitor.update([wobble], time, inside);
    assert.deepEqual(result.tracks.map(({id, state, seconds}) => [id, state, seconds]), [[id, "pending", time]]);
    assert.deepEqual(result.events, []);
  }
  const alert = monitor.update([scooter], 5, inside);
  assert.deepEqual(alert.tracks, [{id, box: scooter, state: "alert", seconds: 5}]);
  assert.deepEqual(alert.events, [{id, box: scooter, seconds: 5, time: 5}]);
  const later = monitor.update([scooter], 6, inside);
  assert.equal(later.tracks[0].state, "alert");
  assert.deepEqual(later.events, []);
});

test("a slowly passing vehicle never accumulates a stationary dwell", () => {
  const monitor = new ParkingMonitor();
  const states = new Set();
  for (let frame = 0; frame <= 28; frame++) {
    const result = monitor.update([shifted(scooter, 0.017 * frame)], frame / 4, inside);
    assert.deepEqual(result.events, []);
    states.add(result.tracks[0].state);
  }
  assert.ok(states.has("moving"));
});

test("alternating movement resets the timer even when a scooter returns to its starting point", () => {
  const monitor = new ParkingMonitor({dwellSeconds: 2});
  const moved = shifted(scooter, 0.06);
  for (let time = 0; time <= 8; time += 0.5) {
    const box = Math.floor(time) % 2 ? moved : scooter;
    assert.deepEqual(monitor.update([box], time, inside).events, []);
  }
});

test("two visible scooters keep separate IDs when detection ordering changes", () => {
  const monitor = new ParkingMonitor({dwellSeconds: 2});
  const passing = shifted(scooter, 0.25);
  const start = monitor.update([scooter, passing], 0, inside);
  const [stationaryId, passingId] = start.tracks.map(track => track.id);
  assert.notEqual(stationaryId, passingId);
  monitor.update([passing, scooter], 0.5, inside);
  const swapped = monitor.update([shifted(passing, 0.08), scooter], 1, inside);
  assert.deepEqual(swapped.tracks.map(track => track.id), [passingId, stationaryId]);
  monitor.update([shifted(passing, 0.16), scooter], 1.5, inside);
  const result = monitor.update([shifted(passing, 0.24), scooter], 2, inside);
  assert.deepEqual(result.events.map(event => event.id), [stationaryId]);
});

test("a brief occlusion preserves the track but contributes no stationary time", () => {
  const monitor = new ParkingMonitor({dwellSeconds: 2});
  const id = monitor.update([scooter], 0, inside).tracks[0].id;
  monitor.update([scooter], 0.5, inside);
  assert.deepEqual(monitor.update([], 0.75, inside), {tracks: [], events: []});
  const reappeared = monitor.update([scooter], 1, inside);
  assert.deepEqual(reappeared.tracks, [{id, box: scooter, state: "pending", seconds: 0.5}]);
  assert.deepEqual(monitor.update([scooter], 2, inside).events, []);
  assert.deepEqual(monitor.update([scooter], 2.5, inside).events.map(event => event.id), [id]);
});

test("a long occlusion and a time jump both discard accumulated dwell", () => {
  const monitor = new ParkingMonitor({dwellSeconds: 2});
  const original = monitor.update([scooter], 0, inside).tracks[0];
  monitor.update([scooter], 1, inside);
  monitor.update([], 1.5, inside);
  const reappeared = monitor.update([scooter], 4, inside);
  assert.notEqual(reappeared.tracks[0].id, original.id);
  assert.equal(reappeared.tracks[0].seconds, 0);
  assert.deepEqual(reappeared.events, []);
  monitor.update([scooter], 5, inside);
  const jumped = monitor.update([scooter], 9, inside);
  assert.equal(jumped.tracks[0].seconds, 0);
  assert.deepEqual(jumped.events, []);
});

test("duplicate timestamps add no evidence and a backward timestamp starts a new dwell", () => {
  const monitor = new ParkingMonitor({dwellSeconds: 2});
  monitor.update([scooter], 3, inside);
  monitor.update([scooter], 4, inside);
  for (let count = 0; count < 6; count++) {
    const duplicate = monitor.update([scooter], 4, inside);
    assert.equal(duplicate.tracks[0].seconds, 1);
    assert.deepEqual(duplicate.events, []);
  }
  const seek = monitor.update([scooter], 1, inside);
  assert.equal(seek.tracks[0].seconds, 0);
  assert.deepEqual(monitor.update([scooter], 2, inside).events, []);
  assert.equal(monitor.update([scooter], 3, inside).events.length, 1);
  monitor.reset();
  assert.equal(monitor.update([scooter], 4, inside).tracks[0].seconds, 0);
});

test("leaving the zone ends the episode and permits another alert after returning", () => {
  const monitor = new ParkingMonitor({dwellSeconds: 1});
  monitor.update([scooter], 0, inside);
  monitor.update([scooter], 0.5, inside);
  const first = monitor.update([scooter], 1, inside).events[0];
  assert.ok(first);
  assert.deepEqual(monitor.update([scooter], 1.5, outside).tracks, [
    {id: first.id, box: scooter, state: "outside", seconds: 0},
  ]);
  assert.deepEqual(monitor.update([scooter], 2, inside).events, []);
  assert.deepEqual(monitor.update([scooter], 2.5, inside).events, []);
  assert.deepEqual(monitor.update([scooter], 3, inside).events.map(event => event.id), [first.id]);
});

test("bad boxes add no evidence and two samples do not trigger", () => {
  const monitor = new ParkingMonitor({dwellSeconds: 0.5});
  assert.deepEqual(monitor.update([
    [0.2, 0.2, NaN, 0.4], [0.4, 0.2, 0.2, 0.4],
  ], 0, inside), {tracks: [], events: []});
  monitor.update([scooter], 0.5, inside);
  assert.deepEqual(monitor.update([scooter], 1, inside).events, []);
  assert.deepEqual(monitor.update([scooter], 1.25, inside).events[0], {
    id: 1, box: scooter, seconds: 0.75, time: 1.25,
  });
});

test("roundoff in the polygon overlap does not discard a completely covered box", () => {
  const monitor = new ParkingMonitor();
  const covered = monitor.update([scooter], 0, () => 1.0000000000000004);
  assert.equal(covered.tracks[0].state, "pending");
  const invalid = monitor.update([scooter], 1, () => 1.1);
  assert.equal(invalid.tracks[0].state, "outside");
});
