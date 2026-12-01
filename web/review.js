import { ago, api, connectLive, dayAndTime, element, percent, showPending } from "./live.mjs";
import { COLORS, containRect, drawBox, drawZone, prepareCanvas } from "./draw.mjs";
import { icon, withIcon } from "./icons.mjs";

const list = document.querySelector("#queue-list");
const queueEmpty = document.querySelector("#queue-empty");
const cameraFilter = document.querySelector("#camera-filter");
const rangeFilter = document.querySelector("#range-filter");
const detail = document.querySelector("#detail");
const detailEmpty = document.querySelector("#detail-empty");
const clip = document.querySelector("#clip");
const snapshot = document.querySelector("#snapshot");
const overlay = document.querySelector("#snapshot-overlay");
const missing = document.querySelector("#evidence-missing");
const note = document.querySelector("#note");
const saveState = document.querySelector("#save-state");
const advance = document.querySelector("#advance");
const deleteButton = document.querySelector("#delete");
const deleteConfirm = document.querySelector("#delete-confirm");
const connection = document.querySelector("#connection");

const params = new URLSearchParams(location.search);
let stateFilter = params.has("state") ? params.get("state") : params.has("event") ? "" : "pending";
let cameraId = params.get("camera") ?? "";
let events = [];
let selected = null;
let view = "clip";
let revision = null;
let refreshTimer = 0;
const cameraNames = new Map();
advance.checked = localStorage.getItem("review.advance") !== "off";

const STATE_LABEL = { pending: "To review", confirmed: "Confirmed", dismissed: "Dismissed" };
const STATE_TONE = { pending: "alert", confirmed: "live", dismissed: "offline" };

// ---------------------------------------------------------------- data

function since() {
  const range = rangeFilter.value;
  if (!range) return null;
  if (range === "today") {
    const start = new Date();
    start.setHours(0, 0, 0, 0);
    return start.getTime() / 1000;
  }
  return Date.now() / 1000 - Number(range);
}

function query() {
  const search = new URLSearchParams();
  if (stateFilter) search.set("state", stateFilter);
  if (cameraId) search.set("camera", cameraId);
  const from = since();
  if (from !== null) search.set("since", String(from));
  return search;
}

function syncUrl() {
  const search = new URLSearchParams();
  search.set("state", stateFilter);
  if (cameraId) search.set("camera", cameraId);
  if (selected) search.set("event", selected.id);
  history.replaceState(null, "", "/review?" + search);
}

async function refresh() {
  const search = query();
  search.set("limit", "500");
  const data = await (await api("/api/events?" + search)).json();
  events = data.events;
  revision = data.revision;
  renderCounts(data.counts);
  for (const event of events) if (!cameraNames.has(event.camera_id)) cameraNames.set(event.camera_id, event.camera_name);
  renderCameraOptions();
  if (selected) {
    const fresh = events.find(event => event.id === selected.id);
    if (fresh) selected = fresh;
    else {
      try {
        selected = await (await api("/api/events/" + selected.id)).json();
      } catch {
        selected = null;
      }
    }
  }
  renderList();
  renderDetail();
}

function scheduleRefresh() {
  window.clearTimeout(refreshTimer);
  refreshTimer = window.setTimeout(() => refresh().catch(() => {}), 250);
}

// ---------------------------------------------------------------- rendering

function renderCounts(counts) {
  const scope = cameraId ? counts.cameras[cameraId] ?? {} : counts.totals;
  for (const span of document.querySelectorAll("[data-count]")) {
    const value = scope[span.dataset.count] ?? 0;
    span.textContent = value ? String(value) : "";
  }
  showPending(counts.totals.pending);
}

function renderCameraOptions() {
  const options = [...cameraNames].sort((a, b) => a[1].localeCompare(b[1]));
  if (cameraFilter.options.length - 1 !== options.length) {
    cameraFilter.replaceChildren(new Option("All cameras", ""), ...options.map(([id, name]) => new Option(name, id)));
  }
  cameraFilter.value = cameraId;
}

