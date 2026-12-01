import { api, clockTime, connectLive, element, percent, showPending } from "./live.mjs";
import { containRect, drawTracks, drawZone, prepareCanvas } from "./draw.mjs";
import { icon, showSystem, withIcon } from "./icons.mjs";

const OBJECT_NAMES = { motorcycle: "motorcycle", bicycle: "bicycle", car: "car", person: "person" };
const grid = document.querySelector("#grid");
const layoutRoot = document.querySelector("#wall-layout");
const summary = document.querySelector("#summary");
const empty = document.querySelector("#wall-empty");
const sort = document.querySelector("#sort");
const system = document.querySelector("#system");
const connection = document.querySelector("#connection");
const railList = document.querySelector("#rail-list");
const railEmpty = document.querySelector("#rail-empty");
const soundButton = document.querySelector("#sound");
const notifyButton = document.querySelector("#notify");
const railToggle = document.querySelector("#rail-toggle");
const focusLayer = document.querySelector("#focus");
const focusCanvas = document.querySelector("#focus-canvas");

const cameras = new Map();
let order = [];
let device = "";
let load = 0;
let counts = { totals: { pending: 0 }, cameras: {} };
let latest = [];
let seenEvents = null;
let focusId = null;
let audio = null;
let soundOn = localStorage.getItem("wall.sound") === "on";
let notifyOn = localStorage.getItem("wall.notify") === "on" && window.Notification?.permission === "granted";
let columns = localStorage.getItem("wall.columns") ?? "auto";
sort.value = localStorage.getItem("wall.sort") ?? "attention";

const RANK = { alert: 0, review: 1, offline: 2, warn: 3, pending: 4, live: 5, disabled: 6 };

// ---------------------------------------------------------------- state → presentation

function pendingFor(id) {
  return counts.cameras?.[id]?.pending ?? 0;
}

function describe(status) {
  const tracks = status.tracks ?? [];
  const pending = pendingFor(status.id);
  if (status.feed === "disabled") return { tone: "disabled", label: "Off", message: ["Camera turned off", "Turn it on in Cameras"] };
  // While a failed stream is retried, keep its last error on screen rather than "Buffering".
  if (status.network?.state === "buffering" && status.feed !== "live" && !(status.feed === "reconnecting" && status.error)) {
    return status.network.error
      ? { tone: "offline", label: "Waiting", message: ["Waiting for the stream", status.network.error + " · retrying", status.source_label] }
      : { tone: "warn", label: "Buffering", message: ["Buffering…", "Downloading the first seconds of video"] };
  }
  if (status.feed === "connecting") return { tone: "offline", label: "Connecting", message: ["Connecting…", status.source_label] };
  if (status.feed === "reconnecting") {
    return { tone: "offline", label: "Offline", message: ["No picture", (status.error || "Retrying") + " · retrying", status.source_label] };
  }
  if (status.feed === "no-signal") return { tone: "offline", label: "No signal", message: ["The feed stopped sending pictures", "Waiting for it to resume"] };
  if (status.quality === "low-light") return { tone: "warn", label: "Low visibility", message: ["Too dark to judge", "Timing paused until the picture is brighter"] };
  if (!status.zone_set) return { tone: "warn", label: "No zone", message: ["No zone drawn", "Detections show, but nothing is timed"] };
  if (tracks.some(track => track.state === "alert")) return { tone: "alert", label: "Review needed" };
  if (pending) return { tone: "review", label: "Live" };
  if (tracks.some(track => track.state === "pending" && track.seconds >= 0.5)) return { tone: "pending", label: "Timing" };
  return { tone: "live", label: "Live" };
}

function chipTone(tone) {
  return tone === "review" ? "live" : tone === "disabled" ? "offline" : tone;
}

// ---------------------------------------------------------------- tiles

function createTile(id) {
  const tile = element("button", "tile");
  tile.type = "button";
  const canvas = element("canvas", "tile-canvas");
  const top = element("div", "tile-top");
  const index = element("span", "tile-index");
  const name = element("span", "tile-name");
  const status = element("span", "chip");
  top.append(index, name, status);
  const flags = element("div", "tile-flags");
  const bottom = element("div", "tile-bottom");
  const message = element("div", "tile-message");
  tile.append(canvas, top, flags, bottom, message);
  tile.addEventListener("click", () => openFocus(id));
  return { tile, canvas, index, name, status, flags, bottom, message };
}

