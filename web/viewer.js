import { ParkingMonitor } from "./parking.mjs";
import { regionOverlap } from "./region.mjs";

const stage = document.querySelector(".stage");
const surface = document.querySelector("#surface");
const video = document.querySelector("#video");
const photo = document.querySelector("#photo");
const overlay = document.querySelector("#overlay");
const pen = overlay.getContext("2d");
const upload = document.querySelector("#upload");
const menu = document.querySelector("#sources");
const file = document.querySelector("#file");
const saved = document.querySelector("#saved-media");
const camera = document.querySelector("#camera");
const zone = document.querySelector("#zone");
const zoneLabel = document.querySelector("#zone-label");
const object = document.querySelector("#object");
const status = document.querySelector("#status");
const sourceName = document.querySelector("#source-name");
const feedState = document.querySelector("#feed-state");
const resultState = document.querySelector("#result-state");
const dwell = document.querySelector("#dwell");
const confidence = document.querySelector("#confidence");
const confidenceValue = document.querySelector("#confidence-value");
const clearZone = document.querySelector("#clear-zone");
const keepUploads = document.querySelector("#keep-uploads");
const keepEvidence = document.querySelector("#keep-evidence");
const eventList = document.querySelector("#events-list");
const eventCount = document.querySelector("#events-count");
const eventsEmpty = document.querySelector("#events-empty");
const exportEvents = document.querySelector("#export-events");
const reviewPanel = document.querySelector("#review-panel");
const reviewImage = document.querySelector("#review-image");
const reviewTitle = document.querySelector("#review-title");
const reviewMeta = document.querySelector("#review-meta");
const confirmEvent = document.querySelector("#mark-confirmed");
const dismissEvent = document.querySelector("#mark-dismissed");

const sample = document.createElement("canvas");
const sampler = sample.getContext("2d", { alpha: false });
const regions = new Map();
const localPhotos = [];
const mediaLibrary = new Map();
const history = [];
let monitor = new ParkingMonitor({ dwellSeconds: Number(dwell.value) });
let media = null;
let currentEntry = null;
let reviewed = null;
let replayEvidence = "unavailable";
let sourceId = null;
let stream = null;
let points = [];
let observations = [];
let quality = null;
let editing = false;
let resumeVideo = false;
let revision = 0;
let sourceRevision = 0;
let pending = false;
let lastTime = null;
let presentedTime = null;
let videoFrameCallback = null;
let nextRequest = 0;
let width = 0;
let height = 0;

function showStatus(message = "") {
  status.value = message;
  status.hidden = !message;
}

function setPill(element, label, state) {
  if (element.textContent !== label) element.textContent = label;
  element.dataset.state = state;
}

function setResult(label, state = "idle") {
  setPill(resultState, label, state);
}

function validZone() {
  if (points.length < 3 || crossesPath(points.at(-1), points[0], 1, points.length - 2)) return false;
  let area = 0;
  for (let index = 0; index < points.length; index++) {
    const [x, y] = points[index];
    const [nextX, nextY] = points[(index + 1) % points.length];
    area += x * nextY - y * nextX;
  }
  return Math.abs(area) > .0002;
}

function inRecordedReview() {
  return reviewed?.sourceId === sourceId && media === video && !stream;
}

function eventsEnabled(objectClass) {
  return objectClass === "motorcycle" || (objectClass === "person" && sourceId === "camera" && stream !== null);
}

function updateConfidenceLabel() {
  confidenceValue.value = Math.round(Number(confidence.value) * 100) + "%";
}

function updateResult() {
  if (!media || surface.hidden) return setResult("Waiting");
  if (editing) return setResult("Editing zone");
  if (quality === "low-light") return setResult("Low visibility", "uncertain");
  if (!validZone()) return setResult("Set zone");
  if (quality !== "usable") return setResult("Checking");
  if (media === photo) {
    return setResult(observations.some(item => item.state === "present") ? "In zone" : "No detection");
  }
  if (inRecordedReview()) return setResult("Event review", reviewed.state);
  if (!eventsEnabled(object.value)) return setResult("Preview only");
  if (observations.some(item => item.state === "alert")) return setResult("Review needed", "alert");
  if (observations.some(item => item.state === "pending")) return setResult("Timing", "pending");
  setResult(observations.length ? "No event" : "No detections");
}