function renderList() {
  for (const button of document.querySelectorAll("[data-state]")) {
    button.setAttribute("aria-pressed", String(button.dataset.state === stateFilter));
  }
  list.replaceChildren(...events.map(event => {
    const item = element("button", "queue-item");
    item.type = "button";
    item.setAttribute("role", "option");
    item.setAttribute("aria-current", String(selected?.id === event.id));
    item.dataset.id = event.id;
    const thumb = event.has_snapshot ? element("img") : element("span", "thumb-empty");
    if (event.has_snapshot) {
      thumb.src = `/api/events/${event.id}/thumb.jpg`;
      thumb.alt = "";
      thumb.loading = "lazy";
    }
    const copy = element("span", "event-copy");
    const flags = element("span", "flags");
    if (event.unchanged_feed) {
      const flag = element("span", "chip", "Still picture");
      flag.dataset.tone = "warn";
      flags.append(flag);
    }
    if (event.test_source) {
      const flag = element("span", "chip", "Test clip");
      flag.dataset.tone = "test";
      flags.append(flag);
    }
    copy.append(element("strong", "", event.camera_name),
      element("small", "", `${dayAndTime(event.created_at)} · ${event.dwell_s.toFixed(1)} s · ${percent(event.score)}`));
    if (flags.children.length) copy.append(flags);
    const state = element("span", "chip", STATE_LABEL[event.state]);
    state.dataset.tone = STATE_TONE[event.state];
    item.append(thumb, copy, state);
    item.addEventListener("click", () => select(event));
    return item;
  }));
  const narrowed = cameraId || rangeFilter.value;
  const [title, text] = stateFilter === "pending" && !narrowed
    ? ["All caught up", "Nothing is waiting for a decision. New events appear here as cameras raise them."]
    : narrowed || stateFilter !== "pending" && stateFilter
      ? ["No matching events", "Try another camera, time range or status."]
      : ["No events yet", "Events appear here when a vehicle stays in a zone longer than its dwell time."];
  document.querySelector("#queue-empty-title").textContent = title;
  document.querySelector("#queue-empty-text").textContent = text;
  queueEmpty.hidden = events.length > 0;
  const emptyIcon = document.querySelector("#detail-empty .empty-icon");
  const iconName = events.length ? "review" : stateFilter === "pending" && !narrowed ? "check" : "inbox";
  if (emptyIcon.dataset.icon !== iconName) {
    emptyIcon.dataset.icon = iconName;
    emptyIcon.replaceChildren(icon(iconName, 22));
  }
  document.querySelector("#detail-empty-title").textContent = events.length ? "Select an event" : title;
  document.querySelector("#detail-empty-text").textContent = events.length
    ? "Its clip, snapshot and measurements appear here, with buttons to confirm or dismiss it."
    : text;
  list.hidden = !events.length;
}

function metric(label, value, detailText) {
  const box = element("div", "metric");
  box.append(element("span", "", label), element("strong", "", value));
  if (detailText) box.append(element("small", "", detailText));
  return box;
}

function renderDetail() {
  deleteConfirm.hidden = true;
  deleteButton.hidden = false;
  if (!selected) {
    detail.hidden = true;
    detailEmpty.hidden = false;
    clip.pause();
    clip.removeAttribute("src");
    return;
  }
  const event = selected;
  detail.hidden = false;
  detailEmpty.hidden = true;
  document.querySelector("#detail-title").textContent = event.camera_name;
  const chips = [[STATE_LABEL[event.state], STATE_TONE[event.state]]];
  if (event.test_source) chips.push(["Test clip", "test"]);
  document.querySelector("#detail-chips").replaceChildren(...chips.map(([text, tone]) => {
    const chip = element("span", "chip", text);
    chip.dataset.tone = tone;
    return chip;
  }));
  document.querySelector("#warning").hidden = !event.unchanged_feed;

  const reviewed = event.reviewed_at ? `${STATE_LABEL[event.state]} ${dayAndTime(event.reviewed_at)}` : "Not reviewed yet";
  document.querySelector("#metrics").replaceChildren(
    metric("Raised", dayAndTime(event.created_at), ago(event.created_at)),
    metric("Stationary in zone", event.dwell_s.toFixed(1) + " s", `threshold ${event.threshold_s} s`),
    metric("Model score", percent(event.score), `${event.object_class ?? "motorcycle"} class · minimum ${percent(event.confidence_threshold)}`),
    metric("Box inside zone", percent(event.overlap), "minimum 15%"),
    metric("Decision", STATE_LABEL[event.state], reviewed),
  );
  if (document.activeElement !== note) note.value = event.note;
  saveState.textContent = "";
  document.querySelector("#confirm").disabled = event.state === "confirmed";
  document.querySelector("#dismiss").disabled = event.state === "dismissed";
  document.querySelector("#undo").hidden = event.state === "pending";
  renderEvidence();
}

