import { api, connectLive, element, percent, showPending } from "./live.mjs";
import { containRect, drawZone, prepareCanvas } from "./draw.mjs";
import { icon, showSystem, withIcon } from "./icons.mjs";

const rows = document.querySelector("#camera-rows");
const form = document.querySelector("#form");
const still = document.querySelector("#still");
const canvas = document.querySelector("#zone-canvas");
const stageNote = document.querySelector("#stage-note");
const zoneHint = document.querySelector("#zone-hint");
const formError = document.querySelector("#form-error");
const dirtyChip = document.querySelector("#dirty");
const switchBar = document.querySelector("#switch-bar");
const playlist = document.querySelector("#playlist");
const confidence = document.querySelector("#confidence");
const fields = {
  name: document.querySelector("#name"),
  url: document.querySelector("#url"),
  offset: document.querySelector("#offset"),
  dwell: document.querySelector("#dwell"),
  sampleHz: document.querySelector("#sample-hz"),
  object: document.querySelector("#object"),
  enabled: document.querySelector("#enabled"),
};

let cameras = [];
let statuses = new Map();
let clips = [];
let maxCameras = 16;
let phoneInfo = null;
let device = "";
let draft = null;
let original = "";
let sourceType = "stream";
let pendingOpen = undefined;
let stillUrl = null;

// ---------------------------------------------------------------- status presentation

function look(status) {
  if (!status) return ["", "Saved"];
  if (status.feed === "disabled") return ["", "Off"];
  if (status.feed === "connecting") return ["", "Connecting"];
  if (status.feed === "reconnecting") return ["alert", "Offline"];
  if (status.feed === "no-signal") return ["alert", "No signal"];
  if (status.quality === "low-light") return ["warn", "Low visibility"];
  if (!status.zone_set) return ["warn", "No zone"];
  if (status.unchanged_feed) return ["warn", "Picture unchanged"];
  return ["live", "Live"];
}

function renderRows() {
  document.querySelector("#camera-count").textContent = `${cameras.length} of ${maxCameras}`;
  document.querySelector("#add").disabled = cameras.length >= maxCameras;
  rows.replaceChildren(...cameras.map(camera => {
    const status = statuses.get(camera.id) ?? camera;
    const [tone, label] = look(status);
    const row = element("button", "camera-row");
    row.type = "button";
    row.setAttribute("aria-current", String(draft?.id === camera.id));
    const dot = element("span", "dot");
    dot.dataset.tone = tone;
    const copy = element("span");
    const [kind, where] = sourceSummary(camera.source, status.source_label);
    const source = element("small");
    source.append(icon(kind, 12), document.createTextNode(where));
    copy.append(element("strong", "", camera.name), source);
    row.append(dot, copy, element("span", "row-state", label));
    row.addEventListener("click", () => requestOpen(camera.id));
    return row;
  }));
  renderEditorStatus();
}

function sourceSummary(source, label) {
  if (source.type === "phone") return ["phone", "Phone camera"];
  if (source.type === "clips") return ["clip", "Test clip · " + (label ?? "")];
  try {
    const url = new URL(source.url);
    const kind = url.pathname.toLowerCase().endsWith(".m3u8") ? "Internet stream" : url.protocol.startsWith("rtsp") ? "RTSP camera" : "HTTP stream";
    return ["stream", `${kind} · ${url.hostname}`];
  } catch {
    return ["stream", label ?? "Stream"];
  }
}

function renderEditorStatus() {
  const holder = document.querySelector("#editor-status");
  if (!draft?.id) return holder.replaceChildren();
  const [tone, label] = look(statuses.get(draft.id));
  const chip = element("span", "chip", label);
  if (tone) chip.dataset.tone = tone === "alert" ? "alert" : tone;
  holder.replaceChildren(chip);
}

// ---------------------------------------------------------------- editor

function blankCamera() {
  return {
    id: null, name: "", enabled: true, source: { type: "stream", url: "" },
    zone: [], dwell: 5, confidence: 0.35, sample_hz: 4, object: "motorcycle",
  };
}

