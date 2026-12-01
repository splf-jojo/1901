"""Durable review queue for live-camera events: SQLite rows plus evidence files.

Each event keeps the metadata the operator needs (time, dwell, score, zone overlap,
box, zone) and, on disk, one snapshot and a short clip around the event. Evidence is
deleted after the retention period so recordings do not pile up.
"""

import csv
import io
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from uuid import uuid4

REVIEW_STATES = ("pending", "confirmed", "dismissed")
COLUMNS = ("id", "camera_id", "camera_name", "test_source", "created_at", "dwell_s",
           "threshold_s", "score", "confidence_threshold", "overlap", "box", "zone",
           "unchanged_feed", "state", "note", "reviewed_at", "has_snapshot", "has_clip",
           "object_class")


def _cell(value):
    """CSV cell that a spreadsheet will not run as a formula."""
    if isinstance(value, list):
        return json.dumps(value)
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


class EventStore:
    def __init__(self, root):
        self.root = Path(root)
        self.evidence = self.root / "events"
        self.evidence.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.root / "monitor.db", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY, camera_id TEXT NOT NULL, camera_name TEXT NOT NULL,
                test_source INTEGER NOT NULL, created_at REAL NOT NULL, dwell_s REAL NOT NULL,
                threshold_s REAL NOT NULL, score REAL, confidence_threshold REAL NOT NULL,
                overlap REAL NOT NULL, box TEXT NOT NULL, zone TEXT NOT NULL,
                unchanged_feed INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                note TEXT NOT NULL DEFAULT '', reviewed_at REAL,
                has_snapshot INTEGER NOT NULL DEFAULT 0, has_clip INTEGER NOT NULL DEFAULT 0,
                object_class TEXT NOT NULL DEFAULT 'motorcycle')""")
        known = {row[1] for row in self._db.execute("PRAGMA table_info(events)")}
        if "object_class" not in known:  # databases created before per-camera classes
            self._db.execute("ALTER TABLE events ADD COLUMN object_class TEXT NOT NULL DEFAULT 'motorcycle'")
        self._db.execute("CREATE INDEX IF NOT EXISTS events_created ON events (created_at)")
        self._db.commit()
        self.revision = 0

    def close(self):
        with self._lock:
            self._db.close()

    def _changed(self):
        self.revision += 1

    @staticmethod
    def _row(row):
        item = dict(row)
        item["box"] = json.loads(item["box"])
        item["zone"] = json.loads(item["zone"])
        for key in ("test_source", "unchanged_feed", "has_snapshot", "has_clip"):
            item[key] = bool(item[key])
        return item

    def folder(self, event_id):
        return self.evidence / event_id

    def add(self, *, camera_id, camera_name, test_source, dwell_s, threshold_s, score,
            confidence_threshold, overlap, box, zone, unchanged_feed, snapshot=None,
            thumbnail=None, object_class="motorcycle"):
        event_id = uuid4().hex
        has_snapshot = False
        if snapshot:
            folder = self.folder(event_id)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "snapshot.jpg").write_bytes(snapshot)
            if thumbnail:
                (folder / "thumb.jpg").write_bytes(thumbnail)
            has_snapshot = True
        values = (event_id, camera_id, camera_name, int(test_source), time.time(), dwell_s,
                  threshold_s, score, confidence_threshold, overlap, json.dumps(box),
                  json.dumps(zone), int(unchanged_feed), "pending", "", None,
                  int(has_snapshot), 0, object_class)
        with self._lock:
            self._db.execute(f"INSERT INTO events ({', '.join(COLUMNS)}) VALUES "
                             f"({', '.join('?' * len(COLUMNS))})", values)
            self._db.commit()
            self._changed()
        return self.get(event_id)

    def mark_clip(self, event_id):
        """Record that folder(event_id)/clip.mp4 is ready."""
        with self._lock:
            updated = self._db.execute("UPDATE events SET has_clip = 1 WHERE id = ?",
                                       (event_id,)).rowcount
            self._db.commit()
            if updated:
                self._changed()
        if not updated:  # the event was deleted while its clip was encoding
            shutil.rmtree(self.folder(event_id), ignore_errors=True)

    def get(self, event_id):
        with self._lock:
            row = self._db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._row(row) if row else None

    def query(self, camera_id=None, state=None, since=None, limit=500):
        clauses, values = [], []
        if camera_id:
            clauses.append("camera_id = ?")
            values.append(camera_id)
        if state:
            clauses.append("state = ?")
            values.append(state)
        if since is not None:
            clauses.append("created_at >= ?")
            values.append(since)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._db.execute(f"SELECT * FROM events {where} ORDER BY created_at DESC "
                                    "LIMIT ?", (*values, limit)).fetchall()
        return [self._row(row) for row in rows]

    def counts(self):
        with self._lock:
            rows = self._db.execute("SELECT camera_id, state, COUNT(*) FROM events "
                                    "GROUP BY camera_id, state").fetchall()
        totals = {state: 0 for state in REVIEW_STATES}
        cameras = {}
        for camera_id, state, count in rows:
            totals[state] = totals.get(state, 0) + count
            cameras.setdefault(camera_id, {s: 0 for s in REVIEW_STATES})[state] = count
        return {"totals": totals, "cameras": cameras}

    def review(self, event_id, state=None, note=None):
        if state is not None and state not in REVIEW_STATES:
            raise ValueError("Unknown review state")
        sets, values = [], []
        if state is not None:
            sets += ["state = ?", "reviewed_at = ?"]
            values += [state, None if state == "pending" else time.time()]
        if note is not None:
            sets.append("note = ?")
            values.append(note[:500])
        if sets:
            with self._lock:
                self._db.execute(f"UPDATE events SET {', '.join(sets)} WHERE id = ?",
                                 (*values, event_id))
                self._db.commit()
                self._changed()
        return self.get(event_id)

    def delete(self, event_id):
        with self._lock:
            deleted = self._db.execute("DELETE FROM events WHERE id = ?", (event_id,)).rowcount
            self._db.commit()
            if deleted:
                self._changed()
        shutil.rmtree(self.folder(event_id), ignore_errors=True)
        return bool(deleted)

    def purge_older_than(self, days):
        cutoff = time.time() - days * 86400
        with self._lock:
            old = [row[0] for row in self._db.execute(
                "SELECT id FROM events WHERE created_at < ?", (cutoff,)).fetchall()]
            self._db.execute("DELETE FROM events WHERE created_at < ?", (cutoff,))
            self._db.commit()
            if old:
                self._changed()
        known = {row["id"] for row in self.query(limit=1_000_000)}
        for folder in self.evidence.iterdir():
            if not folder.is_dir():
                continue
            orphan = folder.name not in known and time.time() - folder.stat().st_mtime > 3600
            if folder.name in old or orphan:
                shutil.rmtree(folder, ignore_errors=True)
        return len(old)

    @staticmethod
    def export(events, fmt):
        records = [{
            "event_id": event["id"], "camera": event["camera_name"],
            "test_source": event["test_source"], "object": event["object_class"],
            "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event["created_at"])),
            "stationary_time_s": round(event["dwell_s"], 3), "dwell_threshold_s": event["threshold_s"],
            "model_score": event["score"], "confidence_threshold": event["confidence_threshold"],
            "zone_overlap": round(event["overlap"], 4), "unchanged_feed": event["unchanged_feed"],
            "review": event["state"], "note": event["note"],
            "reviewed_utc": (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event["reviewed_at"]))
                             if event["reviewed_at"] else ""),
            "box_xyxy": event["box"], "zone_vertices": event["zone"],
        } for event in events]
        if fmt == "json":
            return json.dumps({"format_version": 2, "events": records}, indent=2)
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(records[0]) if records else ["event_id"])
        writer.writeheader()
        for record in records:
            writer.writerow({key: _cell(value) for key, value in record.items()})
        return buffer.getvalue()
