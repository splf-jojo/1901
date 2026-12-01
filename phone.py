"""Phone cameras: a small HTTPS site on the local network that a phone opens in its browser.

Browsers only give a page the camera over HTTPS, so this listener uses a self-signed
certificate made on first use. It serves nothing but the phone page and two endpoints,
and each request must carry the 6-digit pairing code of a phone camera. The monitor's
console stays on 127.0.0.1.
"""

import datetime
import ipaddress
import logging
import socket
import threading
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from config import MAX_PIXELS

log = logging.getLogger("uvicorn.error")

MAX_FRAME_BYTES = 3 * 1024 * 1024
FAILURE_WINDOW = 60
MAX_FAILURES = 20  # wrong codes per minute, from anyone, before pairing pauses


def local_addresses():
    """IPv4 addresses of this computer that a phone on the same network could reach."""
    found = set()
    default = None
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:  # the address of the default route, without sending anything
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            default = probe.getsockname()[0]
            found.add(default)
    except OSError:
        pass
    usable = [a for a in found if not ipaddress.ip_address(a).is_loopback
              and not ipaddress.ip_address(a).is_link_local]
    # Windows Mobile hotspot (192.168.137.1) first: it is the most reliable route on campus Wi-Fi.
    # Then the address of the network with the internet route; virtual adapters (such as WSL) last.
    return sorted(usable, key=lambda a: (not a.startswith("192.168.137."), a != default, a))


def certificate(folder):
    """Return (cert, key) paths, making a self-signed certificate if needed."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    folder.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = folder / "phone-cert.pem", folder / "phone-key.pem"
    addresses = set(local_addresses()) | {"127.0.0.1"}
    if cert_path.is_file() and key_path.is_file():
        existing = x509.load_pem_x509_certificate(cert_path.read_bytes())
        names = existing.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        covered = {str(ip) for ip in names.get_values_for_type(x509.IPAddress)}
        if addresses <= covered and existing.not_valid_after_utc > datetime.datetime.now(datetime.timezone.utc):
            return cert_path, key_path
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Campus Obstruction Monitor (this computer)")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName(
                [x509.DNSName("localhost")] + [x509.IPAddress(ipaddress.ip_address(a)) for a in sorted(addresses)]),
                critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def phone_app(get_manager, web_root):
    """The phone-facing site. get_manager() returns the CameraManager, or None while starting."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    failures = deque()
    failures_lock = threading.Lock()

    def camera_for(code):
        now = time.monotonic()
        with failures_lock:
            while failures and now - failures[0] > FAILURE_WINDOW:
                failures.popleft()
            if len(failures) >= MAX_FAILURES:
                raise HTTPException(429, "Too many wrong codes. Wait a minute and try again.")
        manager = get_manager()
        if manager is None:
            raise HTTPException(503, "The monitor is still starting")
        camera = manager.phone_camera(code) if isinstance(code, str) and len(code) == 6 else None
        if camera is None:
            with failures_lock:
                failures.append(now)
            raise HTTPException(403, "That code does not match a phone camera. Check it under Cameras.")
        return camera

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/")
    def root():
        return RedirectResponse("/phone")

    @app.get("/phone")
    def page():
        return FileResponse(web_root / "phone.html")

    @app.get("/phone.js")
    def script():
        return FileResponse(web_root / "phone.js", media_type="text/javascript")

    @app.post("/phone/pair")
    async def pair(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = {}
        camera = camera_for(str(body.get("code", "") if isinstance(body, dict) else "").strip())
        settings = camera.settings
        return JSONResponse({"name": settings["name"], "enabled": settings["enabled"],
                             "object": settings.get("object", "motorcycle")})

    @app.post("/phone/frame")
    async def frame(request: Request):
        camera = camera_for(request.headers.get("x-pairing-code", ""))
        data = await request.body()
        if not data or len(data) > MAX_FRAME_BYTES:
            raise HTTPException(413, "Frame too large")
        image = await run_in_threadpool(cv2.imdecode, np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[0] * image.shape[1] > MAX_PIXELS:
            raise HTTPException(422, "Not a usable JPEG frame")
        if not await run_in_threadpool(camera.push_frame, image):
            raise HTTPException(409, "This camera is turned off or no longer a phone camera")
        return Response(status_code=204)

    return app


class PhoneServer:
    """Runs phone_app over HTTPS on all interfaces in a background thread."""

    def __init__(self, get_manager, web_root, data, port):
        self.port = port
        cert, key = certificate(data / "phone-tls")
        config = uvicorn.Config(phone_app(get_manager, web_root), host="0.0.0.0", port=port,
                                ssl_certfile=str(cert), ssl_keyfile=str(key), log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, name="phone-server", daemon=True)

    def start(self):
        self.thread.start()
        for _ in range(50):
            if self.server.started or not self.thread.is_alive():
                break
            time.sleep(0.1)
        if not self.server.started:
            raise RuntimeError(f"The phone server could not listen on port {self.port}")
        log.info("Phone cameras: open https://%s:%d/phone on the phone",
                 (local_addresses() or ["THIS-COMPUTER-IP"])[0], self.port)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=5)

    def info(self):
        return {"port": self.port, "addresses": local_addresses(),
                "urls": [f"https://{a}:{self.port}/phone" for a in local_addresses()]}