function updateTile(camera) {
  const { status, view } = camera;
  const look = describe(status);
  view.tile.dataset.tone = look.tone;
  view.tile.setAttribute("aria-label", `${status.name}: ${look.label}`);
  view.name.textContent = status.name;
  view.status.textContent = look.label;
  view.status.dataset.tone = chipTone(look.tone);

  const flags = [];
  if (status.test_source) flags.push(["Test clip", "test", "Looped test footage, not a live camera"]);
  if (status.unchanged_feed && status.feed === "live") {
    flags.push(["Picture unchanged", "warn", "The picture has not changed for a few seconds. Check that the camera is live and not frozen."]);
  }
  if (status.network?.unstable) {
    const { retries_1m: retries, skipped_1m: skipped } = status.network;
    flags.push(["Connection unstable", "warn", `In the last minute: ${retries} download${retries === 1 ? "" : "s"} retried, ${skipped} chunk${skipped === 1 ? "" : "s"} skipped. Playback continues from the buffer.`]);
  }
  if (status.slow_sampling) flags.push(["Slow sampling", "warn", `Sampled every ${status.sample_gap} s. Timing may reset; reduce cameras or sample rate.`]);
  view.flags.replaceChildren(...flags.map(([text, tone, title]) => {
    const chip = element("span", "chip", text);
    chip.dataset.tone = tone;
    chip.title = title;
    return chip;
  }));

  const bottom = [];
  const timing = (status.tracks ?? []).filter(track =>
    track.state === "alert" || (track.state === "pending" && track.seconds >= 0.5));
  if (timing.length && look.tone !== "warn") {
    const longest = timing.reduce((a, b) => (b.seconds > a.seconds ? b : a));
    const timer = element("span", "tile-timer",
      longest.state === "alert" ? `Stopped ${longest.seconds.toFixed(1)} s` : `Timing ${longest.seconds.toFixed(1)} / ${status.dwell} s`);
    timer.dataset.state = longest.state;
    bottom.push(timer);
  }
  const pending = pendingFor(status.id);
  if (look.tone === "warn" && camera.bitmap && look.message) bottom.push(element("span", "tile-note", look.message[1]));
  if (pending) bottom.push(element("span", "tile-reviews", `${pending} to review`));
  view.bottom.replaceChildren(...bottom);

  const showMessage = look.message && (look.tone === "offline" || look.tone === "disabled" || !camera.bitmap);
  view.message.replaceChildren(...(showMessage ? look.message.filter(Boolean).map((line, index) =>
    element(index === 0 ? "strong" : "span", "", line)) : []));
  camera.look = look;
  paint(camera);
}

function paint(camera) {
  if (camera.painting) return;
  camera.painting = true;
  requestAnimationFrame(() => {
    camera.painting = false;
    const { pen, width, height } = prepareCanvas(camera.view.canvas);
    draw(pen, width, height, camera, camera.bitmap, width > 300);
    if (camera.status.id === focusId) paintFocus();
  });
}

function draw(pen, width, height, camera, bitmap, labels) {
  if (!bitmap || !bitmap.width) return;  // a closed bitmap has width 0
  const rect = containRect(bitmap.width, bitmap.height, width, height);
  try {
    pen.drawImage(bitmap, rect.x, rect.y, rect.width, rect.height);
  } catch {
    // Chrome can discard decoded pictures (frozen tab, GPU restart); wait for the next frame.
    for (const key of ["bitmap", "focusBitmap"]) if (camera[key] === bitmap) camera[key] = null;
    return;
  }
  const live = camera.status.feed === "live";
  drawZone(pen, camera.status.zone, rect);
  if (live) drawTracks(pen, camera.status.tracks, rect, { labels });
}

function attention(camera) {
  return RANK[camera.look?.tone ?? "live"] ?? 9;
}

function arrange() {
  const list = order.map(id => cameras.get(id)).filter(Boolean);
  if (sort.value === "name") list.sort((a, b) => a.status.name.localeCompare(b.status.name));
  if (sort.value === "attention") list.sort((a, b) => attention(a) - attention(b));
  const current = [...grid.children];
  const wanted = list.map(camera => camera.view.tile);
  if (current.length !== wanted.length || current.some((tile, index) => tile !== wanted[index])) {
    grid.replaceChildren(...wanted);
  }
  list.forEach((camera, index) => {
    camera.view.index.textContent = index < 9 ? String(index + 1) : "";
  });
  empty.hidden = list.length > 0;
  layout();
}

