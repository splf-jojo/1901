"""The localhost guard must block DNS rebinding and cross-site writes."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from security import request_allowed  # noqa: E402


def scope(method="GET", host="127.0.0.1:7860", origin=None, kind="http"):
    headers = [(b"host", host.encode())] if host else []
    if origin:
        headers.append((b"origin", origin.encode()))
    return {"type": kind, "method": method, "headers": headers}


class LocalOnlyRules(unittest.TestCase):
    def test_own_pages_and_tools_pass(self):
        self.assertTrue(request_allowed(scope()))
        self.assertTrue(request_allowed(scope("POST", origin="http://127.0.0.1:7860")))
        self.assertTrue(request_allowed(scope("POST", host="localhost:7861", origin="http://localhost:7861")))
        self.assertTrue(request_allowed(scope("POST")))  # curl or the test suite
        self.assertTrue(request_allowed(scope(kind="websocket", origin="http://127.0.0.1:7860")))

    def test_dns_rebinding_blocked(self):
        self.assertFalse(request_allowed(scope(host="evil.example:7860")))
        self.assertFalse(request_allowed(scope(host="")))

    def test_cross_site_writes_and_sockets_blocked(self):
        self.assertFalse(request_allowed(scope("POST", origin="https://evil.example")))
        self.assertFalse(request_allowed(scope("POST", origin="null")))
        self.assertFalse(request_allowed(scope("PATCH", origin="http://127.0.0.1:9999")))
        self.assertFalse(request_allowed(scope(kind="websocket", origin="http://evil.example")))


if __name__ == "__main__":
    unittest.main()
