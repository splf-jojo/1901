"""The HLS player keeps playing through a connection that drops and fails requests."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import imageio_ffmpeg  # noqa: E402

from hls import HlsPlayer, Unsupported, _bypass, choose_variant, parse_playlist  # noqa: E402

SEGMENT_SECONDS = 2
WINDOW = 5


class LiveStream:
    """Serves the test clip as a live HLS stream that advances with the clock."""

    def __init__(self, segments, failure_rate=0.0, seed=1):
        self.segments = segments
        self.failure_rate = failure_rate
        self.random = random.Random(seed)
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.connections = 0
        self.failures = 0
        stream = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # keep-alive, like a real HLS server

            def setup(self):
                super().setup()
                with stream.lock:
                    stream.connections += 1

            def log_message(self, *args):
                pass

            def do_GET(self):
                with stream.lock:
                    roll = stream.random.random()
                if roll < stream.failure_rate:
                    with stream.lock:
                        stream.failures += 1
                    mode = int(roll / stream.failure_rate * 3)
                    if mode == 0:  # the connection is cut without an answer
                        self.close_connection = True
                        return
                    if mode == 1:
                        return self.reply(503, b"busy", "text/plain")
                    time.sleep(1.5)  # a slow answer that still arrives
                newest = int((time.monotonic() - stream.started) / SEGMENT_SECONDS) + WINDOW
                if self.path == "/live.m3u8":
                    first = newest - WINDOW + 1
                    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{SEGMENT_SECONDS}",
                             f"#EXT-X-MEDIA-SEQUENCE:{first}"]
                    for sequence in range(first, newest + 1):
                        lines += [f"#EXTINF:{SEGMENT_SECONDS}.0,", f"chunk/{sequence}.ts"]
                    return self.reply(200, ("\n".join(lines) + "\n").encode(), "application/vnd.apple.mpegurl")
                match = re.fullmatch(r"/chunk/(\d+)\.ts", self.path)
                if match and int(match.group(1)) <= newest:
                    data = stream.segments[int(match.group(1)) % len(stream.segments)]
                    return self.reply(200, data, "video/mp2t")
                self.reply(404, b"missing", "text/plain")

            def reply(self, status, body, kind):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/live.m3u8"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def play(url, seconds):
    stop = threading.Event()
    times = []
    player = HlsPlayer(url, lambda frame, at: times.append(at), stop)
    threading.Timer(seconds, stop.set).start()
    started = time.monotonic()
    delivered = player.run()
    return player, times, started, delivered


class Player(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-y", "-i",
                        str(ROOT / "data" / "street_demo.mp4"), "-t", "12", "-an", "-c:v", "libx264",
                        "-preset", "veryfast", "-g", "50", "-keyint_min", "50", "-sc_threshold", "0",
                        "-f", "hls", "-hls_time", str(SEGMENT_SECONDS), "-hls_playlist_type", "vod",
                        "-hls_segment_filename", str(cls.folder / "seg%d.ts"), str(cls.folder / "clip.m3u8")],
                       check=True)
        cls.segments = [path.read_bytes() for path in sorted(cls.folder.glob("seg*.ts"),
                                                             key=lambda p: int(p.stem[3:]))]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def test_clean_stream_uses_one_connection(self):
        stream = LiveStream(self.segments)
        try:
            player, times, started, delivered = play(stream.url, 8)
        finally:
            stream.close()
        self.assertTrue(delivered)
        self.assertEqual(stream.connections, 1, "chunks should reuse one kept-alive connection")
        self.assertEqual(player.http.opened, 1)
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertLess(max(gaps), 0.3)
        self.assertGreater(len(times), 25 * 5)  # real time after the first second or two

    def test_flaky_connection_keeps_playing(self):
        stream = LiveStream(self.segments, failure_rate=0.3, seed=7)
        try:
            player, times, started, delivered = play(stream.url, 20)
        finally:
            stream.close()
        self.assertTrue(delivered)
        self.assertGreater(stream.failures, 5, "the test server should have failed some requests")
        playing = [t for t in times if t - times[0] > 0]
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertLess(max(gaps), 2.5, f"playback froze for {max(gaps):.1f} s")
        span = times[-1] - times[0]
        self.assertGreater(len(playing) / span, 25 * 0.8, "playback fell well below real time")
        self.assertGreater(player.network_status()["retries_1m"], 0)

    def test_missing_stream_is_reported_at_once(self):
        stream = LiveStream(self.segments)
        stop = threading.Event()
        player = HlsPlayer(stream.url.replace("live.m3u8", "gone.m3u8"), lambda *a: None, stop)
        timer = threading.Timer(20, stop.set)
        timer.start()
        started = time.monotonic()
        try:
            self.assertFalse(player.run())
        finally:
            timer.cancel()
            stream.close()
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(str(player.fatal), "Stream not found (HTTP 404)")

    def test_unreachable_stream_reports_no_frames(self):
        stop = threading.Event()
        player = HlsPlayer("http://127.0.0.1:9/none.m3u8", lambda *a: None, stop)
        threading.Timer(4, stop.set).start()
        self.assertFalse(player.run())


class Playlists(unittest.TestCase):
    def test_master_playlist_picks_a_variant(self):
        kind, variants = parse_playlist(
            "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nlow.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=2400000\nhigh.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=9000000\nhuge.m3u8\n",
            "https://cam.example/x/playlist.m3u8")
        self.assertEqual(kind, "master")
        self.assertEqual(choose_variant(variants), "https://cam.example/x/high.m3u8")

    def test_media_playlist_numbers_segments(self):
        kind, playlist = parse_playlist(
            "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:120\n"
            "#EXTINF:4.0,\na.ts\n#EXTINF:3.5,\nb.ts\n", "https://cam.example/live/chunks.m3u8")
        self.assertEqual(kind, "media")
        self.assertEqual(playlist["segments"][1], (121, 3.5, "https://cam.example/live/b.ts"))

    def test_encrypted_and_fmp4_streams_are_left_to_ffmpeg(self):
        for line in ('#EXT-X-KEY:METHOD=AES-128,URI="k"', '#EXT-X-MAP:URI="init.mp4"'):
            with self.subTest(line), self.assertRaises(Unsupported):
                parse_playlist(f"#EXTM3U\n{line}\n#EXTINF:2,\na.ts\n", "https://cam.example/p.m3u8")

    def test_local_hosts_skip_the_proxy(self):
        import os
        saved = os.environ.get("no_proxy")
        os.environ["no_proxy"] = "localhost,127.0.0.1,.campus.example"
        try:
            self.assertTrue(_bypass("127.0.0.1"))
            self.assertTrue(_bypass("cam1.campus.example"))
            self.assertFalse(_bypass("wzmedia.dot.ca.gov"))
        finally:
            if saved is None:
                os.environ.pop("no_proxy", None)
            else:
                os.environ["no_proxy"] = saved


if __name__ == "__main__":
    unittest.main()
