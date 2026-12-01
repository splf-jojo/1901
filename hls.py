"""A forgiving HLS player for internet cameras.

FFmpeg's own HLS reader opens a new connection for every few-second chunk and gives up on
the first failure, so one dropped connection freezes the camera and restarts the stream.
This player downloads the stream itself instead:

- one kept-alive connection per server, through the same proxy as the rest of the monitor
  (http_proxy / no_proxy), reopened quietly when it drops;
- each chunk is retried (0.5, 1, 2 s apart) and skipped only if every try fails;
- a few seconds of video are buffered before playback, so short outages do not show;
- chunks are decoded one at a time and played back at their own timestamps;
- after a long outage it jumps back to the live edge instead of playing stale video.

Encrypted streams and fragmented-MP4 streams raise Unsupported; the caller then falls back
to FFmpeg's reader.
"""

from collections import deque
import http.client
import math
import os
import ssl
import tempfile
import threading
import time
from urllib.parse import urljoin, urlsplit

import cv2

USER_AGENT = "campus-obstruction-monitor/1.0"
TRY_DELAYS = (0.5, 1.0, 2.0)  # waits between tries; the last one repeats
REQUEST_TIMEOUT = 8.0
PLAYLIST_TIMEOUT = 15.0  # some servers take ~10 s to answer "not found" for a camera that is down
START_SECONDS = 4.0  # video buffered before playback starts or resumes (and at least 2 chunks,
                     # so the next chunk is already here when the current one ends)
MIN_RETRY_SECONDS = 6.0  # a chunk is retried for this long, or 3/4 of its own length if longer
MAX_QUEUED_SECONDS = 24.0  # beyond this (or 3 chunks) old chunks are dropped to catch up
GIVE_UP_SECONDS = 45.0  # no playlist and no video for this long: report the camera offline
STATS_WINDOW = 60.0


class Unsupported(Exception):
    """A stream this player does not handle (encryption, fMP4 chunks)."""


class HttpStatus(http.client.HTTPException):
    def __init__(self, status, url):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.url = url


def describe_error(exc):
    """A short reason a person can act on."""
    if isinstance(exc, HttpStatus):
        return {404: "Stream not found (HTTP 404)", 403: "Access refused (HTTP 403)",
                410: "Stream removed (HTTP 410)"}.get(exc.status, f"The server answered HTTP {exc.status}")
    if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
        return "The server did not answer in time"
    if isinstance(exc, ssl.SSLError):
        return "Secure connection failed"
    if isinstance(exc, OSError):
        return "Cannot connect to the server"
    return str(exc) or exc.__class__.__name__


def is_hls(url):
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and parts.path.lower().endswith(".m3u8")


# ---------------------------------------------------------------- HTTP with kept-alive connections


def _bypass(host):
    for entry in os.environ.get("no_proxy", os.environ.get("NO_PROXY", "")).split(","):
        entry = entry.strip().lower().lstrip(".")
        if entry == "*" or (entry and (host == entry or host.endswith("." + entry))):
            return True
    return False


