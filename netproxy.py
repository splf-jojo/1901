"""Use the proxy set in Windows (the one browsers use) for internet camera streams.

The video decoder (FFmpeg inside OpenCV) ignores the Windows proxy setting but reads the
http_proxy and no_proxy environment variables, for HTTP and HTTPS streams (HLS) alike.
RTSP never goes through it. Call apply_system_proxy() before the first stream is opened.
"""

import logging
import os
import sys

log = logging.getLogger("uvicorn.error")

ALWAYS_DIRECT = ["localhost", "127.0.0.1", "::1"]


def windows_proxy():
    """Return ("host:port", [direct hosts]) from the user's Windows settings, or None."""
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            server = winreg.QueryValueEx(key, "ProxyServer")[0]
            try:
                override = winreg.QueryValueEx(key, "ProxyOverride")[0]
            except OSError:
                override = ""
    except OSError:
        return None
    if not enabled or not server:
        return None
    if "=" in server:  # per-protocol form: "http=host:port;https=host:port;socks=host:port"
        parts = dict(item.split("=", 1) for item in server.split(";") if "=" in item)
        server = parts.get("https") or parts.get("http")
        if not server:
            return None
    server = server.strip().removeprefix("http://").removeprefix("https://")
    # FFmpeg matches no_proxy by exact host or domain suffix, so only plain entries carry over.
    direct = [entry.strip().removeprefix("*.") for entry in override.split(";")
              if entry.strip() and entry.strip() != "<local>" and "*" not in entry.strip().removeprefix("*.")]
    return server, direct


def apply_system_proxy():
    """Point http_proxy at the Windows proxy unless the environment already sets one."""
    if os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY"):
        return os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")
    found = windows_proxy()
    if not found:
        return None
    server, direct = found
    url = "http://" + server
    os.environ["http_proxy"] = os.environ["https_proxy"] = url
    existing = [h for h in os.environ.get("no_proxy", "").split(",") if h]
    os.environ["no_proxy"] = ",".join(dict.fromkeys(ALWAYS_DIRECT + direct + existing))
    log.info("Internet streams use the Windows proxy %s", server)
    return url