function toggleMenu(open) {
  menu.hidden = !open;
  upload.setAttribute("aria-expanded", String(open));
}

function setEditing(enabled, resume = true) {
  if (editing === enabled) return;
  if (enabled) closeReview();
  editing = enabled;
  stage.classList.toggle("editing", enabled);
  zone.setAttribute("aria-pressed", String(enabled));
  zoneLabel.textContent = enabled ? "Done" : "Draw zone";
  if (media === video && !stream) {
    if (enabled) {
      resumeVideo = !video.paused;
      video.pause();
    }
    video.controls = !enabled;
    if (!enabled && resume && resumeVideo) video.play().catch(() => {});
  }
  invalidate();
}

function invalidate(reset = true) {
  revision++;
  if (reset) monitor.reset();
  observations = [];
  quality = null;
  lastTime = null;
  nextRequest = 0;
  draw();
}

function sourceChanged(id, element, entry = null) {
  setEditing(false, false);
  sourceRevision++;
  media = null;
  sourceId = id;
  currentEntry = entry;
  if (stream) {
    for (const track of stream.getTracks()) track.stop();
    stream = null;
  }
  video.pause();
  if (videoFrameCallback !== null) video.cancelVideoFrameCallback(videoFrameCallback);
  videoFrameCallback = null;
  presentedTime = null;
  video.srcObject = null;
  video.removeAttribute("src");
  video.load();
  photo.removeAttribute("src");
  video.hidden = true;
  photo.hidden = true;
  surface.hidden = true;
  zone.disabled = true;
  showStatus();
  sourceName.textContent = entry?.name ?? "Camera";
  setPill(feedState, id === "camera" ? "Live" : entry?.kind === "image" ? "Photo" : "Playback",
    id === "camera" ? "live" : entry?.kind === "image" ? "photo" : "playback");
  points = entry?.roi ? entry.roi.map(point => [...point]) : regions.get(id) ?? [];
  regions.set(id, points);
  if (entry?.dwell && Array.from(dwell.options).some(option => Number(option.value) === entry.dwell)) {
    dwell.value = String(entry.dwell);
  }
  if (entry?.roi) {
    object.value = "motorcycle";
    confidence.value = String(entry.confidence);
    updateConfidenceLabel();
  }
  monitor = new ParkingMonitor({ dwellSeconds: Number(dwell.value) });
  closeReview();
  clearZone.disabled = !points.length;
  for (const button of menu.querySelectorAll("[data-source]")) {
    button.setAttribute("aria-current", String(button.dataset.source === id));
  }
  media = element;
  invalidate();
}

function selectMedia(entry, autoplay = true) {
  toggleMenu(false);
  const element = entry.kind === "image" ? photo : video;
  sourceChanged(entry.id, element, entry);
  element.hidden = false;
  if (element === video) {
    video.controls = true;
    video.loop = false;
    video.src = entry.url;
    if (autoplay) video.play().catch(() => {});
  } else {
    photo.src = entry.url;
  }
}