def _proxy_for(scheme, host):
    if _bypass(host.lower()):
        return None
    raw = (os.environ.get(f"{scheme}_proxy") or os.environ.get(f"{scheme.upper()}_PROXY")
           or os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY"))
    if not raw:
        return None
    parts = urlsplit(raw if "://" in raw else "http://" + raw)
    if parts.scheme != "http" or not parts.hostname:
        return None  # only plain HTTP proxies (CONNECT) are supported
    return parts.hostname, parts.port or 8080


class Http:
    """GET over one kept-alive connection per server."""

    def __init__(self):
        self.connections = {}
        self.context = ssl.create_default_context()
        self.opened = 0  # connections made, for tests and diagnostics

    def close(self):
        for connection in self.connections.values():
            connection.close()
        self.connections.clear()

    def _connection(self, scheme, host, port, timeout):
        key = (scheme, host, port)
        connection = self.connections.get(key)
        if connection is not None:
            return connection, True
        proxy = _proxy_for(scheme, host)
        if scheme == "https":
            if proxy:
                connection = http.client.HTTPSConnection(*proxy, timeout=timeout, context=self.context)
                connection.set_tunnel(host, port)
            else:
                connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=self.context)
        else:
            connection = http.client.HTTPConnection(*(proxy or (host, port)), timeout=timeout)
        connection.via_proxy = bool(proxy)
        self.connections[key] = connection
        self.opened += 1
        return connection, False

    def _drop(self, key):
        connection = self.connections.pop(key, None)
        if connection is not None:
            connection.close()

    def get(self, url, timeout=REQUEST_TIMEOUT):
        """Return (body, final_url). Raises OSError or http.client.HTTPException."""
        for _ in range(4):  # follows up to 3 redirects
            parts = urlsplit(url)
            scheme = parts.scheme.lower()
            port = parts.port or (443 if scheme == "https" else 80)
            key = (scheme, parts.hostname, port)
            for attempt in range(2):
                connection, reused = self._connection(scheme, parts.hostname, port, timeout)
                if connection.sock is not None:
                    connection.sock.settimeout(timeout)
                target = url if (scheme == "http" and connection.via_proxy) else (
                    (parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
                try:
                    connection.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
                    response = connection.getresponse()
                    body = response.read()
                except (OSError, http.client.HTTPException):
                    self._drop(key)
                    if reused and attempt == 0:
                        continue  # the server had closed the idle connection; try a fresh one
                    raise
                if response.will_close:
                    self._drop(key)
                break
            if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                url = urljoin(url, response.getheader("Location"))
                continue
            if response.status != 200:
                raise HttpStatus(response.status, url)
            return body, url
        raise http.client.HTTPException("Too many redirects")


# ---------------------------------------------------------------- playlists


def parse_playlist(text, base_url):
    """Return ('master', [(bandwidth, url)]) or ('media', {target, sequence, segments, ended})."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not lines[0].startswith("#EXTM3U"):
        raise ValueError("Not an HLS playlist")
    if any(line.startswith("#EXT-X-STREAM-INF") for line in lines):
        variants = []
        for index, line in enumerate(lines):
            if line.startswith("#EXT-X-STREAM-INF"):
                bandwidth = 0
                for field in line.split(":", 1)[1].split(","):
                    if field.startswith("BANDWIDTH="):
                        bandwidth = int(field.split("=", 1)[1] or 0)
                uri = next((later for later in lines[index + 1:] if not later.startswith("#")), None)
                if uri:
                    variants.append((bandwidth, urljoin(base_url, uri)))
        return "master", variants
    target, sequence, ended, duration = 6.0, 0, False, None
    segments = []
    for line in lines:
        if line.startswith("#EXT-X-TARGETDURATION:"):
            target = float(line.split(":", 1)[1])
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            sequence = int(line.split(":", 1)[1])
        elif line.startswith("#EXT-X-KEY:") and "METHOD=NONE" not in line:
            raise Unsupported("Encrypted HLS stream")
        elif line.startswith("#EXT-X-MAP:"):
            raise Unsupported("Fragmented MP4 HLS stream")
        elif line.startswith("#EXT-X-ENDLIST"):
            ended = True
        elif line.startswith("#EXTINF:"):
            duration = float(line.split(":", 1)[1].split(",", 1)[0] or target)
        elif not line.startswith("#"):
            segments.append((sequence + len(segments), duration or target, urljoin(base_url, line)))
            duration = None
    return "media", {"target": target, "segments": segments, "ended": ended}


def choose_variant(variants, limit=3_000_000):
    """The best quality at or under `limit` bits per second, else the lightest."""
    fitting = [v for v in variants if v[0] <= limit]
    return (max(fitting) if fitting else min(variants))[1]


# ---------------------------------------------------------------- player


class HlsPlayer:
    def __init__(self, url, on_frame, stop_event):
        self.url = url
        self.on_frame = on_frame
        self.stop_event = stop_event
        self.http = Http()
        self.queue = deque()  # (sequence, duration, bytes)
        self.ready = threading.Condition()
        self.state = "buffering"
        self.fatal = None
        self.retries = deque()
        self.skipped = deque()
        self.last_progress = time.monotonic()
        self.delivered = False
        self.halted = False  # set when playback ends, so the downloader stops too
        self.last_error = None  # (time, exception) of the latest failed request

    def _stopped(self):
        return self.halted or self.stop_event.is_set()

    # -- statistics

    def _note(self, log):
        now = time.monotonic()
        log.append(now)
        while log and now - log[0] > STATS_WINDOW:
            log.popleft()

    def network_status(self):
        now = time.monotonic()
        for log in (self.retries, self.skipped):
            while log and now - log[0] > STATS_WINDOW:
                log.popleft()
        with self.ready:
            buffered = sum(item[1] for item in self.queue)
        recent = self.last_error and now - self.last_error[0] < 15
        return {"state": self.state, "buffer_s": round(buffered, 1), "retries_1m": len(self.retries),
                "error": describe_error(self.last_error[1]) if recent else None,
                "skipped_1m": len(self.skipped),
                "unstable": bool(self.skipped) or len(self.retries) >= 3}

    # -- download side

    def _fetch(self, url, attempts=None, patience=MIN_RETRY_SECONDS, timeout=REQUEST_TIMEOUT):
        """Try until it works, `attempts` tries are used, or `patience` seconds have passed."""
        deadline = time.monotonic() + patience
        attempt = 0
        while True:
            if attempt:
                if (attempts and attempt >= attempts) or time.monotonic() >= deadline:
                    return None
                self._note(self.retries)
                if self.stop_event.wait(TRY_DELAYS[min(attempt - 1, len(TRY_DELAYS) - 1)]) or self.halted:
                    return None
            attempt += 1
            try:
                return self.http.get(url, timeout)
            except (OSError, http.client.HTTPException, ValueError) as exc:
                self.last_error = (time.monotonic(), exc)
                continue

    def _chunks_to_start(self, duration):
        return max(2, math.ceil(START_SECONDS / max(duration, 0.1)))

    def _enqueue(self, item):
        with self.ready:
            self.queue.append(item)
            # After a long outage the backlog is stale: keep only enough to restart smoothly.
            limit = max(MAX_QUEUED_SECONDS, 3 * item[1])
            while (sum(entry[1] for entry in self.queue) > limit
                   and len(self.queue) > self._chunks_to_start(item[1])):
                self.queue.popleft()
                self._note(self.skipped)
            self.ready.notify_all()

    def _download(self):
        media_url = self.url
        next_sequence = None
        try:
            while not self._stopped():
                fetched = self._fetch(media_url, attempts=2, patience=2 * PLAYLIST_TIMEOUT, timeout=PLAYLIST_TIMEOUT)
                error = self.last_error[1] if self.last_error else None
                if fetched is None and isinstance(error, HttpStatus) and error.status in (403, 404, 410):
                    if not self.delivered:  # the address is wrong or the camera is gone
                        self.fatal = ConnectionError(describe_error(error))
                        return
                if fetched is None:
                    if time.monotonic() - self.last_progress > GIVE_UP_SECONDS:
                        self.fatal = ConnectionError(describe_error(error) if error else "The stream stopped answering")
                        return
                    self.stop_event.wait(2)
                    continue
                body, final_url = fetched
                kind, playlist = parse_playlist(body.decode("utf-8", "replace"), final_url)
                if kind == "master":
                    if not playlist:
                        raise ValueError("The playlist lists no streams")
                    media_url = choose_variant(playlist)
                    continue
                segments, target = playlist["segments"], playlist["target"]
                if segments:
                    first, last = segments[0][0], segments[-1][0]
                    if next_sequence is None or next_sequence > last + 1:  # first look, or the stream restarted
                        # Start as close to live as the start buffer allows.
                        next_sequence = max(first, last + 1 - self._chunks_to_start(target))
                    if next_sequence < first:  # chunks fell off the playlist while we were away
                        for _ in range(first - next_sequence):
                            self._note(self.skipped)
                        next_sequence = first
                fresh = [s for s in segments if s[0] >= (next_sequence or 0)]
                for sequence, duration, url in fresh:
                    if self._stopped():
                        return
                    got = self._fetch(url, patience=max(MIN_RETRY_SECONDS, 0.75 * duration))
                    if got is None:
                        self._note(self.skipped)
                    else:
                        self.last_progress = time.monotonic()
                        self._enqueue((sequence, duration, got[0]))
                    next_sequence = sequence + 1
                if playlist["ended"] and not fresh:
                    next_sequence = None  # a finished recording: play it again from the start
                self.stop_event.wait(max(1.0, target / 2) if not fresh else 0.2)
        except Unsupported as exc:
            self.fatal = exc
        except Exception as exc:  # parsing or unexpected errors end this attempt
            self.fatal = exc
        finally:
            with self.ready:
                self.ready.notify_all()

    # -- playback side

    def _next_chunk(self):
        with self.ready:
            if not self.queue:
                self.state = "buffering"
            while not self.stop_event.is_set() and self.fatal is None:
                buffered = sum(entry[1] for entry in self.queue)
                ready = ((buffered >= START_SECONDS and len(self.queue) >= 2) or len(self.queue) >= 3
                         if self.state == "buffering" else self.queue)
                if self.queue and ready:
                    self.state = "playing"
                    return self.queue.popleft()
                self.ready.wait(0.5)
            return self.queue.popleft() if self.queue else None

    def run(self):
        """Play until stopped. Returns True if any frame was delivered. Raises Unsupported."""
        downloader = threading.Thread(target=self._download, name="hls-download", daemon=True)
        downloader.start()
        handle, path = tempfile.mkstemp(suffix=".ts", prefix="camera-")
        os.close(handle)
        clock = None
        try:
            while not self.stop_event.is_set():
                chunk = self._next_chunk()
                if chunk is None:
                    break
                with open(path, "wb") as file:
                    file.write(chunk[2])
                capture = cv2.VideoCapture(path, cv2.CAP_FFMPEG)
                try:
                    fps = capture.get(cv2.CAP_PROP_FPS)
                    step = 1 / fps if math.isfinite(fps) and 1 <= fps <= 60 else 1 / 25
                    while not self.stop_event.is_set():
                        ok, frame = capture.read()
                        if not ok:
                            break
                        clock = time.monotonic() if clock is None else clock + step
                        delay = clock - time.monotonic()
                        if delay > 0:
                            self.stop_event.wait(min(delay, 1))
                        elif delay < -0.5:  # waited for a chunk; carry on from now
                            clock = time.monotonic()
                        self.delivered = True
                        self.last_progress = time.monotonic()
                        self.on_frame(frame, time.monotonic())
                finally:
                    capture.release()
            if isinstance(self.fatal, Unsupported) and not self.delivered:
                raise self.fatal
            return self.delivered
        finally:
            self.halted = True
            with self.ready:
                self.ready.notify_all()
            downloader.join(timeout=REQUEST_TIMEOUT + 1)
            self.http.close()
            try:
                os.remove(path)
            except OSError:
                pass


def first_frame(url, timeout=20):
    """One decoded frame from an HLS stream, for 'Test connection'. Raises ValueError."""
    stop = threading.Event()
    result = {}

    def keep(frame, _time):
        result.setdefault("frame", frame)
        stop.set()

    player = HlsPlayer(url, keep, stop)
    timer = threading.Timer(timeout, stop.set)
    timer.start()
    try:
        player.run()
    finally:
        timer.cancel()
        stop.set()
    if "frame" not in result:
        raise ValueError(f"No picture from this stream{': ' + str(player.fatal) if player.fatal else ''}")
    return result["frame"]