function renderEvidence() {
  const event = selected;
  if (!event) return;
  const useClip = view === "clip" && event.has_clip;
  for (const button of document.querySelectorAll("[data-view]")) {
    button.setAttribute("aria-pressed", String(button.dataset.view === (useClip ? "clip" : "snapshot")));
    if (button.dataset.view === "clip") button.disabled = !event.has_clip;
  }
  clip.hidden = !useClip;
  const clipUrl = `/api/events/${event.id}/clip.mp4`;
  if (useClip) {
    if (!clip.src.endsWith(clipUrl)) {
      clip.src = clipUrl;
      clip.play().catch(() => {});
    }
  } else {
    clip.pause();
  }
  const showSnapshot = !useClip && event.has_snapshot;
  snapshot.hidden = !showSnapshot;
  overlay.hidden = !showSnapshot && !useClip;
  const snapshotUrl = `/api/events/${event.id}/snapshot.jpg`;
  if (showSnapshot && !snapshot.src.endsWith(snapshotUrl)) snapshot.src = snapshotUrl;
  else drawSnapshotOverlay();
  missing.hidden = useClip || showSnapshot;
  missing.textContent = "Evidence for this event is no longer stored.";
}

// The snapshot gets the zone and the event box. The clip moves, so it gets the zone only.
function drawSnapshotOverlay() {
  if (!selected || overlay.hidden) return;
  const onClip = !clip.hidden;
  const [w, h] = onClip ? [clip.videoWidth, clip.videoHeight] : [snapshot.naturalWidth, snapshot.naturalHeight];
  const { pen, width, height } = prepareCanvas(overlay);
  if (!w || !h) return;
  const rect = containRect(w, h, width, height);
  drawZone(pen, selected.zone, rect);
  if (!onClip) drawBox(pen, selected.box, rect, COLORS.event, selected.dwell_s.toFixed(1) + " s");
}

// ---------------------------------------------------------------- actions

function select(event, focusItem = true) {
  if (selected && note.value !== selected.note) saveNote();
  selected = event;
  view = event.has_clip ? "clip" : "snapshot";
  syncUrl();
  renderList();
  renderDetail();
  if (focusItem) list.querySelector(`[data-id="${event.id}"]`)?.scrollIntoView({ block: "nearest" });
}

function neighbour(step) {
  const index = events.findIndex(event => event.id === selected?.id);
  if (index === -1) return events[0] ?? null;
  return events[index + step] ?? null;
}

async function decide(state) {
  if (!selected || selected.state === state) return;
  const current = selected;
  const position = events.findIndex(event => event.id === current.id);
  const next = advance.checked && state !== "pending"
    ? events[position + 1] ?? events[position - 1] ?? null : null;
  saveState.textContent = "Saving…";
  try {
    const body = { state };
    if (note.value !== current.note) body.note = note.value;
    const updated = await (await api("/api/events/" + current.id, { method: "PATCH", json: body })).json();
    saveState.textContent = "";
    const leaves = stateFilter && stateFilter !== updated.state;
    if (next && next.id !== current.id) select(next);
    else selected = updated;
    if (leaves || !next) await refresh();
    else scheduleRefresh();
  } catch (error) {
    saveState.textContent = error.message;
  }
}

async function saveNote() {
  const event = selected;
  if (!event || note.value === event.note) return;
  saveState.textContent = "Saving…";
  try {
    const updated = await (await api("/api/events/" + event.id, { method: "PATCH", json: { note: note.value } })).json();
    if (selected?.id === updated.id) selected = updated;
    saveState.textContent = "Note saved";
  } catch (error) {
    saveState.textContent = error.message;
  }
}