function layout() {
  const count = grid.children.length;
  if (!count) return;
  const cols = columns === "auto" ? (count <= 1 ? 1 : count <= 4 ? 2 : count <= 9 ? 3 : 4) : Number(columns);
  const rows = Math.ceil(count / cols);
  const gap = 8;
  const box = grid.getBoundingClientRect();
  let width = (box.width - gap * (cols - 1)) / cols;
  const heightLimited = box.height > 120 && (columns === "auto" || rows <= cols);
  if (heightLimited) width = Math.min(width, ((box.height - gap * (rows - 1)) / rows) * 16 / 9);
  grid.style.gridTemplateColumns = `repeat(${cols}, ${Math.max(120, Math.floor(width))}px)`;
  grid.style.overflowY = heightLimited ? "hidden" : "auto";
  for (const camera of cameras.values()) paint(camera);
}

// ---------------------------------------------------------------- summary, rail, alerts

function renderSummary() {
  const list = [...cameras.values()];
  const live = list.filter(c => c.status.feed === "live").length;
  const offline = list.filter(c => c.look?.tone === "offline").length;
  const warn = list.filter(c => c.look?.tone === "warn").length;
  const timing = list.filter(c => c.look?.tone === "pending").length;
  const pending = counts.totals?.pending ?? 0;
  const chips = [[`${list.length} cameras`, ""], [`${live} live`, "live"]];
  if (timing) chips.push([`${timing} timing`, "pending"]);
  if (offline) chips.push([`${offline} offline`, "offline"]);
  if (warn) chips.push([`${warn} need attention`, "warn"]);
  const nodes = chips.map(([text, tone]) => {
    const chip = element("span", "chip", text);
    if (tone) chip.dataset.tone = tone;
    return chip;
  });
  const review = element("a", "chip", pending ? `${pending} to review` : "Nothing to review");
  review.href = "/review?state=pending";
  review.dataset.tone = pending ? "alert" : "live";
  nodes.push(review);
  summary.replaceChildren(...nodes);
  showPending(pending);
}

function eventRow(event, fresh = false) {
  const row = element("a", "event-row" + (fresh ? " fresh" : ""));
  row.href = "/review?event=" + event.id;
  const image = element("img");
  image.alt = "";
  image.loading = "lazy";
  if (event.has_snapshot) image.src = `/api/events/${event.id}/thumb.jpg`;
  const copy = element("span", "event-copy");
  copy.append(element("strong", "", event.camera_name),
    element("small", "", `${clockTime(event.created_at)} · ${event.dwell_s.toFixed(1)} s · ${percent(event.score)}`));
  const state = element("span", "chip", { pending: "To review", confirmed: "Confirmed", dismissed: "Dismissed" }[event.state]);
  state.dataset.tone = { pending: "alert", confirmed: "live", dismissed: "offline" }[event.state];
  row.append(image, copy, state);
  return row;
}

function renderRail(freshIds) {
  railList.replaceChildren(...latest.map(event => eventRow(event, freshIds.has(event.id))));
  railEmpty.hidden = latest.length > 0;
}

function announce(event) {
  if (soundOn && audio) {
    const now = audio.currentTime;
    for (const [offset, pitch] of [[0, 880], [0.16, 660]]) {
      const tone = audio.createOscillator();
      const gain = audio.createGain();
      tone.frequency.value = pitch;
      gain.gain.setValueAtTime(0.0001, now + offset);
      gain.gain.exponentialRampToValueAtTime(0.18, now + offset + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + offset + 0.14);
      tone.connect(gain).connect(audio.destination);
      tone.start(now + offset);
      tone.stop(now + offset + 0.15);
    }
  }
  if (notifyOn && Notification.permission === "granted") {
    const note = new Notification(`${event.camera_name}: review needed`, {
      body: `Stationary ${event.dwell_s.toFixed(1)} s in the zone · score ${percent(event.score)}`,
      tag: event.id,
    });
    note.addEventListener("click", () => {
      window.focus();
      location.href = "/review?event=" + event.id;
    });
  }
}

const TOGGLE_HELP = {
  sound: ["bell", "Play a tone when a new event needs review"],
  notify: ["desktop", "Show a desktop notification when a new event needs review"],
};

function setToggle(button, on, label) {
  const [name, help] = TOGGLE_HELP[button.id];
  button.setAttribute("aria-pressed", String(on));
  button.replaceChildren(icon(name), document.createTextNode(label));
  button.title = `${help}. Currently ${on ? "on" : "off"}.`;
}

// ---------------------------------------------------------------- focus view

async function loadFocusEvents() {
  if (!focusId) return;
  const id = focusId;
  try {
    const data = await (await api(`/api/events?camera=${encodeURIComponent(id)}&limit=6`)).json();
    if (focusId !== id) return;
    const list = document.querySelector("#focus-events");
    list.replaceChildren(...(data.events.length ? data.events.map(event => eventRow(event))
      : [element("p", "muted", "No events from this camera")]));
  } catch { /* keep the previous list */ }
}

