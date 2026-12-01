// Phone camera page: pair with a code, then send camera frames to the monitor as JPEGs.

const SEND_FPS = 6;
const MAX_SIDE = 1280;
const QUALITY = 0.72;
const STORED_CODE = "phone-camera-code";

const $ = selector => document.querySelector(selector);
const video = $("#video");
const badge = $("#badge");
const canvas = document.createElement("canvas");

let code = null;
let stream = null;
let sending = false;
let wakeLock = null;
let sentTimes = [];

function setBadge(text, tone) {
  badge.textContent = text;
  badge.dataset.tone = tone ?? "";
}

function say(target, text, tone) {
  target.textContent = text;
  target.dataset.tone = tone ?? "";
}

async function post(path, body, headers = {}) {
  const response = await fetch(path, { method: "POST", body, headers, cache: "no-store" });
  if (!response.ok) {
    let detail = `Error ${response.status}`;
    try { detail = (await response.json()).detail ?? detail; } catch { /* not JSON */ }
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}

async function pair(candidate) {
  const camera = await post("/phone/pair", JSON.stringify({ code: candidate }), { "Content-Type": "application/json" });
  code = candidate;
  localStorage.setItem(STORED_CODE, candidate);
  $("#pair").hidden = true;
  for (const id of ["#camera", "#details", "#tips", "#forget"]) $(id).hidden = false;
  $("#subtitle").textContent = "Sending to " + camera.name;
  $("#fact-name").textContent = camera.name + (camera.enabled ? "" : " (monitoring is off)");
}

$("#pair").addEventListener("submit", async event => {
  event.preventDefault();
  const candidate = $("#code").value.replace(/\D/g, "");
  if (candidate.length !== 6) return say($("#pair-message"), "Enter all 6 digits.", "error");
  $("#pair-button").disabled = true;
  say($("#pair-message"), "Connecting…");
  try {
    await pair(candidate);
    say($("#pair-message"), "");
  } catch (error) {
    say($("#pair-message"), error.message, "error");
  } finally {
    $("#pair-button").disabled = false;
  }
});

async function keepAwake() {
  try {
    if ("wakeLock" in navigator && document.visibilityState === "visible") wakeLock = await navigator.wakeLock.request("screen");
  } catch { /* not supported or refused: the tip asks to keep the screen on */ }
}

async function startCamera() {
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    return say($("#camera-message"), "This browser blocks the camera on this page. Open it with https:// in Safari.", "error");
  }
  $("#start").disabled = true;
  say($("#camera-message"), "Asking for the camera…");
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 15 } },
    });
  } catch (error) {
    $("#start").disabled = false;
    const denied = error.name === "NotAllowedError";
    return say($("#camera-message"), denied
      ? "Camera access was refused. Allow it in Settings › Safari › Camera, then reload."
      : "Could not start the camera: " + error.message, "error");
  }
  video.srcObject = stream;
  await video.play().catch(() => {});
  $("#start").hidden = true;
  $("#stop").hidden = false;
  $("#start").disabled = false;
  say($("#camera-message"), "");
  keepAwake();
  sending = true;
  sendLoop();
}

function stopCamera(message) {
  sending = false;
  stream?.getTracks().forEach(track => track.stop());
  stream = null;
  video.srcObject = null;
  wakeLock?.release().catch(() => {});
  wakeLock = null;
  $("#start").hidden = false;
  $("#stop").hidden = true;
  setBadge("Camera off");
  $("#fact-rate").textContent = "—";
  if (message) say($("#camera-message"), message, "error");
}

function grabFrame() {
  const width = video.videoWidth;
  const height = video.videoHeight;
  if (!width || !height) return Promise.resolve(null);
  const scale = Math.min(1, MAX_SIDE / Math.max(width, height));
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
  $("#fact-size").textContent = `${canvas.width} × ${canvas.height}`;
  return new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", QUALITY));
}

async function sendLoop() {
  let failures = 0;
  while (sending) {
    const started = performance.now();
    if (document.visibilityState === "visible") {
      const blob = await grabFrame();
      if (blob) {
        try {
          await post("/phone/frame", blob, { "Content-Type": "image/jpeg", "X-Pairing-Code": code });
          failures = 0;
          sentTimes.push(performance.now());
          sentTimes = sentTimes.filter(time => performance.now() - time < 3000);
          const rate = sentTimes.length / 3;
          $("#fact-rate").textContent = `${rate.toFixed(1)} pictures per second`;
          setBadge("Live", rate >= 2 ? "live" : "warn");
          say($("#camera-message"), "");
        } catch (error) {
          if (error.status === 403 || error.status === 409) {
            stopCamera(error.message);
            if (error.status === 403) forget();
            return;
          }
          failures += 1;
          setBadge(failures > 2 ? "Not reaching the monitor" : "Retrying", "error");
          say($("#camera-message"), failures > 2
            ? "Cannot reach the monitor. Check that the phone is on the same Wi-Fi or hotspot as the computer."
            : "", "error");
          await new Promise(resolve => setTimeout(resolve, Math.min(4000, 500 * failures)));
        }
      }
    }
    const wait = 1000 / SEND_FPS - (performance.now() - started);
    if (wait > 0) await new Promise(resolve => setTimeout(resolve, wait));
  }
}

function forget() {
  localStorage.removeItem(STORED_CODE);
  code = null;
  $("#pair").hidden = false;
  for (const id of ["#camera", "#details", "#tips", "#forget"]) $(id).hidden = true;
  $("#subtitle").textContent = "Campus Obstruction Monitor";
}

$("#start").addEventListener("click", startCamera);
$("#stop").addEventListener("click", () => stopCamera());
$("#forget").addEventListener("click", () => { stopCamera(); forget(); });
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && sending) keepAwake();
  if (document.visibilityState !== "visible" && sending) setBadge("Paused while hidden", "warn");
});

const saved = localStorage.getItem(STORED_CODE);
if (saved) pair(saved).catch(() => forget());