function snapshotOf(value) {
  return JSON.stringify(value);
}

function isDirty() {
  return draft !== null && snapshotOf(readForm()) !== original;
}

function markDirty() {
  dirtyChip.hidden = !isDirty();
}

function requestOpen(id) {
  if (isDirty() && id !== draft.id) {
    pendingOpen = id;
    switchBar.hidden = false;
    return;
  }
  open(id);
}

function open(id) {
  pendingOpen = undefined;
  switchBar.hidden = true;
  const camera = id ? cameras.find(item => item.id === id) : null;
  draft = camera ? structuredClone({
    id: camera.id, name: camera.name, enabled: camera.enabled, source: camera.source,
    zone: camera.zone, dwell: camera.dwell, confidence: camera.confidence, sample_hz: camera.sample_hz,
    object: camera.object ?? "motorcycle",
  }) : blankCamera();
  history.replaceState(null, "", "/cameras" + (draft.id ? "#" + encodeURIComponent(draft.id) : ""));
  fillForm();
  original = snapshotOf(readForm());
  markDirty();
  renderRows();
  formError.hidden = true;
  document.querySelector("#editor-title").textContent = draft.id ? draft.name : "New camera";
  document.querySelector("#delete").hidden = !draft.id;
  document.querySelector("#delete-confirm").hidden = true;
  if (draft.id) loadStill();
  else showStill(null, "Enter a source and choose Test connection to get a picture for the zone.");
  if (!draft.id) fields.name.focus();
}

function fillForm() {
  fields.name.value = draft.name;
  setSource(draft.source.type);
  fields.url.value = draft.source.type === "stream" ? draft.source.url : "";
  fields.offset.value = draft.source.type === "clips" ? String(draft.source.offset) : "0";
  renderPlaylist(draft.source.type === "clips" ? draft.source.files : [clips[0]?.file]);
  fields.dwell.value = String(draft.dwell);
  fields.object.value = draft.object;
  if (![...fields.sampleHz.options].some(option => Number(option.value) === draft.sample_hz)) {
    fields.sampleHz.append(new Option(String(draft.sample_hz), String(draft.sample_hz)));
  }
  fields.sampleHz.value = String(draft.sample_hz);
  confidence.value = String(draft.confidence);
  fields.enabled.checked = draft.enabled;
  updateConfidenceLabel();
  drawEditor();
}

function readForm() {
  const source = sourceType === "stream"
    ? { type: "stream", url: fields.url.value.trim() }
    : sourceType === "phone" ? { type: "phone" }
    : { type: "clips", files: [...playlist.querySelectorAll("select")].map(select => select.value),
      offset: Number(fields.offset.value) || 0 };
  return {
    name: fields.name.value.trim(), enabled: fields.enabled.checked, source,
    zone: draft?.zone ?? [], dwell: Number(fields.dwell.value),
    confidence: Number(confidence.value), sample_hz: Number(fields.sampleHz.value),
    object: fields.object.value,
  };
}

function setSource(type) {
  sourceType = type;
  for (const button of document.querySelectorAll("[data-source]")) {
    button.setAttribute("aria-pressed", String(button.dataset.source === type));
  }
  document.querySelector("#stream-field").hidden = type !== "stream";
  document.querySelector("#clips-field").hidden = type !== "clips";
  document.querySelector("#phone-field").hidden = type !== "phone";
  document.querySelector("#probe").hidden = type === "phone";
  if (type === "phone") renderPhoneField();
}