async function startCamera() {
  toggleMenu(false);
  sourceChanged("camera", video);
  const requestedSource = sourceRevision;
  const cameraUnavailable = () => {
    if (requestedSource !== sourceRevision) return;
    sourceChanged("camera", null);
    setPill(feedState, "Offline", "uncertain");
    showStatus("Camera unavailable");
  };
  try {
    const newStream = await navigator.mediaDevices.getUserMedia({
      video: { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false,
    });
    if (requestedSource !== sourceRevision) {
      for (const track of newStream.getTracks()) track.stop();
      return;
    }
    stream = newStream;
    for (const track of stream.getVideoTracks()) {
      track.addEventListener("ended", cameraUnavailable, { once: true });
    }
    video.controls = false;
    video.loop = false;
    video.hidden = false;
    video.srcObject = stream;
    await video.play();
  } catch {
    cameraUnavailable();
  }
}

function setLibrary(entries) {
  mediaLibrary.clear();
  saved.replaceChildren();
  for (const entry of [...entries, ...localPhotos]) {
    mediaLibrary.set(entry.id, entry);
    const item = document.createElement("button");
    item.type = "button";
    item.textContent = entry.name;
    item.title = entry.name;
    item.dataset.source = entry.id;
    item.setAttribute("aria-current", String(entry.id === sourceId));
    item.addEventListener("click", () => selectMedia(entry));
    saved.append(item);
  }
}

async function loadLibrary() {
  const response = await fetch("/api/media");
  if (!response.ok) throw new Error("Media unavailable");
  const entries = await response.json();
  setLibrary(entries);
  return entries;
}

function mediaTime(time) {
  const tenths = Math.round(time * 10);
  const minutes = Math.floor(tenths / 600);
  const seconds = ((tenths % 600) / 10).toFixed(1).padStart(4, "0");
  return minutes + ":" + seconds;
}

function reviewLabel(state) {
  return { pending: "Review needed", confirmed: "Confirmed", dismissed: "Dismissed" }[state];
}

function makeSnapshot() {
  const image = document.createElement("canvas");
  image.width = Math.min(sample.width, 320);
  image.height = Math.max(1, Math.round(sample.height * image.width / sample.width));
  image.getContext("2d").drawImage(sample, 0, 0, image.width, image.height);
  return image.toDataURL("image/jpeg", .68);
}

function updateEvents() {
  eventCount.textContent = String(history.length);
  eventsEmpty.hidden = history.length > 0;
  exportEvents.disabled = history.length === 0;
  eventList.replaceChildren();
  for (const event of history) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "event-card";
    button.dataset.state = event.state;
    button.setAttribute("aria-current", String(reviewed === event));
    if (event.snapshot) {
      const thumb = document.createElement("img");
      thumb.className = "event-thumb";
      thumb.alt = "";
      thumb.src = event.snapshot;
      button.append(thumb);
    }
    const copy = document.createElement("span");
    copy.className = "event-copy";
    const title = document.createElement("span");
    title.className = "event-title";
    title.textContent = event.object === "person" ? event.sourceName + " · Person" : event.sourceName;
    const meta = document.createElement("span");
    meta.className = "event-meta";
    meta.textContent = mediaTime(event.time) + " · " + event.seconds.toFixed(1) + " s";
    const state = document.createElement("span");
    state.className = "event-state";
    state.dataset.state = event.state;
    state.textContent = reviewLabel(event.state);
    copy.append(title, meta);
    button.append(copy, state);
    button.addEventListener("click", () => reviewEvent(event));
    eventList.append(button);
  }
}

function addEvent(event, objectClass, score) {
  const region = points.map(point => [...point]);
  const preset = Boolean(currentEntry?.roi);
  if (sourceId !== "camera" && history.some(prior => prior.sourceId === sourceId && prior.object === objectClass
    && Math.abs(prior.time - event.time) < .65 && prior.threshold === Number(dwell.value)
    && JSON.stringify(prior.region) === JSON.stringify(region)
    && prior.box.every((value, index) => Math.abs(value - event.box[index]) < .025))) return;
  history.unshift({
    ...event,
    object: objectClass,
    sourceId,
    sourceName: sourceName.textContent,
    preset,
    region,
    confidence: score,
    confidenceThreshold: Number(confidence.value),
    threshold: Number(dwell.value),
    overlap: Math.min(1, boxOverlap(event.box)),
    state: "pending",
    snapshot: objectClass === "motorcycle" && (preset || keepEvidence.checked) ? makeSnapshot() : null,
  });
  if (history.length > 100) {
    const removed = history.pop();
    if (removed === reviewed) closeReview();
  }
  updateEvents();
}