async function remove() {
  const event = selected;
  if (!event) return;
  const next = neighbour(1) ?? neighbour(-1);
  try {
    await api("/api/events/" + event.id, { method: "DELETE" });
    selected = next && next.id !== event.id ? next : null;
    syncUrl();
    await refresh();
  } catch (error) {
    saveState.textContent = error.message;
  }
}

// ---------------------------------------------------------------- wiring

for (const button of document.querySelectorAll("[data-state]")) {
  button.addEventListener("click", () => {
    stateFilter = button.dataset.state;
    syncUrl();
    refresh();
  });
}
cameraFilter.addEventListener("change", () => {
  cameraId = cameraFilter.value;
  syncUrl();
  refresh();
});
rangeFilter.addEventListener("change", () => refresh());
for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => {
    view = button.dataset.view;
    renderEvidence();
  });
}
snapshot.addEventListener("load", drawSnapshotOverlay);
clip.addEventListener("loadedmetadata", drawSnapshotOverlay);
new ResizeObserver(drawSnapshotOverlay).observe(overlay);
document.querySelector("#confirm").addEventListener("click", () => decide("confirmed"));
document.querySelector("#dismiss").addEventListener("click", () => decide("dismissed"));
document.querySelector("#undo").addEventListener("click", () => decide("pending"));
advance.addEventListener("change", () => localStorage.setItem("review.advance", advance.checked ? "on" : "off"));
note.addEventListener("blur", saveNote);
note.addEventListener("keydown", event => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    saveNote();
    note.blur();
  }
  if (event.key === "Escape") note.blur();
});
deleteButton.addEventListener("click", () => {
  deleteButton.hidden = true;
  deleteConfirm.hidden = false;
  document.querySelector("#delete-no").focus();
});
document.querySelector("#delete-no").addEventListener("click", () => {
  deleteConfirm.hidden = true;
  deleteButton.hidden = false;
});
document.querySelector("#delete-yes").addEventListener("click", remove);
const exportMenu = document.querySelector("#export-menu");
withIcon(exportMenu.querySelector("summary"), "download");
for (const button of exportMenu.querySelectorAll("[data-export]")) {
  button.addEventListener("click", () => {
    exportMenu.open = false;
    const search = query();
    search.set("format", button.dataset.export);
    location.href = "/api/events/export?" + search;
  });
}
document.addEventListener("click", event => {
  if (!exportMenu.contains(event.target)) exportMenu.open = false;
});
for (const holder of document.querySelectorAll("[data-icon]")) holder.append(icon(holder.dataset.icon, 22));

document.addEventListener("keydown", event => {
  if (event.target.closest("input, select, textarea") || event.ctrlKey || event.metaKey || event.altKey) return;
  const key = event.key.toLowerCase();
  const actions = {
    j: () => neighbour(1) && select(neighbour(1)),
    arrowdown: () => neighbour(1) && select(neighbour(1)),
    k: () => neighbour(-1) && select(neighbour(-1)),
    arrowup: () => neighbour(-1) && select(neighbour(-1)),
    c: () => decide("confirmed"),
    d: () => decide("dismissed"),
    u: () => decide("pending"),
    n: () => note.focus(),
  };
  if (actions[key]) {
    event.preventDefault();
    actions[key]();
  }
});

connectLive({
  frames: false,
  onEvents: message => {
    showPending(message.counts.totals.pending);
    if (message.revision !== revision) scheduleRefresh();
  },
  onConnection: connected => {
    connection.hidden = connected;
  },
});

api("/api/cameras").then(response => response.json()).then(data => {
  for (const camera of data.cameras) cameraNames.set(camera.id, camera.name);
  renderCameraOptions();
}).catch(() => {});

(async () => {
  const wanted = params.get("event");
  if (wanted) {
    try {
      selected = await (await api("/api/events/" + wanted)).json();
      view = selected.has_clip ? "clip" : "snapshot";
    } catch { /* deleted or expired */ }
  }
  await refresh();
  if (!selected && events.length) select(events[0]);
})();