function openFocus(id) {
  const camera = cameras.get(id);
  if (!camera) return;
  focusId = id;
  live.setFocus(id);
  focusLayer.hidden = false;
  document.querySelector("#focus-close").focus();
  document.querySelector("#focus-edit").href = "/cameras#" + encodeURIComponent(id);
  document.querySelector("#focus-review").href = "/review?camera=" + encodeURIComponent(id);
  renderFocusDetails();
  loadFocusEvents();
}

function closeFocus() {
  if (!focusId) return;
  const camera = cameras.get(focusId);
  if (camera?.focusBitmap) {
    camera.focusBitmap.close();
    camera.focusBitmap = null;
  }
  const previous = camera?.view.tile;
  focusId = null;
  live.setFocus(null);
  focusLayer.hidden = true;
  previous?.focus();
}

function renderFocusDetails() {
  const camera = cameras.get(focusId);
  if (!camera) return closeFocus();
  const { status, look } = camera;
  document.querySelector("#focus-title").textContent = status.name;
  const chip = element("span", "chip", look?.label ?? "");
  chip.dataset.tone = chipTone(look?.tone ?? "live");
  document.querySelector("#focus-status").replaceChildren(chip);

  const tracks = (status.tracks ?? []).filter(track => track.state !== "outside");
  const outside = (status.tracks ?? []).length - tracks.length;
  const items = tracks.map(track => {
    const item = element("li");
    const label = { pending: "Stationary in zone", alert: "Stopped: event raised", moving: "Moving in zone" }[track.state] ?? track.state;
    item.append(element("span", "", label), element("span", "muted", track.seconds ? track.seconds.toFixed(1) + " s" : ""));
    return item;
  });
  if (outside) items.push(element("li", "muted", `${outside} detection${outside === 1 ? "" : "s"} outside the zone`));
  if (!items.length) items.push(element("li", "muted", status.feed === "live" ? `No ${OBJECT_NAMES[status.object] ?? "object"} detected` : look?.message?.[0] ?? ""));
  document.querySelector("#focus-tracks").replaceChildren(...items);

  const facts = [
    ["Source", status.test_source ? "Test clip: " + status.source_label : status.source_label],
    ["Zone", status.zone_set ? `${status.zone.length} points` : "Not set"],
    ["Detects", OBJECT_NAMES[status.object] ?? "motorcycle"],
    ["Dwell", `${status.dwell} s`],
    ["Confidence", percent(status.confidence)],
    ["Sampling", status.sample_gap ? `every ${status.sample_gap.toFixed(2)} s (target ${(1 / status.sample_hz).toFixed(2)} s)` : `${status.sample_hz} per second`],
    ["Picture", status.frame_size ? status.frame_size.join(" × ") : "—"],
    ...(status.network ? [["Connection", `${status.network.buffer_s} s buffered · ${status.network.retries_1m} retries, ${status.network.skipped_1m} skipped in the last minute`]] : []),
  ];
  document.querySelector("#focus-facts").replaceChildren(...facts.flatMap(([term, value]) =>
    [element("dt", "", term), element("dd", "", value)]));
}

function paintFocus() {
  const camera = cameras.get(focusId);
  if (!camera) return;
  const { pen, width, height } = prepareCanvas(focusCanvas);
  draw(pen, width, height, camera, camera.focusBitmap ?? camera.bitmap, true);
}

// ---------------------------------------------------------------- live connection

function onState(message) {
  load = message.load;
  const ids = message.cameras.map(status => status.id);
  for (const id of [...cameras.keys()]) {
    if (!ids.includes(id)) {
      cameras.get(id).bitmap?.close();
      cameras.delete(id);
    }
  }
  for (const status of message.cameras) {
    let camera = cameras.get(status.id);
    if (!camera) {
      camera = { status, view: createTile(status.id), bitmap: null };
      cameras.set(status.id, camera);
    }
    camera.status = status;
    updateTile(camera);
  }
  order = ids;
  arrange();
  renderSummary();
  renderSystem(true);
  if (focusId) renderFocusDetails();
}

function onEvents(message) {
  counts = message.counts;
  const fresh = new Set();
  if (seenEvents) {
    for (const event of message.latest) {
      if (!seenEvents.has(event.id)) {
        fresh.add(event.id);
        if (event.state === "pending") announce(event);
      }
    }
  }
  seenEvents = new Set([...(seenEvents ?? []), ...message.latest.map(event => event.id)]);
  latest = message.latest;
  renderRail(fresh);
  renderSummary();
  for (const camera of cameras.values()) updateTile(camera);
  arrange();
  loadFocusEvents();
}