function renderPhoneField() {
  const field = document.querySelector("#phone-field");
  const code = draft?.source?.type === "phone" ? draft.source.code : null;
  const steps = element("ol", "phone-steps");
  const step = (...parts) => {
    const item = element("li");
    item.append(...parts.map(part => typeof part === "string" ? document.createTextNode(part) : part));
    steps.append(item);
  };
  if (!phoneInfo) {
    field.replaceChildren(element("p", "warning",
      "Phone cameras are off. Stop the monitor and start it again with start.cmd --phone."));
    return;
  }
  const urls = phoneInfo.urls.length ? phoneInfo.urls : [`https://THIS-COMPUTER-IP:${phoneInfo.port}/phone`];
  step("Connect the phone to the same Wi-Fi as this computer, or to its Mobile hotspot.");
  step("In Safari open ", element("code", "", urls[0]),
       urls.length > 1 ? ` (or ${urls.slice(1).join(", ")})` : "", ".");
  step("Safari warns that the connection is not private, because the certificate is made by this computer. Choose Show Details, then visit this website.");
  if (code) step("Enter the code ", element("strong", "phone-code", code), ", choose Connect, then Start camera.");
  else step("Save this camera to get its pairing code.");
  field.replaceChildren(element("span", "field-label", "Phone in the browser"), steps);
}

function renderPlaylist(files) {
  playlist.replaceChildren(...files.filter(Boolean).map((file, index, all) => {
    const item = element("div", "playlist-item");
    const select = element("select");
    select.setAttribute("aria-label", `Clip ${index + 1}`);
    for (const clip of clips) select.append(new Option(clip.name, clip.file));
    select.value = file;
    select.addEventListener("change", markDirty);
    item.append(select);
    if (all.length > 1) {
      const remove = element("button", "control control-quiet", "Remove");
      remove.type = "button";
      remove.addEventListener("click", () => {
        renderPlaylist(currentFiles().filter((_, position) => position !== index));
        markDirty();
      });
      item.append(remove);
    }
    return item;
  }));
  document.querySelector("#add-clip").disabled = playlist.children.length >= 6;
}

function currentFiles() {
  return [...playlist.querySelectorAll("select")].map(select => select.value);
}

function updateConfidenceLabel() {
  document.querySelector("#confidence-label").textContent = percent(Number(confidence.value));
}

// ---------------------------------------------------------------- picture and zone

function showStill(url, note) {
  if (stillUrl?.startsWith("blob:")) URL.revokeObjectURL(stillUrl);
  stillUrl = url;
  still.hidden = !url;
  if (url) still.src = url;
  else still.removeAttribute("src");
  stageNote.replaceChildren(...(note ? [element("span", "", note)] : []));
  stageNote.hidden = !note;
  drawEditor();
}

// A camera that was just saved or turned on needs a moment before its first frame.
function loadStill(attempt = 0) {
  const id = draft.id;
  const image = new Image();
  const url = `/api/cameras/${encodeURIComponent(id)}/still.jpg?t=${Date.now()}`;
  image.onload = () => draft?.id === id && showStill(url, "");
  image.onerror = () => {
    if (draft?.id !== id) return;
    const status = statuses.get(id);
    const waiting = status?.feed === "connecting" || status?.network?.state === "buffering";
    if (status?.feed === "reconnecting" && status.error) {
      showStill(null, `No picture: ${status.error}. Check the address, then choose Test connection.`);
    } else if (status?.source?.type === "phone" && status.feed !== "live") {
      showStill(null, "No picture yet. Open the phone page on the phone and start its camera.");
    } else if (attempt < 6 || (waiting && attempt < 40)) {
      // Internet streams can take 10–40 s to buffer their first chunks.
      if (!stillUrl) showStill(null, waiting && attempt >= 6 ? "Buffering the stream… this can take up to a minute." : "Waiting for a picture from this camera…");
    } else {
      return showStill(null, "No picture from this camera yet. Choose Test connection.");
    }
    if (status?.feed !== "reconnecting" || attempt < 40) window.setTimeout(() => loadStill(attempt + 1), attempt < 6 ? 800 : 2000);
  };
  image.src = url;
}

async function probe() {
  formError.hidden = true;
  const button = document.querySelector("#probe");
  button.disabled = true;
  button.textContent = "Connecting…";
  try {
    const response = await api("/api/cameras/probe", { json: { id: draft.id, source: readForm().source } });
    const blob = await response.blob();
    showStill(URL.createObjectURL(blob), "");
    button.textContent = "Connected ✓";
  } catch (error) {
    showStill(null, error.message);
    button.textContent = "Test connection";
  } finally {
    button.disabled = false;
    window.setTimeout(() => {
      if (!button.disabled) button.textContent = "Test connection";
    }, 2500);
  }
}

