// Drawing for zones and tracked boxes over a picture, shared by the console pages.

export const COLORS = {
  zone: "#79beff",
  pending: "#ffd166",
  alert: "#ff646b",
  moving: "#8fceff",
  outside: "#8fceff",
  event: "#ff646b",
};

// Where an image of size (w, h) lands when contained in a (width, height) box.
export function containRect(w, h, width, height) {
  if (!w || !h) return { x: 0, y: 0, width, height };
  const scale = Math.min(width / w, height / h);
  return { x: (width - w * scale) / 2, y: (height - h * scale) / 2, width: w * scale, height: h * scale };
}

export function drawZone(pen, zone, rect, { closed = true, lineWidth = 1.5 } = {}) {
  if (!zone?.length) return;
  pen.beginPath();
  zone.forEach(([x, y], index) => {
    const px = rect.x + x * rect.width;
    const py = rect.y + y * rect.height;
    if (index === 0) pen.moveTo(px, py);
    else pen.lineTo(px, py);
  });
  if (closed && zone.length >= 3) {
    pen.closePath();
    pen.fillStyle = "rgba(75, 168, 255, .16)";
    pen.fill("evenodd");
  }
  pen.strokeStyle = COLORS.zone;
  pen.lineWidth = lineWidth;
  pen.stroke();
}

export function drawBox(pen, box, rect, color, label) {
  const [x1, y1, x2, y2] = box;
  const bounds = [rect.x + x1 * rect.width, rect.y + y1 * rect.height,
    (x2 - x1) * rect.width, (y2 - y1) * rect.height];
  pen.lineWidth = 3.5;
  pen.strokeStyle = "rgba(0, 0, 0, .55)";
  pen.strokeRect(...bounds);
  pen.lineWidth = 1.8;
  pen.strokeStyle = color;
  pen.strokeRect(...bounds);
  if (!label) return;
  pen.font = "600 11px system-ui, sans-serif";
  const width = pen.measureText(label).width + 9;
  const x = Math.min(Math.max(rect.x, bounds[0]), rect.x + rect.width - width);
  const y = Math.max(rect.y, bounds[1] - 17);
  pen.fillStyle = color;
  pen.fillRect(x, y, width, 16);
  pen.fillStyle = "#19202b";
  pen.fillText(label, x + 4.5, y + 11.5);
}

// tracks: [{box, state, seconds}] from the server tracker.
export function drawTracks(pen, tracks, rect, { labels = true } = {}) {
  for (const track of tracks ?? []) {
    const timing = track.state === "alert" || (track.state === "pending" && track.seconds >= 0.5);
    const label = labels && timing ? track.seconds.toFixed(1) + " s" : "";
    drawBox(pen, track.box, rect, COLORS[track.state] ?? COLORS.outside, label);
  }
}

// Size a canvas to its CSS box at device resolution and return a pen in CSS pixels.
export function prepareCanvas(canvas) {
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const pixelWidth = Math.max(1, Math.round(width * ratio));
  const pixelHeight = Math.max(1, Math.round(height * ratio));
  if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
    canvas.width = pixelWidth;
    canvas.height = pixelHeight;
  }
  const pen = canvas.getContext("2d");
  pen.setTransform(ratio, 0, 0, ratio, 0, 0);
  pen.clearRect(0, 0, width, height);
  return { pen, width, height };
}