function onFrame(id, blob, hi) {
  const camera = cameras.get(id);
  if (!camera) return;
  if (!blob) {
    camera.bitmap?.close();
    camera.bitmap = null;
    updateTile(camera);
    return;
  }
  const key = hi ? "focusBitmap" : "bitmap";
  const sequence = (camera[key + "Requested"] ?? 0) + 1;
  camera[key + "Requested"] = sequence;
  createImageBitmap(blob).then(bitmap => {
    // Decoding can finish out of order; never replace a newer frame with an older one.
    if ((hi && focusId !== id) || sequence < (camera[key + "Shown"] ?? 0)) return bitmap.close();
    camera[key + "Shown"] = sequence;
    const first = !camera.bitmap;
    camera[key]?.close();
    camera[key] = bitmap;
    if (first && !hi) updateTile(camera);
    else paint(camera);
  }).catch(() => {});
}

function renderSystem(connected) {
  connection.hidden = connected;
  if (!connected) {
    system.textContent = "Monitor offline";
    system.dataset.state = "down";
    return;
  }
  showSystem(system, device, load);
}

const live = connectLive({ frames: true, onState, onEvents, onFrame, onConnection: renderSystem });

// ---------------------------------------------------------------- controls

function setColumns(value) {
  columns = value;
  localStorage.setItem("wall.columns", value);
  for (const button of document.querySelectorAll("[data-columns]")) {
    button.setAttribute("aria-pressed", String(button.dataset.columns === value));
  }
  layout();
}

for (const button of document.querySelectorAll("[data-columns]")) {
  button.addEventListener("click", () => setColumns(button.dataset.columns));
}
setColumns(columns);
sort.addEventListener("change", () => {
  localStorage.setItem("wall.sort", sort.value);
  arrange();
});

setToggle(soundButton, soundOn, "Sound");
soundButton.addEventListener("click", () => {
  soundOn = !soundOn;
  audio ??= new AudioContext();
  audio.resume();
  localStorage.setItem("wall.sound", soundOn ? "on" : "off");
  setToggle(soundButton, soundOn, "Sound");
});
// Browsers start audio only after a click, so a saved "on" waits for the first one.
document.addEventListener("pointerdown", () => {
  if (soundOn && !audio) audio = new AudioContext();
}, { once: true });

if (!window.Notification) notifyButton.hidden = true;
setToggle(notifyButton, notifyOn, "Desktop alerts");
notifyButton.addEventListener("click", async () => {
  if (!notifyOn && Notification.permission !== "granted") {
    if (await Notification.requestPermission() !== "granted") return;
  }
  notifyOn = !notifyOn;
  localStorage.setItem("wall.notify", notifyOn ? "on" : "off");
  setToggle(notifyButton, notifyOn, "Desktop alerts");
});

function setRail(visible) {
  layoutRoot.classList.toggle("rail-hidden", !visible);
  railToggle.setAttribute("aria-pressed", String(visible));
  localStorage.setItem("wall.rail", visible ? "on" : "off");
  requestAnimationFrame(layout);
}
setRail(localStorage.getItem("wall.rail") !== "off");
withIcon(railToggle, "panel");
withIcon(document.querySelector("#fullscreen"), "expand");
for (const holder of document.querySelectorAll("[data-icon]")) holder.append(icon(holder.dataset.icon, 22));
railToggle.addEventListener("click", () => setRail(railToggle.getAttribute("aria-pressed") !== "true"));

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen().catch(() => {});
}
document.querySelector("#fullscreen").addEventListener("click", toggleFullscreen);
document.querySelector("#focus-close").addEventListener("click", closeFocus);
focusLayer.addEventListener("click", event => {
  if (event.target === focusLayer) closeFocus();
});

document.addEventListener("keydown", event => {
  if (event.target.closest("input, select, textarea") || event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key === "Escape") return closeFocus();
  if (event.key === "f" || event.key === "F") return toggleFullscreen();
  if (event.key === "e" || event.key === "E") return setRail(railToggle.getAttribute("aria-pressed") !== "true");
  if (/^[1-9]$/.test(event.key)) {
    const tile = grid.children[Number(event.key) - 1];
    const id = [...cameras.values()].find(camera => camera.view.tile === tile)?.status.id;
    if (id) openFocus(id);
  }
});

new ResizeObserver(layout).observe(grid);
new ResizeObserver(() => focusId && paintFocus()).observe(focusCanvas);

api("/api/cameras").then(response => response.json()).then(data => {
  device = data.device;
  renderSystem(true);
}).catch(() => {});