function imageRect() {
  return containRect(still.naturalWidth, still.naturalHeight, canvas.clientWidth, canvas.clientHeight);
}

function turn(a, b, c) {
  return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
}

function segmentsCross(a, b, c, d) {
  return turn(a, b, c) * turn(a, b, d) < 0 && turn(c, d, a) * turn(c, d, b) < 0;
}

function crossesExisting(start, end, skipFirst, skipLast) {
  const points = draft.zone;
  for (let index = 0; index < points.length - 1; index++) {
    if ((skipFirst && index === 0) || (skipLast && index === points.length - 2)) continue;
    if (segmentsCross(start, end, points[index], points[index + 1])) return true;
  }
  return false;
}

function zoneState() {
  const points = draft?.zone ?? [];
  if (!points.length) return ["", "Click the picture to place zone corners in order."];
  if (points.length < 3) return ["warn", `Add ${3 - points.length} more point${points.length === 2 ? "" : "s"}.`];
  if (crossesExisting(points.at(-1), points[0], true, true)) return ["warn", "The closing edge crosses the zone. Undo a point."];
  const saved = original && JSON.parse(original).zone;
  const changed = JSON.stringify(saved) !== JSON.stringify(points);
  return ["live", `Zone set · ${points.length} points.${changed ? " Save to apply it." : ""}`];
}

function drawEditor() {
  const { pen } = prepareCanvas(canvas);
  const [, hint] = zoneState();
  zoneHint.textContent = hint;
  if (!still.naturalWidth || still.hidden || !draft) return;
  const rect = imageRect();
  const valid = zoneState()[0] === "live";
  drawZone(pen, draft.zone, rect, { closed: valid, lineWidth: 2 });
  for (const [x, y] of draft.zone) {
    pen.beginPath();
    pen.arc(rect.x + x * rect.width, rect.y + y * rect.height, 4.5, 0, Math.PI * 2);
    pen.fillStyle = "#fff";
    pen.fill();
    pen.strokeStyle = "#0071e3";
    pen.lineWidth = 1.5;
    pen.stroke();
  }
}

canvas.addEventListener("pointerdown", event => {
  if (event.button !== 0 || !draft || still.hidden || !still.naturalWidth) return;
  const bounds = canvas.getBoundingClientRect();
  const rect = imageRect();
  const x = (event.clientX - bounds.left - rect.x) / rect.width;
  const y = (event.clientY - bounds.top - rect.y) / rect.height;
  if (x < 0 || x > 1 || y < 0 || y > 1 || draft.zone.length >= 24) return;
  const point = [Number(x.toFixed(4)), Number(y.toFixed(4))];
  const last = draft.zone.at(-1);
  if (last && Math.hypot((last[0] - x) * rect.width, (last[1] - y) * rect.height) < 4) return;
  if (last && crossesExisting(last, point, false, true)) {
    zoneHint.textContent = "That edge would cross the zone. Place the point elsewhere.";
    return;
  }
  draft.zone = [...draft.zone, point];
  drawEditor();
  markDirty();
});

function undoPoint() {
  if (!draft?.zone.length) return;
  draft.zone = draft.zone.slice(0, -1);
  drawEditor();
  markDirty();
}

canvas.addEventListener("contextmenu", event => {
  event.preventDefault();
  undoPoint();
});
document.querySelector("#undo-point").addEventListener("click", undoPoint);
document.querySelector("#clear-zone").addEventListener("click", () => {
  draft.zone = [];
  drawEditor();
  markDirty();
});
document.querySelector("#refresh-still").addEventListener("click", () => (draft?.id ? loadStill() : probe()));
document.querySelector("#probe").addEventListener("click", probe);
still.addEventListener("load", drawEditor);
new ResizeObserver(drawEditor).observe(canvas);

// ---------------------------------------------------------------- saving

