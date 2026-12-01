"""Keep the local server reachable only from pages it served itself.

The app binds to 127.0.0.1, but a browser will still send requests there on behalf of
any website. Two checks close that gap:

* Host must name this machine, which defeats DNS rebinding (an attacker's domain that
  resolves to 127.0.0.1 would send its own name as Host).
* Requests that change state, and every WebSocket, must come from this app's own origin,
  which defeats cross-site form posts.
"""

from urllib.parse import urlsplit

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _header(scope, name):
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return None


def _hostname(netloc):
    try:
        return urlsplit("//" + netloc).hostname
    except ValueError:
        return None


def request_allowed(scope):
    host = _header(scope, b"host")
    if not host or _hostname(host) not in LOCAL_HOSTS:
        return False
    origin = _header(scope, b"origin")
    needs_origin = scope["type"] == "websocket" or scope.get("method", "GET") not in SAFE_METHODS
    if origin is None:
        # Browsers always send Origin on cross-site POSTs and WebSockets, so a missing
        # header means a non-browser client on this machine (curl, the test suite).
        return True
    if not needs_origin:
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return parts.scheme == "http" and parts.netloc == host and parts.hostname in LOCAL_HOSTS


class LocalOnly:
    """ASGI wrapper that rejects requests failing request_allowed."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and not request_allowed(scope):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            body = b"Forbidden"
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"text/plain"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
