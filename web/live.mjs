// One reconnecting connection to /ws/live, shared by the wall, review and camera pages.
// Binary frames: [kind][id length][camera id][JPEG]; kind 0 = preview, 1 = focus size, 2 = no picture.

const decoder = new TextDecoder();

export function connectLive({ frames = true, onState, onEvents, onFrame, onConnection } = {}) {
  let socket = null;
  let retry = 500;
  let closed = false;
  let focus = null;

  function send(message) {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
  }

  function open() {
    const url = new URL("/ws/live", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    url.searchParams.set("frames", String(frames));
    socket = new WebSocket(url);
    socket.binaryType = "arraybuffer";
    socket.addEventListener("open", () => {
      retry = 500;
      onConnection?.(true);
      if (focus) send({ focus });
    });
    socket.addEventListener("message", ({ data }) => {
      if (typeof data === "string") {
        const message = JSON.parse(data);
        if (message.type === "state") onState?.(message);
        else if (message.type === "events") onEvents?.(message);
        return;
      }
      const bytes = new Uint8Array(data);
      const length = bytes[1];
      const id = decoder.decode(bytes.subarray(2, 2 + length));
      const image = bytes[0] === 2 ? null : new Blob([bytes.subarray(2 + length)], { type: "image/jpeg" });
      onFrame?.(id, image, bytes[0] === 1);
    });
    socket.addEventListener("close", () => {
      onConnection?.(false);
      if (closed) return;
      window.setTimeout(open, retry);
      retry = Math.min(retry * 2, 8000);
    });
  }

  open();
  return {
    setFocus(id) {
      focus = id;
      send({ focus: id });
    },
    close() {
      closed = true;
      socket?.close();
    },
  };
}

// Shared formatting helpers.
export function clockTime(seconds) {
  return new Date(seconds * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function dayAndTime(seconds) {
  const date = new Date(seconds * 1000);
  const today = new Date();
  const sameDay = date.toDateString() === today.toDateString();
  const day = sameDay ? "Today" : date.toLocaleDateString([], { day: "numeric", month: "short" });
  return day + " " + clockTime(seconds);
}

export function ago(seconds) {
  const elapsed = Math.max(0, Date.now() / 1000 - seconds);
  if (elapsed < 45) return "just now";
  if (elapsed < 3600) return Math.round(elapsed / 60) + " min ago";
  if (elapsed < 86400) return Math.round(elapsed / 3600) + " h ago";
  return Math.round(elapsed / 86400) + " d ago";
}

export function percent(value) {
  return Math.round(value * 100) + "%";
}

export async function api(path, options = {}) {
  const init = { ...options };
  if (options.json !== undefined) {
    init.method ??= "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(options.json);
    delete init.json;
  }
  const response = await fetch(path, init);
  if (!response.ok) {
    let detail = response.statusText;
    try {
      detail = (await response.json()).detail ?? detail;
    } catch { /* not JSON */ }
    throw new Error(typeof detail === "string" ? detail : "Request failed");
  }
  return response.status === 204 ? null : response;
}

export function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// Keep the "Review" tab badge in the top bar current on every page.
export function showPending(count) {
  const badge = document.querySelector("#nav-pending");
  if (!badge) return;
  badge.textContent = count > 99 ? "99+" : String(count);
  badge.hidden = !count;
}
