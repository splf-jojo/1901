// Small line icons (24 × 24, drawn with the current text colour) and the shared top bar.

const PATHS = {
  wall: "M3 4h8v7H3zM13 4h8v7h-8zM3 13h8v7H3zM13 13h8v7h-8z",
  review: "M4 5h16v11h-5l-3 3-3-3H4zM8.5 10.5l2.2 2.2 4.8-4.8",
  cameras: "M3 7h12v10H3zM15 10.5l6-3.5v10l-6-3.5",
  analyze: "M12 15V4M7.5 8.5L12 4l4.5 4.5M4 15v5h16v-5",
  bell: "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 20.5a2 2 0 0 0 4 0",
  desktop: "M3 4h18v12H3zM8 20h8M12 16v4",
  panel: "M3 4h18v16H3zM15 4v16",
  expand: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
  download: "M12 4v11M7.5 10.5L12 15l4.5-4.5M4 19h16",
  check: "M5 12.5l4.5 4.5L19 7.5",
  inbox: "M3 13l3-8h12l3 8v6H3zM3 13h5l1.5 2.5h5L16 13h5",
  offline: "M3 7h12v10H3zM15 10.5l6-3.5v10l-6-3.5M3 3l18 18",
  phone: "M8 3h8v18H8zM11 18h2",
  stream: "M4 12a8 8 0 0 1 16 0M7.5 12a4.5 4.5 0 0 1 9 0M12 12v.01",
  clip: "M4 5h16v14H4zM10 9.5v5l4.5-2.5z",
  plus: "M12 5v14M5 12h14",
};

const SVG = "http://www.w3.org/2000/svg";

export function icon(name, size = 16) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", size);
  svg.setAttribute("height", size);
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", "icon");
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", PATHS[name] ?? "");
  svg.append(path);
  return svg;
}

/** Put an icon in front of an element's text, once. */
export function withIcon(target, name, size) {
  if (!target || target.querySelector(":scope > .icon")) return target;
  target.prepend(icon(name, size));
  return target;
}

const NAV = { "/wall": "wall", "/review": "review", "/cameras": "cameras", "/": "analyze" };

export function decorateNav() {
  for (const link of document.querySelectorAll(".tabs a")) {
    withIcon(link, NAV[link.getAttribute("href")]);
  }
}

/** The detector pill in the top bar: short text, the full device name on hover. */
export function showSystem(target, device, load) {
  if (!target) return;
  const busy = Math.round((load ?? 0) * 100);
  const kind = /cpu/i.test(device ?? "") ? "CPU" : "GPU";
  target.textContent = `${kind} · ${busy}% busy`;
  target.title = `Detector: ${device || "unknown"}. Share of time spent on detection over the last few seconds.`;
  target.dataset.state = busy >= 85 ? "busy" : "";
}

decorateNav();
