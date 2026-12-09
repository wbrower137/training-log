"""HTTP server for the phone and the background jobs that keep the store current.

Listens on TL_PORT inside the container. Compose publishes it on 127.0.0.1 only;
Tailscale (`tailscale serve`) puts HTTPS in front of it, so only devices on your
tailnet can reach it and the app needs no password of its own.

API (JSON):
  GET  /api/health                      store counts and the last sync/export runs
  GET  /api/strength/sessions?since=D   sessions with their sets, newest first
  PUT  /api/strength/sessions/{id}      upload a session from the phone (newer edit wins)
  GET  /api/peloton/workouts?since=D    Peloton workout summaries
  POST /api/sync/peloton                run a Peloton sync now
  POST /api/export                      export to the data repo now
Everything else is served from app/.
"""
import json
import mimetypes
import re
import sys
import threading
import time
import traceback
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from . import config, db, export, sync_peloton

ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PAIN_SITES = {"neck", "upper_back", "low_back", "other"} | {
    f"{part}_{side}" for part in ("shoulder", "elbow", "wrist", "hip", "knee", "ankle") for side in ("left", "right")}
MAX_BODY = 1_000_000


class BadRequest(Exception):
    pass


def _ts(s):
    """ISO 8601 string -> aware datetime, for comparing edit times from different clocks' formats."""
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise BadRequest(f"bad timestamp: {s!r}") from None


# ---------- strength sessions ----------

def _num(x, lo=None, hi=None, integer=False):
    if x is None or x == "":
        return None
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise BadRequest(f"not a number: {x!r}")
    if (lo is not None and x < lo) or (hi is not None and x > hi):
        raise BadRequest(f"out of range: {x!r}")
    return int(x) if integer else float(x)