form.addEventListener("submit", async event => {
  event.preventDefault();
  formError.hidden = true;
  const payload = readForm();
  const [zoneTone, zoneMessage] = zoneState();
  if (payload.zone.length && zoneTone !== "live") {
    formError.textContent = zoneMessage;
    formError.hidden = false;
    return;
  }
  const save = document.querySelector("#save");
  save.disabled = true;
  try {
    const response = draft.id
      ? await api("/api/cameras/" + encodeURIComponent(draft.id), { method: "PUT", json: payload })
      : await api("/api/cameras", { json: payload });
    const saved = await response.json();
    await loadCameras();
    open(saved.id);
  } catch (error) {
    formError.textContent = error.message;
    formError.hidden = false;
  } finally {
    save.disabled = false;
  }
});

document.querySelector("#cancel").addEventListener("click", () => open(draft?.id ?? cameras[0]?.id ?? null));
document.querySelector("#delete").addEventListener("click", () => {
  document.querySelector("#delete").hidden = true;
  document.querySelector("#delete-confirm").hidden = false;
  document.querySelector("#delete-no").focus();
});
document.querySelector("#delete-no").addEventListener("click", () => {
  document.querySelector("#delete").hidden = false;
  document.querySelector("#delete-confirm").hidden = true;
});
document.querySelector("#delete-yes").addEventListener("click", async () => {
  try {
    await api("/api/cameras/" + encodeURIComponent(draft.id), { method: "DELETE" });
    original = snapshotOf(readForm());
    await loadCameras();
    open(cameras[0]?.id ?? null);
  } catch (error) {
    formError.textContent = error.message;
    formError.hidden = false;
  }
});

document.querySelector("#add").addEventListener("click", () => requestOpen(null));
document.querySelector("#switch-discard").addEventListener("click", () => open(pendingOpen));
document.querySelector("#switch-stay").addEventListener("click", () => {
  pendingOpen = undefined;
  switchBar.hidden = true;
});
for (const button of document.querySelectorAll("[data-source]")) {
  button.addEventListener("click", () => {
    setSource(button.dataset.source);
    if (button.dataset.source === "clips" && !playlist.children.length) renderPlaylist([clips[0]?.file]);
    markDirty();
  });
}
document.querySelector("#add-clip").addEventListener("click", () => {
  renderPlaylist([...currentFiles(), clips[0]?.file]);
  markDirty();
});
confidence.addEventListener("input", () => {
  updateConfidenceLabel();
  markDirty();
});
for (const input of Object.values(fields)) {
  input.addEventListener("input", markDirty);
  input.addEventListener("change", markDirty);
}
document.querySelector("#retention").addEventListener("change", async event => {
  try {
    await api("/api/settings", { method: "PUT", json: { retention_days: Number(event.target.value) } });
  } catch (error) {
    formError.textContent = error.message;
    formError.hidden = false;
  }
});
window.addEventListener("beforeunload", event => {
  if (isDirty()) event.preventDefault();
});

// ---------------------------------------------------------------- data

async function loadCameras() {
  const data = await (await api("/api/cameras")).json();
  cameras = data.cameras;
  clips = data.clips;
  maxCameras = data.max_cameras;
  phoneInfo = data.phone;
  for (const status of data.cameras) statuses.set(status.id, status);
  document.querySelector("#retention").value = String(data.retention_days);
  device = data.device;
  showSystem(document.querySelector("#system"), device, data.load);
  renderRows();
}

connectLive({
  frames: false,
  onState: message => {
    statuses = new Map(message.cameras.map(status => [status.id, status]));
    showSystem(document.querySelector("#system"), device, message.load);
    renderRows();
  },
  onEvents: message => showPending(message.counts.totals.pending),
  onConnection: connected => {
    document.querySelector("#connection").hidden = connected;
  },
});

loadCameras().then(() => {
  const wanted = decodeURIComponent(location.hash.slice(1));
  withIcon(document.querySelector("#add"), "plus");
  if (wanted === "new" && cameras.length < maxCameras) open(null);
  else open(cameras.some(camera => camera.id === wanted) ? wanted : cameras[0]?.id ?? null);
}).catch(error => {
  formError.textContent = error.message;
  formError.hidden = false;
});