function renderReview() {
  if (!reviewed) return;
  const available = Boolean(reviewed.snapshot) || replayEvidence === "ready";
  const title = available || replayEvidence === "opening"
    ? reviewLabel(reviewed.state) : "Evidence unavailable";
  document.querySelector("#review-title").textContent = title;
  const metadata = [
    mediaTime(reviewed.time),
    reviewed.seconds.toFixed(1) + " s",
    Math.round(reviewed.confidence * 100) + "% score",
    Math.round(reviewed.overlap * 100) + "% in zone",
  ];
  if (!available && replayEvidence === "opening") metadata.push("Opening recording");
  document.querySelector("#review-meta").textContent = metadata.join(" · ");
  if (reviewed.snapshot) reviewImage.src = reviewed.snapshot;
  else reviewImage.removeAttribute("src");
  reviewImage.hidden = !reviewed.snapshot;
  confirmEvent.disabled = !available || reviewed.state === "confirmed";
  dismissEvent.disabled = reviewed.state === "dismissed";
  reviewPanel.hidden = false;
}

function closeReview() {
  reviewed = null;
  replayEvidence = "unavailable";
  reviewPanel.hidden = true;
  reviewImage.removeAttribute("src");
  updateEvents();
}

function reviewEvent(event) {
  const entry = mediaLibrary.get(event.sourceId);
  if (entry && sourceId !== entry.id) selectMedia(entry, false);
  reviewed = event;
  replayEvidence = entry ? "opening" : "unavailable";
  if (entry) {
    const requestedSource = sourceRevision;
    const stillSelected = () => requestedSource === sourceRevision && reviewed === event;
    const markReady = () => {
      if (!stillSelected() || video.readyState < 2 || video.seeking ||
          Math.abs(video.currentTime - event.time) > .1) return;
      replayEvidence = "ready";
      renderReview();
      draw();
    };
    const seek = () => {
      if (!stillSelected()) return;
      video.pause();
      if (Math.abs(video.currentTime - event.time) > .001) {
        video.addEventListener("seeked", markReady, { once: true });
        video.currentTime = event.time;
      } else if (video.readyState < 2) {
        video.addEventListener("loadeddata", markReady, { once: true });
      } else {
        markReady();
      }
    };
    if (video.readyState >= 1) queueMicrotask(seek);
    else video.addEventListener("loadedmetadata", seek, { once: true });
  }
  invalidate();
  renderReview();
  updateEvents();
}

function markEvent(state) {
  if (!reviewed || (state === "confirmed" && confirmEvent.disabled)) return;
  reviewed.state = state;
  renderReview();
  updateEvents();
  draw();
}

