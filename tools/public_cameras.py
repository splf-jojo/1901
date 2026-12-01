"""Add live Caltrans (California Department of Transportation) traffic cameras to the wall.

Caltrans publishes its camera list as open data. Some cameras have a live HLS video
stream; this tool finds those, checks each one opens, and adds it through the running
monitor's own API, so it appears on the wall like any other camera.

The Caltrans servers are in the United States. If this network reaches them only
through a proxy, the proxy set in Windows is used, as the monitor does.

    python tools/public_cameras.py --list --district 7
    python tools/public_cameras.py --add 3 --district 7 --server http://127.0.0.1:7860
"""

import argparse
import json
import sys
import urllib.error
import urllib.request

FEED = "https://cwwp2.dot.ca.gov/data/d{n}/cctv/cctvStatusD{n:02d}.json"
DISTRICTS = {1: "Eureka", 2: "Redding", 3: "Sacramento", 4: "San Francisco Bay Area", 5: "San Luis Obispo",
             6: "Fresno", 7: "Los Angeles", 8: "San Bernardino", 9: "Bishop", 10: "Stockton",
             11: "San Diego", 12: "Orange County"}


def fetch_json(url, timeout=30):
    request = urllib.request.Request(url, headers={"User-Agent": "campus-obstruction-monitor/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def live_cameras(district):
    """Return [{name, place, route, url}] for in-service cameras with a stream."""
    found = []
    for item in fetch_json(FEED.format(n=district)).get("data", []):
        camera = item.get("cctv", item)
        image = camera.get("imageData") or {}
        url = (image.get("streamingVideoURL") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if str(camera.get("inService", "true")).lower() != "true":
            continue
        location = camera.get("location") or {}
        found.append({"name": (location.get("locationName") or "").strip() or url.rsplit("/", 2)[-2],
                      "place": (location.get("nearbyPlace") or "").strip(),
                      "route": (location.get("route") or "").strip(), "url": url})
    return found


# The monitor runs on this computer: never send its requests through a proxy.
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api(server, path, payload=None, timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(server.rstrip("/") + path, data=data,
                                     headers={"Content-Type": "application/json"},
                                     method="POST" if data is not None else "GET")
    with LOCAL.open(request, timeout=timeout) as response:
        body = response.read()
        return json.loads(body) if response.headers.get_content_type() == "application/json" else body


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--district", type=int, default=7, choices=sorted(DISTRICTS),
                        help="Caltrans district (7 = Los Angeles, 4 = San Francisco Bay Area)")
    parser.add_argument("--list", action="store_true", help="only list the live cameras")
    parser.add_argument("--add", type=int, default=0, metavar="N", help="add up to N working cameras")
    parser.add_argument("--server", default="http://127.0.0.1:7860", help="address of the running monitor")
    parser.add_argument("--detect", default="car", choices=("motorcycle", "bicycle", "car", "person"))
    args = parser.parse_args()
    if not args.list and not args.add:
        parser.error("use --list or --add N")

    print(f"Reading the camera list for district {args.district} ({DISTRICTS[args.district]})...")
    try:
        cameras = live_cameras(args.district)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        sys.exit(f"Could not reach Caltrans ({exc}). Check that https://cwwp2.dot.ca.gov opens in the browser.")
    print(f"{len(cameras)} cameras have live video.")
    if args.list:
        for camera in cameras:
            print(f"  {camera['name']}  [{camera['route']} {camera['place']}]\n    {camera['url']}")
        return

    try:
        existing = api(args.server, "/api/cameras")
    except (urllib.error.URLError, OSError) as exc:
        sys.exit(f"The monitor is not running at {args.server} ({exc}). Start it first.")
    known = {c["source"].get("url") for c in existing["cameras"] if c["source"]["type"] == "stream"}
    room = existing.get("max_cameras", 16) - len(existing["cameras"])
    wanted = min(args.add, room)
    if wanted <= 0:
        sys.exit("The wall is full. Delete a camera under Cameras first.")

    added = 0
    for camera in cameras:
        if added >= wanted:
            break
        if camera["url"] in known:
            continue
        source = {"type": "stream", "url": camera["url"]}
        print(f"Testing {camera['name']}...", end=" ", flush=True)
        try:
            api(args.server, "/api/cameras/probe", {"source": source}, timeout=40)
        except urllib.error.HTTPError as exc:
            print("no picture, skipped" if exc.code == 422 else f"error {exc.code}, skipped")
            continue
        except (urllib.error.URLError, TimeoutError, OSError):
            print("timed out, skipped")
            continue
        name = ("CA - " + camera["name"])[:60]
        try:
            api(args.server, "/api/cameras", {"name": name, "source": source, "zone": [], "dwell": 10,
                                               "confidence": 0.35, "sample_hz": 2, "object": args.detect})
        except urllib.error.HTTPError as exc:
            print(f"not added ({exc.read().decode(errors='replace')})")
            continue
        added += 1
        print("added")
    print(f"Added {added} camera{'s' if added != 1 else ''}. Draw a zone for each one under Cameras.")


if __name__ == "__main__":
    main()
