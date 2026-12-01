"""HTTP and WebSocket routes for the camera wall, review queue and camera setup."""

import asyncio
import json
import time

from fastapi import APIRouter, Body, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response

from cameras import FOCUS_SIDE, MAX_CAMERAS, fit, jpeg, normalize_camera, probe_source
from events import REVIEW_STATES, EventStore

LIVE_INTERVAL = 0.2


def _no_cache(path):
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


def wall_routes(web_root):
    router = APIRouter()

    for page in ("wall", "review", "cameras"):
        def serve(page=page):
            return _no_cache(web_root / f"{page}.html")
        router.add_api_route(f"/{page}", serve, methods=["GET"], include_in_schema=False)

    def manager(request):
        cameras = request.app.state.cameras
        if cameras is None:
            raise HTTPException(503, "Live cameras are turned off for this server")
        return cameras

    def camera_or_404(request, camera_id):
        camera = manager(request).get(camera_id)
        if camera is None:
            raise HTTPException(404, "Camera not found")
        return camera

    # ---------------------------------------------------------------- cameras

    @router.get("/api/cameras")
    def list_cameras(request: Request):
        cameras = manager(request)
        return {"cameras": cameras.statuses(),
                "clips": [{"file": f, "name": n} for f, n in cameras.clips.items()],
                "retention_days": cameras.retention_days, "max_cameras": MAX_CAMERAS,
                "device": request.app.state.device_name,
                "phone": (request.app.state.phone.info() if getattr(request.app.state, "phone", None) else None),
                "load": round(cameras.load_fraction(), 3)}

    @router.post("/api/cameras")
    def add_camera(request: Request, payload: dict = Body(...)):
        try:
            return manager(request).add(payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.put("/api/cameras/{camera_id}")
    def update_camera(request: Request, camera_id: str, payload: dict = Body(...)):
        try:
            return manager(request).update(camera_id, payload)
        except KeyError as exc:
            raise HTTPException(404, "Camera not found") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.delete("/api/cameras/{camera_id}", status_code=204)
    def delete_camera(request: Request, camera_id: str):
        try:
            manager(request).remove(camera_id)
        except KeyError as exc:
            raise HTTPException(404, "Camera not found") from exc

    @router.post("/api/cameras/probe")
    def probe(request: Request, payload: dict = Body(...)):
        cameras = manager(request)
        previous = cameras.get(payload.get("id") or "")
        try:
            settings = normalize_camera({"name": "probe", "source": payload.get("source")},
                                        cameras.clips, previous.settings if previous else None)
            image, width, height = probe_source(settings["source"], cameras.clips, cameras.data)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(image, media_type="image/jpeg",
                        headers={"X-Frame-Width": str(width), "X-Frame-Height": str(height),
                                 "Cache-Control": "no-store"})

    @router.get("/api/cameras/{camera_id}/still.jpg")
    def still(request: Request, camera_id: str):
        camera = camera_or_404(request, camera_id)
        with camera.lock:
            latest = camera.latest
        if latest is None:
            raise HTTPException(404, "No picture from this camera yet")
        return Response(jpeg(fit(latest[0], FOCUS_SIDE), 85), media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})

    @router.put("/api/settings")
    def settings(request: Request, payload: dict = Body(...)):
        try:
            manager(request).set_retention(payload.get("retention_days"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"retention_days": manager(request).retention_days}

    # ---------------------------------------------------------------- events

    def store(request):
        return request.app.state.events

    def filters(camera, state, since):
        if state and state not in REVIEW_STATES:
            raise HTTPException(400, "Unknown review state")
        return {"camera_id": camera or None, "state": state or None, "since": since}

    @router.get("/api/events")
    def list_events(request: Request, camera: str = "", state: str = "",
                    since: float | None = None, limit: int = Query(300, ge=1, le=2000)):
        events = store(request)
        return {"events": events.query(**filters(camera, state, since), limit=limit),
                "counts": events.counts(), "revision": events.revision}

    @router.get("/api/events/export")
    def export_events(request: Request, format: str = Query("csv", pattern="^(csv|json)$"),
                      camera: str = "", state: str = "", since: float | None = None):
        rows = store(request).query(**filters(camera, state, since), limit=1_000_000)
        stamp = time.strftime("%Y%m%d-%H%M")
        return Response(EventStore.export(rows, format),
                        media_type="text/csv; charset=utf-8" if format == "csv" else "application/json",
                        headers={"Content-Disposition": f'attachment; filename="campus-events-{stamp}.{format}"'})

    def event_or_404(request, event_id):
        event = store(request).get(event_id)
        if event is None:
            raise HTTPException(404, "Event not found")
        return event

    @router.get("/api/events/{event_id}")
    def get_event(request: Request, event_id: str):
        return event_or_404(request, event_id)

    @router.patch("/api/events/{event_id}")
    def review_event(request: Request, event_id: str, payload: dict = Body(...)):
        event_or_404(request, event_id)
        state, note = payload.get("state"), payload.get("note")
        if note is not None and not isinstance(note, str):
            raise HTTPException(400, "The note must be text")
        try:
            return store(request).review(event_id, state, note)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.delete("/api/events/{event_id}", status_code=204)
    def delete_event(request: Request, event_id: str):
        if not store(request).delete(event_id):
            raise HTTPException(404, "Event not found")

    def evidence(request, event_id, name, flag, media_type):
        event = event_or_404(request, event_id)
        path = store(request).folder(event["id"]) / name
        if not event[flag] or not path.is_file():
            raise HTTPException(404, "Evidence not available")
        return FileResponse(path, media_type=media_type,
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @router.get("/api/events/{event_id}/snapshot.jpg")
    def snapshot(request: Request, event_id: str):
        return evidence(request, event_id, "snapshot.jpg", "has_snapshot", "image/jpeg")

    @router.get("/api/events/{event_id}/thumb.jpg")
    def thumb(request: Request, event_id: str):
        event = event_or_404(request, event_id)
        folder = store(request).folder(event["id"])
        name = "thumb.jpg" if (folder / "thumb.jpg").is_file() else "snapshot.jpg"
        return evidence(request, event_id, name, "has_snapshot", "image/jpeg")

    @router.get("/api/events/{event_id}/clip.mp4")
    def clip(request: Request, event_id: str):
        return evidence(request, event_id, "clip.mp4", "has_clip", "video/mp4")

    # ---------------------------------------------------------------- live updates

    @router.websocket("/ws/live")
    async def live(socket: WebSocket, frames: bool = True):
        await socket.accept()
        cameras, events = socket.app.state.cameras, socket.app.state.events
        if cameras is None:
            await socket.close(code=1013)
            return
        focus = {"camera": None}

        def set_focus(camera_id):
            old = focus["camera"]
            new = cameras.get(camera_id) if isinstance(camera_id, str) else None
            if new is old:
                return
            if old is not None:
                with old.lock:
                    old.focus_viewers -= 1
                    if old.focus_viewers <= 0:
                        old.focus_viewers, old.focus_preview = 0, (old.focus_preview[0] + 1, None)
            if new is not None:
                with new.lock:
                    new.focus_viewers += 1
            focus["camera"] = new

        async def receive():
            while True:
                message = await socket.receive_text()
                try:
                    data = json.loads(message)
                except ValueError:
                    continue
                if isinstance(data, dict) and "focus" in data:
                    set_focus(data["focus"])

        reader = asyncio.create_task(receive())
        sent, last_state, last_revision = {}, None, None
        try:
            while not reader.done():
                state = json.dumps({"type": "state", "cameras": cameras.statuses(),
                                    "load": round(cameras.load_fraction(), 3),
                                    "config_revision": cameras.revision})
                if state != last_state:
                    await socket.send_text(state)
                    last_state = state
                if events.revision != last_revision:
                    last_revision = events.revision
                    await socket.send_text(json.dumps({
                        "type": "events", "revision": last_revision, "counts": events.counts(),
                        "latest": events.query(limit=12)}))
                if frames:
                    for status in json.loads(state)["cameras"]:
                        camera = cameras.get(status["id"])
                        if camera is None:
                            continue
                        with camera.lock:
                            hi = camera is focus["camera"] and camera.focus_preview[1] is not None
                            sequence, data = camera.focus_preview if hi else camera.preview
                        key = (hi, sequence)
                        if sent.get(camera.id) == key:
                            continue
                        sent[camera.id] = key
                        name = camera.id.encode()
                        if data is None:
                            await socket.send_bytes(bytes([2, len(name)]) + name)
                        else:
                            await socket.send_bytes(bytes([1 if hi else 0, len(name)]) + name + data)
                await asyncio.sleep(LIVE_INTERVAL)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            reader.cancel()
            set_focus(None)

    return router