function exportHistory() {
  const events = history.map(event => ({
    source: event.preset ? event.sourceName : event.sourceId === "camera" ? "Camera" : "Upload",
    object: event.object, video_time_s: Number(event.time.toFixed(3)),
    stationary_time_s: Number(event.seconds.toFixed(3)), dwell_threshold_s: event.threshold,
    model_score: event.confidence, confidence_threshold: event.confidenceThreshold,
    zone_overlap: Number(event.overlap.toFixed(4)), box_xyxy: event.box,
    zone_vertices: event.region, review: event.state,
  }));
  const data = new Blob([JSON.stringify({ format_version: 1, events }, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(data);
  const download = document.createElement("a");
  download.href = url;
  download.download = "campus-events.json";
  download.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function mediaSize() {
  if (media === video) return [video.videoWidth, video.videoHeight];
  if (media === photo) return [photo.naturalWidth, photo.naturalHeight];
  return [0, 0];
}

function fitSurface() {
  const [naturalWidth, naturalHeight] = mediaSize();
  if (!naturalWidth || !naturalHeight) return;
  stage.style.setProperty("--media-aspect", naturalWidth + " / " + naturalHeight);
  const scale = Math.min(stage.clientWidth / naturalWidth, stage.clientHeight / naturalHeight);
  width = naturalWidth * scale;
  height = naturalHeight * scale;
  surface.style.width = width + "px";
  surface.style.height = height + "px";
  const ratio = window.devicePixelRatio || 1;
  overlay.width = Math.max(1, Math.round(width * ratio));
  overlay.height = Math.max(1, Math.round(height * ratio));
  pen.setTransform(overlay.width / width, 0, 0, overlay.height / height, 0, 0);
  surface.hidden = false;
  zone.disabled = false;
  draw();
}

function boxOverlap(box) {
  return regionOverlap(points, box);
}

function crossesPath(start, end, first, last) {
  const turn = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
  const within = (a, b, c) => a.every((value, axis) =>
    c[axis] >= Math.min(value, b[axis]) - 1e-9 && c[axis] <= Math.max(value, b[axis]) + 1e-9);
  for (let i = first; i < last; i++) {
    const [a, b] = [points[i], points[i + 1]];
    const directions = [turn(start, end, a), turn(start, end, b), turn(a, b, start), turn(a, b, end)];
    if ((directions[0] * directions[1] < 0 && directions[2] * directions[3] < 0) ||
        (Math.abs(directions[0]) < 1e-9 && within(start, end, a)) ||
        (Math.abs(directions[1]) < 1e-9 && within(start, end, b)) ||
        (Math.abs(directions[2]) < 1e-9 && within(a, b, start)) ||
        (Math.abs(directions[3]) < 1e-9 && within(a, b, end))) return true;
  }
  return false;
}

function draw() {
  updateResult();
  if (surface.hidden) return;
  pen.clearRect(0, 0, width, height);
  const replay = inRecordedReview() && replayEvidence === "ready";
  const vertices = replay ? reviewed.region : points;
  const closed = replay || validZone();
  if (vertices.length) {
    pen.beginPath();
    vertices.forEach(([x, y], index) => {
      if (index === 0) pen.moveTo(x * width, y * height);
      else pen.lineTo(x * width, y * height);
    });
    if (closed) {
      pen.closePath();
      pen.fillStyle = "rgba(75, 168, 255, .17)";
      pen.fill("evenodd");
    }
    pen.strokeStyle = "#79beff";
    pen.lineWidth = 1.5;
    pen.stroke();
  }
  const visible = replay ? [{ box: reviewed.box, state: "alert", seconds: reviewed.seconds }] : observations;
  for (const track of visible) {
    const [x1, y1, x2, y2] = track.box;
    const bounds = [x1 * width, y1 * height, (x2 - x1) * width, (y2 - y1) * height];
    const color = { pending: "#ffd166", alert: "#ff646b", present: "#6ff1b0" }[track.state] || "#8fceff";
    pen.lineWidth = 4;
    pen.strokeStyle = "rgba(0, 0, 0, .6)";
    pen.strokeRect(...bounds);
    pen.lineWidth = 2;
    pen.strokeStyle = color;
    pen.strokeRect(...bounds);
    if (track.state === "pending" || track.state === "alert") {
      const text = track.seconds.toFixed(1) + " s";
      pen.font = "600 12px system-ui";
      const labelWidth = pen.measureText(text).width + 10;
      const labelX = Math.min(bounds[0], width - labelWidth);
      const labelY = Math.max(0, bounds[1] - 20);
      pen.fillStyle = color;
      pen.fillRect(labelX, labelY, labelWidth, 19);
      pen.fillStyle = "#19202b";
      pen.fillText(text, labelX + 5, labelY + 13);
    }
  }
  if (editing) {
    for (const [x, y] of points) {
      pen.beginPath();
      pen.arc(x * width, y * height, 4, 0, Math.PI * 2);
      pen.fillStyle = "#fff";
      pen.fill();
      pen.strokeStyle = "#0071e3";
      pen.lineWidth = 1.5;
      pen.stroke();
    }
  }
}

async function infer(now) {
  const [naturalWidth, naturalHeight] = mediaSize();
  if (!naturalWidth || !naturalHeight || pending || now < nextRequest) return;
  if (media === video && (video.readyState < 2 || video.seeking)) return;
  if (media === photo && !photo.complete) return;

  const time = media === video
    ? (video.requestVideoFrameCallback && !video.paused ? presentedTime : video.currentTime)
    : 0;
  if (time === null) return;
  if (time === lastTime) return;
  lastTime = time;
  pending = true;
  nextRequest = now + 32;
  const requestedRevision = revision;
  const choice = object.value;

  try {
    const scale = Math.min(960 / Math.max(naturalWidth, naturalHeight), 1);
    const sampleWidth = Math.max(1, Math.round(naturalWidth * scale));
    const sampleHeight = Math.max(1, Math.round(naturalHeight * scale));
    if (sample.width !== sampleWidth || sample.height !== sampleHeight) {
      sample.width = sampleWidth;
      sample.height = sampleHeight;
    }
    sampler.drawImage(media, 0, 0, sampleWidth, sampleHeight);
    const jpeg = await new Promise(resolve => sample.toBlob(resolve, "image/jpeg", .87));
    if (!jpeg || requestedRevision !== revision) return;
    const data = new FormData();
    data.append("frame", jpeg, "frame.jpg");
    const params = new URLSearchParams({ object_class: choice, confidence: confidence.value });
    const response = await fetch("/api/detect?" + params, {
      method: "POST", body: data,
    });
    if (!response.ok) throw new Error("Detection unavailable");
    const result = await response.json();
    if (requestedRevision === revision) {
      quality = result.quality;
      const canTrack = media === video && !video.paused && !video.ended && eventsEnabled(choice) && !editing
        && !inRecordedReview() && validZone() && quality === "usable";
      if (canTrack) {
        const current = monitor.update(result.boxes, time, boxOverlap);
        observations = current.tracks;
        for (const event of current.events) addEvent(event, choice, result.scores[result.boxes.indexOf(event.box)]);
      } else {
        monitor.reset();
        const hasZone = validZone();
        observations = result.boxes.map(box => ({ box,
          state: media === photo && hasZone && boxOverlap(box) >= .15 ? "present" : "outside" }));
      }
      draw();
      if (status.value === "Detection unavailable") showStatus();
    }
  } catch {
    if (requestedRevision === revision) {
      monitor.reset();
      observations = [];
      quality = null;
      draw();
      setResult("Detection unavailable", "uncertain");
      showStatus("Detection unavailable");
      nextRequest = now + 1500;
      lastTime = null;
    }
  } finally {
    pending = false;
  }
}

function tick(now) {
  if (media && !surface.hidden) void infer(now);
  requestAnimationFrame(tick);
}

upload.addEventListener("click", () => toggleMenu(menu.hidden));
document.addEventListener("click", event => {
  if (!event.target.closest(".source")) toggleMenu(false);
});
document.querySelector("#pick-file").addEventListener("click", () => {
  toggleMenu(false);
  file.click();
});
camera.dataset.source = "camera";
camera.addEventListener("click", () => void startCamera());
file.addEventListener("change", async () => {
  const selected = file.files[0];
  file.value = "";
  if (!selected) return;
  const uploadRevision = revision;
  upload.disabled = true;
  showStatus();
  try {
    if (!keepUploads.checked && /\.(jpe?g|png|webp)$/i.test(selected.name)) {
      if (selected.size > 15 * 1024 * 1024) throw new Error("File is too large");
      const bitmap = await createImageBitmap(selected);
      const allowed = bitmap.width * bitmap.height <= 20000000;
      bitmap.close();
      if (!allowed) throw new Error("Image resolution is too large");
      const photoEntry = { id: crypto.randomUUID(), name: selected.name, kind: "image",
        url: URL.createObjectURL(selected), storage: "tab" };
      const remote = [...mediaLibrary.values()].filter(item => item.storage !== "tab");
      localPhotos.push(photoEntry);
      if (uploadRevision === revision) selectMedia(photoEntry);
      setLibrary(remote);
      return;
    }
    const data = new FormData();
    data.append("file", selected);
    data.append("keep", String(keepUploads.checked));
    const response = await fetch("/api/media", { method: "POST", body: data });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail);
    if (uploadRevision === revision) selectMedia(result);
    await loadLibrary();
  } catch (error) {
    if (uploadRevision === revision) showStatus(error.message || "Upload unavailable");
  } finally {
    upload.disabled = false;
  }
});

zone.addEventListener("click", () => setEditing(!editing));
clearZone.addEventListener("click", () => {
  points.splice(0);
  clearZone.disabled = true;
  closeReview();
  invalidate();
});
dwell.addEventListener("change", () => {
  monitor = new ParkingMonitor({ dwellSeconds: Number(dwell.value) });
  invalidate();
});
confidence.addEventListener("input", () => {
  updateConfidenceLabel();
  invalidate();
});
object.addEventListener("change", () => invalidate());
confirmEvent.addEventListener("click", () => markEvent("confirmed"));
dismissEvent.addEventListener("click", () => markEvent("dismissed"));
document.querySelector("#close-review").addEventListener("click", () => {
  closeReview();
  invalidate();
});
exportEvents.addEventListener("click", exportHistory);
keepEvidence.addEventListener("change", () => {
  if (keepEvidence.checked) return;
  for (const event of history) if (!event.preset) event.snapshot = null;
  renderReview();
  updateEvents();
});
overlay.addEventListener("pointerdown", event => {
  if (!editing || event.button !== 0) return;
  const bounds = overlay.getBoundingClientRect();
  const point = [(event.clientX - bounds.left) / bounds.width,
    (event.clientY - bounds.top) / bounds.height];
  if (points.length && Math.hypot((points.at(-1)[0] - point[0]) * width,
                                (points.at(-1)[1] - point[1]) * height) < 3) return;
  if (crossesPath(points.at(-1), point, 0, points.length - 2)) return;
  points.push(point);
  clearZone.disabled = false;
  draw();
});
overlay.addEventListener("contextmenu", event => {
  if (!editing) return;
  event.preventDefault();
  points.pop();
  clearZone.disabled = !points.length;
  draw();
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    if (!menu.hidden) {
      toggleMenu(false);
      upload.focus();
    } else if (editing) {
      setEditing(false);
    } else if (reviewed) {
      closeReview();
      invalidate();
    }
  }
  if (editing && ["Backspace", "Delete"].includes(event.key)) {
    event.preventDefault();
    points.pop();
    clearZone.disabled = !points.length;
    draw();
  }
});

video.addEventListener("loadeddata", () => {
  fitSurface();
  if (video.requestVideoFrameCallback && videoFrameCallback === null) {
    const onFrame = (_, frame) => {
      presentedTime = frame.mediaTime;
      videoFrameCallback = video.requestVideoFrameCallback(onFrame);
    };
    videoFrameCallback = video.requestVideoFrameCallback(onFrame);
  }
});
video.addEventListener("resize", fitSurface);
video.addEventListener("seeking", () => {
  presentedTime = null;
  if (inRecordedReview() && Math.abs(video.currentTime - reviewed.time) > .1) closeReview();
  invalidate();
});
video.addEventListener("play", () => {
  if (inRecordedReview()) {
    closeReview();
    invalidate();
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) invalidate();
});
photo.addEventListener("load", fitSurface);
for (const element of [photo, video]) {
  element.addEventListener("error", () => {
    if (media !== element) return;
    if (inRecordedReview()) {
      replayEvidence = "unavailable";
      renderReview();
    }
    showStatus("Media unavailable");
  });
}
new ResizeObserver(fitSurface).observe(stage);
requestAnimationFrame(tick);
const initialRevision = sourceRevision;
loadLibrary()
  .then(entries => {
    if (sourceRevision === initialRevision && entries.length) selectMedia(entries[0]);
  })
  .catch(() => showStatus("Media unavailable"));