def save_session(conn, sid, doc):
    """Upsert one session from the phone. Returns (status, stored_updated_at)."""
    if not ID_RE.match(sid):
        raise BadRequest("bad session id")
    if not isinstance(doc, dict):
        raise BadRequest("body must be a JSON object")
    date = doc.get("date")
    if not isinstance(date, str) or not DATE_RE.match(date):
        raise BadRequest("date must be YYYY-MM-DD")
    updated = doc.get("updatedAt") or db.now_iso()
    _ts(updated)
    sets = doc.get("sets") or []
    if not isinstance(sets, list) or len(sets) > 500:
        raise BadRequest("sets must be a list")
    rows = []
    for s in sets:
        if not isinstance(s, dict) or not isinstance(s.get("ex"), str) or not ID_RE.match(s["ex"]):
            raise BadRequest("each set needs an exercise key in 'ex'")
        pain = s.get("pain") or {}
        site = pain.get("site") if isinstance(pain, dict) else None
        if site is not None and site not in PAIN_SITES:
            raise BadRequest(f"unknown pain site {site!r}")
        planned = s.get("planned")
        if planned is not None and (not isinstance(planned, str) or not ID_RE.match(planned)):
            raise BadRequest("bad planned exercise key")
        rows.append((
            sid, s["ex"], planned, _num(s.get("n"), 1, 100, True) or 1,
            _num(s.get("w"), 0, 2000), _num(s.get("reps"), 0, 1000, True), _num(s.get("sec"), 0, 36000, True),
            _num(s.get("rir"), 0, 10), site, _num(pain.get("score") if isinstance(pain, dict) else None, 0, 5, True),
            1 if s.get("warmup") else 0, s.get("t") if isinstance(s.get("t"), str) else None,
        ))
    with db.write_lock:
        cur = conn.execute("SELECT updated_at FROM strength_sessions WHERE id = ?", (sid,)).fetchone()
        if cur and _ts(cur["updated_at"]) > _ts(updated):
            return "stale", cur["updated_at"]
        conn.execute(
            "INSERT OR REPLACE INTO strength_sessions "
            "(id, date, template, started_at, finished_at, updated_at, warmup, swaps, note, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, date, doc.get("session") or doc.get("template"), doc.get("startedAt"), doc.get("finishedAt"),
             updated, json.dumps(doc.get("warm") or []), json.dumps(doc.get("swaps") or {}),
             (doc.get("note") or "")[:4000], doc.get("source") or "log"),
        )
        conn.execute("DELETE FROM strength_sets WHERE session_id = ?", (sid,))
        conn.executemany(
            "INSERT OR REPLACE INTO strength_sets (session_id, exercise, planned_exercise, set_no, weight_lb, reps, "
            "seconds, rir, pain_site, pain_score, is_warmup, logged_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    return "saved", updated


def list_sessions(conn, since=None):
    q = "SELECT * FROM strength_sessions" + (" WHERE date >= ?" if since else "") + " ORDER BY date DESC, id DESC"
    out = []
    for s in conn.execute(q, (since,) if since else ()).fetchall():
        d = dict(s)
        d["warmup"] = json.loads(d["warmup"] or "[]")
        d["swaps"] = json.loads(d["swaps"] or "{}")
        d["sets"] = [dict(x) for x in conn.execute(
            "SELECT exercise, planned_exercise, set_no, weight_lb, reps, seconds, rir, pain_site, pain_score, "
            "is_warmup, logged_at FROM strength_sets WHERE session_id = ? ORDER BY logged_at, exercise, set_no",
            (s["id"],))]
        out.append(d)
    return out


def health(conn):
    count = lambda t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: E731
    return {
        "ok": True,
        "time": db.now_iso(),
        "counts": {t: count(t) for t in ("strength_sessions", "strength_sets", "peloton_workouts", "peloton_samples")},
        "last": {k: db.last_run(conn, k) for k in ("peloton", "export", "backup")},
        "latest_ride": dict(conn.execute(
            "SELECT id, local_date, title, duration_s, avg_power, best_180s_w FROM peloton_workouts "
            "ORDER BY start_time DESC LIMIT 1").fetchone() or {}) or None,
    }


# ---------- background jobs ----------

def ping(url, ok, message=""):
    if not url:
        return
    try:
        target = url if ok else url.rstrip("/") + "/fail"
        req = urllib.request.Request(target, data=message.encode()[:10000], method="POST")
        urllib.request.urlopen(req, timeout=10).close()
    except Exception:  # a monitoring hiccup must never stop the jobs
        pass


class Jobs:
    def __init__(self, db_path):
        self.db_path = db_path
        self.export_due = None          # time after which a pending export runs
        self.next_peloton = time.time() + 20
        self.last_backup_day = None
        self.lock = threading.Lock()
        self.peloton_lock = threading.Lock()

    def mark_dirty(self, delay=60):
        with self.lock:
            due = time.time() + delay
            self.export_due = due if self.export_due is None else min(self.export_due, due)

    def run_peloton(self):
        if not self.peloton_lock.acquire(blocking=False):
            return True, 0, "a sync is already running"
        try:
            conn = db.connect(self.db_path, init=False)
            ok, added, msg = sync_peloton.run_once(conn)
        finally:
            self.peloton_lock.release()
        ping(config.HC_PELOTON, ok, msg)
        if added:
            self.mark_dirty(0)
        return ok, added, msg

    def run_export(self):
        with self.lock:
            self.export_due = None
        ok, msg = export.export(db.connect(self.db_path, init=False))
        ping(config.HC_EXPORT, ok, msg)
        return ok, msg

    def run_backup(self):
        conn = db.connect(self.db_path, init=False)
        run = db.start_run(conn, "backup")
        try:
            db.snapshot(conn, config.BACKUP_DIR / "training.sqlite3")
            db.finish_run(conn, run, True, 0, "snapshot written")
        except Exception as e:  # noqa: BLE001
            db.finish_run(conn, run, False, 0, str(e))

    def tick(self):
        now = time.time()
        if now >= self.next_peloton:
            self.next_peloton = now + config.SYNC_MINUTES * 60
            self.run_peloton()
        if self.export_due is not None and now >= self.export_due:
            self.run_export()
        local = datetime.now(ZoneInfo(config.TZ))
        if local.hour == config.BACKUP_HOUR and self.last_backup_day != local.date():
            self.last_backup_day = local.date()
            self.run_backup()
            self.run_export()  # nightly even when nothing changed, so the export check gets its daily ping

    def loop(self):
        while True:
            try:
                self.tick()
            except Exception:  # keep the scheduler alive no matter what
                traceback.print_exc()
            time.sleep(30)


# ---------- HTTP ----------

def make_handler(db_path, jobs):
    app_dir = config.APP_DIR.resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = "training-log"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (self.command, self.path.split("?")[0]))

        def _json(self, code, obj):
            body = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise BadRequest("body too large")
            try:
                return json.loads(self.rfile.read(n) or b"null")
            except ValueError:
                raise BadRequest("body is not JSON") from None

        def _route(self, method):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            since = q.get("since")
            if since and not DATE_RE.match(since):
                raise BadRequest("since must be YYYY-MM-DD")
            conn = db.connect(db_path, init=False)
            try:
                if method == "GET" and url.path == "/api/health":
                    return self._json(200, health(conn))
                if method == "GET" and url.path == "/api/strength/sessions":
                    return self._json(200, list_sessions(conn, since))
                m = re.match(r"^/api/strength/sessions/([^/]+)$", url.path)
                if m and method == "PUT":
                    status, stored = save_session(conn, m.group(1), self._body())
                    if status == "saved":
                        jobs.mark_dirty()
                    return self._json(200, {"status": status, "updatedAt": stored})
                if method == "GET" and url.path == "/api/peloton/workouts":
                    rows = conn.execute(
                        "SELECT * FROM peloton_workouts" + (" WHERE local_date >= ?" if since else "")
                        + " ORDER BY start_time DESC", (since,) if since else ()).fetchall()
                    return self._json(200, [dict(r) for r in rows])
                if method == "POST" and url.path == "/api/sync/peloton":
                    ok, added, msg = jobs.run_peloton()
                    return self._json(200 if ok else 502, {"ok": ok, "added": added, "message": msg})
                if method == "POST" and url.path == "/api/export":
                    ok, msg = jobs.run_export()
                    return self._json(200 if ok else 502, {"ok": ok, "message": msg})
                if method == "GET" and not url.path.startswith("/api/"):
                    return self._static(url.path)
                return self._json(404, {"error": "not found"})
            finally:
                conn.close()

        def _static(self, path):
            rel = path.lstrip("/") or "index.html"
            f = (app_dir / rel).resolve()
            if app_dir not in f.parents and f != app_dir:
                return self._json(404, {"error": "not found"})
            if f.is_dir():
                f = f / "index.html"
            if not f.is_file():
                return self._json(404, {"error": "not found"})
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handle(self, method):
            try:
                self._route(method)
            except BadRequest as e:
                self._json(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self._json(500, {"error": type(e).__name__})

        def do_GET(self):
            self._handle("GET")

        def do_PUT(self):
            self._handle("PUT")

        def do_POST(self):
            self._handle("POST")

    return Handler


def serve(db_path=None, bind=None, port=None, start_jobs=True):
    db_path = Path(db_path or config.DB_PATH)
    db.connect(db_path).close()  # create tables
    jobs = Jobs(db_path)
    httpd = ThreadingHTTPServer((bind or config.BIND, config.PORT if port is None else port),
                                make_handler(db_path, jobs))
    if start_jobs:
        threading.Thread(target=jobs.loop, daemon=True).start()
    return httpd, jobs


def main():
    httpd, _ = serve()
    print(f"training-log listening on {config.BIND}:{config.PORT}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
