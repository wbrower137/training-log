"""HTTP server for the phone and the background jobs that keep the store current.

Listens on TL_PORT inside the container. Compose publishes it on 127.0.0.1 only;
Tailscale (`tailscale serve`) puts HTTPS in front of it, so only devices on your
tailnet can reach it and the app needs no password of its own.

API (JSON):
  GET  /api/health                      build, store counts and the last sync/export/backup runs
  GET  /api/strength/sessions?since=D&source=log&limit=N   sessions with their sets, newest first
  PUT  /api/strength/sessions/{id}      upload a session from the phone (newer edit wins)
  GET  /api/strength/baseline           last imported (Fitbod) top set per exercise
  GET  /api/strength/history?source=S   best set per session per exercise (weight, reps, seconds), for progress charts
  DELETE /api/strength/sessions/ID      remove a session logged on the phone (source log or test) and its sets
  GET  /api/hr/sessions?since=&limit=   heart rate recordings from the Cardio app, newest first, with zone seconds
  GET  /api/hr/sessions/ID              one recording with its samples
  PUT  /api/hr/sessions/ID              store or replace a recording (see forge/hr.py for the shape)
  DELETE /api/hr/sessions/ID
  GET  /api/hr/activities               activity names, most recently used first
  GET  /api/hr/today                    today's zone 2, adjusted by Oura recovery (forge/hr.py recovery); pulls Oura if last night is missing
  GET  /api/metrics/weekly              weekly metrics (docs/metrics.md)
  GET  /api/metrics/daily?days=14       the same figures per day, for the last N days (1-62)
  GET  /api/settings/{key}              gym | templates | bands | ftp | maxhr | weekplan
  PUT  /api/settings/{key}
  GET  /api/peloton/workouts?since=D    Peloton workout summaries
  GET  /api/peloton/workouts/ID/samples one workout's 1-second samples (t, power, cadence, heart_rate)
  POST /api/sync/peloton                run a Peloton sync now
  POST /api/export                      export to the data repo now
  GET  /api/withings/status             is the scale connected; last pull; latest weigh-in
  GET  /api/withings/connect            redirect to Withings to sign in (once)
  GET  /api/withings/callback           where the relay page sends the browser back (HTML)
  POST /api/withings/disconnect         forget the Withings tokens
  POST /api/sync/withings               pull new weigh-ins now
  GET  /api/body/measures?since=D       weigh-ins, newest first
  GET  /api/oura/status | connect | callback, POST /api/oura/disconnect, POST /api/sync/oura   as for Withings
  GET  /api/sleep/nights?since=D        one row per night from Oura (main sleep + daily scores), newest first
Everything else is served from app/.
"""
import base64
import hashlib
import json
import urllib.parse
import mimetypes
import re
import sys
import threading
import time
import traceback
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from . import config, db, export, hr, metrics, oura, sync_peloton, withings

mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("font/woff2", ".woff2")

ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PAIN_SITES = {"neck", "upper_back", "low_back", "other"} | {
    f"{part}_{side}" for part in ("shoulder", "elbow", "wrist", "hip", "knee", "ankle") for side in ("left", "right")}
MAX_BODY = 1_000_000
MAX_HR_BODY = 12_000_000   # a long heart rate recording
SETTING_KEYS = {"gym", "templates", "bands", "ftp", "maxhr", "weekplan", "accent"}
SOURCE_RE = re.compile(r"^[a-z]{1,20}$")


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
    source = doc.get("source") or "log"
    if not isinstance(source, str) or not SOURCE_RE.match(source):
        raise BadRequest("bad source")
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
        band = s.get("band")
        if band is not None and (not isinstance(band, str) or len(band) > 40):
            raise BadRequest("band must be a short string")
        planned = s.get("planned")
        if planned is not None and (not isinstance(planned, str) or not ID_RE.match(planned)):
            raise BadRequest("bad planned exercise key")
        rows.append((
            sid, s["ex"], planned, _num(s.get("n"), 1, 100, True) or 1,
            _num(s.get("w"), 0, 2000), _num(s.get("reps"), 0, 1000, True), _num(s.get("sec"), 0, 36000, True),
            _num(s.get("rir"), 0, 10), site, _num(pain.get("score") if isinstance(pain, dict) else None, 0, 5, True),
            1 if s.get("warmup") else 0, s.get("t") if isinstance(s.get("t"), str) else None, band or None,
        ))
    app_state = {"extraSets": doc.get("extraSets") or {}}
    ramps = doc.get("ramps") or {}
    if not isinstance(ramps, dict) or len(ramps) > 40 or not all(isinstance(k, str) and ID_RE.match(k) and v is True for k, v in ramps.items()):
        raise BadRequest("ramps must map exercise keys to true")
    if ramps:
        app_state["ramps"] = ramps
    box = doc.get("box") or {}
    if not isinstance(box, dict) or len(box) > 20 or not all(
            isinstance(k, str) and ID_RE.match(k) and isinstance(v, int) and 6 <= v <= 36 for k, v in box.items()):
        raise BadRequest("box must map exercise keys to a height in inches")
    if box:
        app_state["box"] = box
    closed = doc.get("closedAt")
    if closed is not None:
        if not isinstance(closed, str) or len(closed) > 40:
            raise BadRequest("closedAt must be a timestamp")
        app_state["closedAt"] = closed
    with db.write_lock:
        cur = conn.execute("SELECT updated_at FROM strength_sessions WHERE id = ?", (sid,)).fetchone()
        if cur and _ts(cur["updated_at"]) > _ts(updated):
            return "stale", cur["updated_at"]
        conn.execute(
            "INSERT OR REPLACE INTO strength_sessions "
            "(id, date, template, started_at, finished_at, updated_at, warmup, swaps, note, app_state, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, date, doc.get("session") or doc.get("template"), doc.get("startedAt"), doc.get("finishedAt"),
             updated, json.dumps(doc.get("warm") or []), json.dumps(doc.get("swaps") or {}),
             (doc.get("note") or "")[:4000], json.dumps(app_state), source),
        )
        conn.execute("DELETE FROM strength_sets WHERE session_id = ?", (sid,))
        conn.executemany(
            "INSERT OR REPLACE INTO strength_sets (session_id, exercise, planned_exercise, set_no, weight_lb, reps, "
            "seconds, rir, pain_site, pain_score, is_warmup, logged_at, assist) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    return "saved", updated


def delete_session(conn, sid):
    """Only sessions logged on the phone; Fitbod imports are replaced by re-importing."""
    with db.write_lock:
        row = conn.execute("SELECT source FROM strength_sessions WHERE id = ?", (sid,)).fetchone()
        if not row:
            return "not found"
        if row["source"] not in ("log", "test"):
            raise BadRequest("only sessions logged on the phone can be deleted")
        conn.execute("DELETE FROM strength_sets WHERE session_id = ?", (sid,))
        conn.execute("DELETE FROM strength_sessions WHERE id = ?", (sid,))
        conn.commit()
    return "deleted"


def list_sessions(conn, since=None, source=None, limit=None):
    where, args = [], []
    if since:
        where.append("date >= ?"); args.append(since)
    if source:
        where.append("source = ?"); args.append(source)
    q = "SELECT * FROM strength_sessions" + (" WHERE " + " AND ".join(where) if where else "") + \
        " ORDER BY date DESC, id DESC" + (" LIMIT ?" if limit else "")
    if limit:
        args.append(int(limit))
    out = []
    for s in conn.execute(q, args).fetchall():
        d = dict(s)
        d["warmup"] = json.loads(d["warmup"] or "[]")
        d["swaps"] = json.loads(d["swaps"] or "{}")
        d["app_state"] = json.loads(d["app_state"] or "{}")
        d["sets"] = [dict(x) for x in conn.execute(
            "SELECT exercise, planned_exercise, set_no, weight_lb, reps, seconds, rir, pain_site, pain_score, "
            "assist, is_warmup, logged_at FROM strength_sets WHERE session_id = ? ORDER BY logged_at, exercise, set_no",
            (s["id"],))]
        out.append(d)
    return out


def e1rm(w, r):
    """Epley estimate. The same formula everywhere so numbers compare across sources."""
    return w * (1 + r / 30.0)


def baseline(conn, source="fitbod"):
    """Top set of the most recent imported session for each exercise."""
    out = {}
    rows = conn.execute(
        "SELECT x.exercise, s.date, x.weight_lb, x.reps, x.seconds FROM strength_sets x "
        "JOIN strength_sessions s ON s.id = x.session_id WHERE s.source = ? AND x.is_warmup = 0 "
        "ORDER BY s.date DESC, x.weight_lb DESC, x.reps DESC", (source,)).fetchall()
    for r in rows:
        if r["exercise"] not in out:
            out[r["exercise"]] = {"w": r["weight_lb"], "reps": r["reps"], "sec": r["seconds"], "date": r["date"]}
    return out


def history(conn, source=None):
    """Best set of each session, per exercise, oldest first.

    Best means highest estimated 1RM for loaded sets, then heaviest, most reps, longest:
    so bodyweight moves rank by reps and holds by seconds. "s" appears only on timed sets."""
    q = ("SELECT x.exercise, s.date, s.id, x.weight_lb, x.reps, x.seconds FROM strength_sets x "
         "JOIN strength_sessions s ON s.id = x.session_id "
         "WHERE x.is_warmup = 0 AND (x.reps > 0 OR x.seconds > 0)" + (" AND s.source = ?" if source else "") +
         " ORDER BY s.date, s.id")

    def rank(w, r, sec):
        return (e1rm(w, r) if w and r else 0, w or 0, r or 0, sec or 0)

    best = {}
    for r in conn.execute(q, (source,) if source else ()).fetchall():
        k = (r["exercise"], r["id"])
        cand = rank(r["weight_lb"], r["reps"], r["seconds"])
        if k not in best or cand > best[k][0]:
            p = {"d": r["date"], "w": r["weight_lb"], "r": r["reps"]}
            if r["seconds"]:
                p["s"] = r["seconds"]
            best[k] = (cand, p)
    best = {k: v[1] for k, v in best.items()}
    out = {}
    for (ex, _), p in best.items():
        out.setdefault(ex, []).append(p)
    for pts in out.values():
        pts.sort(key=lambda p: p["d"])
    return out


def get_setting(conn, key):
    row = conn.execute("SELECT value, updated_at FROM settings WHERE key = ?", (key,)).fetchone()
    return {"exists": bool(row), "value": json.loads(row["value"]) if row else None,
            "updated_at": row["updated_at"] if row else None}


def put_setting(conn, key, value):
    if key not in SETTING_KEYS:
        raise BadRequest("unknown setting")
    body = json.dumps(value, sort_keys=True)
    if len(body) > 200_000:
        raise BadRequest("setting too large")
    with db.write_lock:
        conn.execute("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                     (key, body, db.now_iso()))
        conn.commit()


BUILD_RE = re.compile(r"^(dev|[0-9a-f]{4,40})$")


def build_info():
    """The commit the image was built from (forge/buildinfo.py), or "dev"."""
    try:
        b = json.loads(config.BUILD_FILE.read_text())
        if isinstance(b, dict) and BUILD_RE.match(str(b.get("commit", ""))):
            return {k: str(b[k])[:200] for k in ("commit", "committed", "subject", "built") if b.get(k)}
    except (OSError, ValueError):
        pass
    return {"commit": "dev"}


def health(conn, build=None):
    count = lambda t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: E731
    return {
        "ok": True,
        "time": db.now_iso(),
        "build": build or build_info(),
        "counts": {t: count(t) for t in ("strength_sessions", "strength_sets", "peloton_workouts", "peloton_samples")},
        "last": {k: db.last_run(conn, k) for k in ("peloton", "withings", "oura", "export", "backup")},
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
        self.next_withings = time.time() + 45
        self.next_oura = time.time() + 75
        self.last_backup_day = None
        self.lock = threading.Lock()
        self.peloton_lock = threading.Lock()
        self.withings_lock = threading.Lock()
        self.oura_lock = threading.Lock()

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

    def run_withings(self):
        if not self.withings_lock.acquire(blocking=False):
            return True, 0, "a pull is already running"
        try:
            ok, added, msg = withings.run_once(db.connect(self.db_path, init=False))
        finally:
            self.withings_lock.release()
        if msg != "not connected":
            ping(config.HC_WITHINGS, ok, msg)
        if added:
            self.mark_dirty(0)
        return ok, added, msg

    def run_oura(self):
        if not self.oura_lock.acquire(blocking=False):
            return True, 0, "a pull is already running"
        try:
            ok, added, msg = oura.run_once(db.connect(self.db_path, init=False))
        finally:
            self.oura_lock.release()
        if msg != "not connected":
            ping(config.HC_OURA, ok, msg)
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
        if now >= self.next_withings:
            self.next_withings = now + config.WITHINGS_MINUTES * 60
            self.run_withings()
        if now >= self.next_oura:
            self.next_oura = now + config.OURA_MINUTES * 60
            self.run_oura()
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

# ---------- browser security policy ----------
# Pages may run only forge's own scripts (plus each page's one inline script, by hash) and talk only to
# forge: injected code could neither load more code nor reach your LAN or tailnet from the browser.
# 'wasm-unsafe-eval' lets the camera page's tracker compile its WebAssembly; styles stay inline.
CSP_NONE = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
_SCRIPT_RE = re.compile(rb"<script>(.*?)</script>", re.S)
_csp_cache = {}


def page_csp(body):
    key = hashlib.sha256(body).hexdigest()
    if key not in _csp_cache:
        hashes = " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(m).digest()).decode() for m in _SCRIPT_RE.findall(body))
        _csp_cache[key] = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval' " + hashes +
                           "; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: mediastream:"
                           "; connect-src 'self'; worker-src 'self' blob:; font-src 'self'; manifest-src 'self'; object-src 'none'"
                           "; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    return _csp_cache[key]


def make_handler(db_path, jobs):
    app_dir = config.APP_DIR.resolve()
    build = build_info()
    stamp = ('<meta name="build" content="%s">' % build["commit"]).encode()

    class Handler(BaseHTTPRequestHandler):
        server_version = "training-log"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (self.command, self.path.split("?")[0]))

        def end_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            # Other sites may not read these responses or open this app in their window.
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Permissions-Policy", "camera=(self), microphone=(), geolocation=(), payment=(), usb=(), bluetooth=()")
            self.send_header("Strict-Transport-Security", "max-age=31536000")
            if not self._csp_sent:
                self.send_header("Content-Security-Policy", CSP_NONE)
            super().end_headers()

        _csp_sent = False

        def _who(self):
            """(allowed, login). See config.ALLOWED_USERS."""
            login = (self.headers.get("Tailscale-User-Login") or "").strip().lower()
            if not config.ALLOWED_USERS:
                return True, login
            if login:
                return login in config.ALLOWED_USERS, login
            # No login: only forge itself, with no sign of having come through Serve (Serve always sets
            # X-Forwarded-Host and -Proto), from forge's side of the Docker network.
            proxied = any(h in self.headers for h in ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Tailscale-User-Name"))
            return (not proxied and self.client_address[0] in config.LOCAL_PEERS), login

        def _json(self, code, obj):
            body = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _html(self, code, title, text, link=True):
            esc = lambda t: t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
            body = ("<!DOCTYPE html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                    "<title>" + esc(title) + "</title><body style='font:17px/1.5 system-ui,sans-serif;max-width:32em;margin:3em auto;padding:0 1em'>"
                    "<h1 style='font-size:24px'>" + esc(title) + "</h1><p>" + esc(text) + "</p>"
                    + ("<p><a href='/#settings'>Back to the gym log</a></p>" if link else "") + "</body></html>").encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
            self._csp_sent = True
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _origin(self):
            host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").split(",")[0].strip()
            return "https://" + host.split(":")[0].lower()

        def _body(self, limit=MAX_BODY):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise BadRequest("bad Content-Length") from None
            if n < 0 or n > limit:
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
                    return self._json(200, dict(health(conn, build), you=self._who()[1] or None, users_locked=bool(config.ALLOWED_USERS)))
                if method == "GET" and url.path == "/api/strength/sessions":
                    src = q.get("source")
                    if src and not SOURCE_RE.match(src):
                        raise BadRequest("bad source")
                    lim = q.get("limit")
                    if lim and not lim.isdigit():
                        raise BadRequest("bad limit")
                    return self._json(200, list_sessions(conn, since, src, int(lim) if lim else None))
                if method == "GET" and url.path == "/api/metrics/weekly":
                    return self._json(200, metrics.weekly(conn, datetime.now(ZoneInfo(config.TZ)).date().isoformat()))
                if method == "GET" and url.path == "/api/metrics/daily":
                    n = q.get("days", "14")
                    if not n.isdigit() or not 1 <= int(n) <= 62:
                        raise BadRequest("days must be 1-62")
                    return self._json(200, metrics.daily(conn, int(n), datetime.now(ZoneInfo(config.TZ)).date().isoformat()))
                if method == "GET" and url.path == "/api/strength/baseline":
                    return self._json(200, baseline(conn))
                if method == "GET" and url.path == "/api/strength/history":
                    src = q.get("source")
                    if src and not SOURCE_RE.match(src):
                        raise BadRequest("bad source")
                    return self._json(200, history(conn, src))
                m = re.match(r"^/api/settings/([a-z]+)$", url.path)
                if m and method == "GET":
                    if m.group(1) not in SETTING_KEYS:
                        raise BadRequest("unknown setting")
                    return self._json(200, get_setting(conn, m.group(1)))
                if m and method == "PUT":
                    put_setting(conn, m.group(1), self._body())
                    jobs.mark_dirty()
                    return self._json(200, {"status": "saved"})
                if method == "GET" and url.path == "/api/hr/sessions":
                    since = q.get("since")
                    if since and not DATE_RE.match(since):
                        raise BadRequest("since must be YYYY-MM-DD")
                    lim = q.get("limit")
                    return self._json(200, hr.sessions(conn, since, int(lim) if lim and lim.isdigit() else None))
                if method == "GET" and url.path == "/api/hr/activities":
                    return self._json(200, hr.activities(conn))
                if method == "GET" and url.path == "/api/hr/today":
                    today = date.today()
                    rec = hr.recovery(oura.nights(conn, (today - timedelta(days=70)).isoformat()), hr.setting_max_hr(conn), today)
                    # First thing in the morning Oura may not have posted last night yet: pull now
                    # rather than wait for the hourly job, at most once every 5 minutes.
                    rec["refreshing"] = False
                    if not rec["fresh"] and oura.configured() and oura.connected():
                        last = db.last_run(conn, "oura")
                        age = time.time() - datetime.fromisoformat(last["finished_at"].replace("Z", "+00:00")).timestamp() if last else 1e9
                        if age > 300:
                            threading.Thread(target=jobs.run_oura, daemon=True).start()
                            rec["refreshing"] = True
                    return self._json(200, rec)
                m = re.match(r"^/api/hr/sessions/([^/]+)$", url.path)
                if m and method == "GET":
                    d = hr.one(conn, m.group(1))
                    return self._json(200 if d else 404, d or {"status": "not found"})
                if m and method == "PUT":
                    try:
                        n = hr.save(conn, m.group(1), self._body(MAX_HR_BODY))
                    except hr.BadRecording as e:
                        raise BadRequest(str(e)) from None
                    jobs.mark_dirty()
                    return self._json(200, {"status": "saved", "samples": n})
                if m and method == "DELETE":
                    n = hr.delete(conn, m.group(1))
                    if n:
                        jobs.mark_dirty()
                    return self._json(200 if n else 404, {"status": "deleted" if n else "not found"})
                m = re.match(r"^/api/strength/sessions/([^/]+)$", url.path)
                if m and method == "PUT":
                    status, stored = save_session(conn, m.group(1), self._body())
                    if status == "saved":
                        jobs.mark_dirty()
                    return self._json(200, {"status": status, "updatedAt": stored})
                if m and method == "DELETE":
                    status = delete_session(conn, m.group(1))
                    if status == "deleted":
                        jobs.mark_dirty()
                    return self._json(200 if status == "deleted" else 404, {"status": status})
                m = re.fullmatch(r"/api/peloton/workouts/([A-Za-z0-9]{1,64})/samples", url.path)
                if method == "GET" and m:
                    rows = conn.execute("SELECT t, power, cadence, heart_rate FROM peloton_samples WHERE workout_id = ? ORDER BY t",
                                        (m.group(1),)).fetchall()
                    return self._json(200, [[r["t"], r["power"], r["cadence"], r["heart_rate"]] for r in rows])
                if method == "GET" and url.path == "/api/peloton/workouts":
                    rows = conn.execute(
                        "SELECT * FROM peloton_workouts" + (" WHERE local_date >= ?" if since else "")
                        + " ORDER BY start_time DESC", (since,) if since else ()).fetchall()
                    return self._json(200, [dict(r) for r in rows])
                if method == "POST" and url.path == "/api/sync/peloton":
                    ok, added, msg = jobs.run_peloton()
                    return self._json(200 if ok else 502, {"ok": ok, "added": added, "message": msg})
                if method == "GET" and url.path == "/api/withings/status":
                    return self._json(200, withings.status(conn))
                if method == "GET" and url.path == "/api/withings/connect":
                    try:
                        target = withings.start_url(self._origin())
                    except withings.WithingsError as e:
                        return self._html(400, "Can't connect Withings", str(e))
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if method == "GET" and url.path == "/api/withings/callback":
                    if q.get("error") or not q.get("code"):
                        return self._html(400, "Withings didn't connect", "Withings sent back: " + (q.get("error") or "no code") + ". Try again from Settings.")
                    try:
                        withings.finish(q["code"], q.get("state", ""))
                    except (withings.WithingsError, OSError, KeyError, ValueError) as e:
                        return self._html(400, "Withings didn't connect", str(e))
                    threading.Thread(target=jobs.run_withings, daemon=True).start()
                    return self._html(200, "Withings connected ✓", "Forge is pulling your weigh-ins now, then every hour. They show on the Dashboard under Body.")
                if method == "POST" and url.path == "/api/withings/disconnect":
                    withings.disconnect()
                    return self._json(200, {"ok": True})
                if method == "POST" and url.path == "/api/sync/withings":
                    ok, added, msg = jobs.run_withings()
                    return self._json(200 if ok else 502, {"ok": ok, "added": added, "message": msg})
                if method == "GET" and url.path == "/api/oura/status":
                    return self._json(200, oura.status(conn))
                if method == "GET" and url.path == "/api/oura/connect":
                    try:
                        target = oura.start_url(self._origin())
                    except oura.OuraError as e:
                        return self._html(400, "Can't connect Oura", str(e))
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if method == "GET" and url.path == "/api/oura/callback":
                    if q.get("error") or not q.get("code"):
                        return self._html(400, "Oura didn't connect", "Oura sent back: " + (q.get("error") or "no code") + ". Try again from Settings.")
                    try:
                        oura.finish(q["code"], q.get("state", ""))
                    except (oura.OuraError, OSError, KeyError, ValueError) as e:
                        return self._html(400, "Oura didn't connect", str(e))
                    threading.Thread(target=jobs.run_oura, daemon=True).start()
                    return self._html(200, "Oura connected ✓", "Forge is pulling your sleep history now (the first pull can take a few minutes), then checks every hour. It shows on Trends under Sleep.")
                if method == "POST" and url.path == "/api/oura/disconnect":
                    oura.disconnect()
                    return self._json(200, {"ok": True})
                if method == "POST" and url.path == "/api/sync/oura":
                    ok, added, msg = jobs.run_oura()
                    return self._json(200 if ok else 502, {"ok": ok, "added": added, "message": msg})
                if method == "GET" and url.path == "/api/sleep/nights":
                    return self._json(200, oura.nights(conn, since))
                if method == "GET" and url.path == "/api/body/measures":
                    return self._json(200, withings.measures(conn, since))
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
            if f.name == "index.html":
                body = body.replace(b'<meta name="build" content="dev">', stamp)
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
            # vendor/ paths carry their version, so they never change: let the phone keep them
            self.send_header("Cache-Control", "public, max-age=31536000, immutable" if rel.startswith("vendor/") else "no-cache")
            # HTML gets its inline script's hash; other files (a service worker runs under its own
            # response's policy) get the same rules without one
            self.send_header("Content-Security-Policy", page_csp(body if f.suffix == ".html" else b""))
            self._csp_sent = True
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self):
            host = (self.headers.get("Host") or "").strip().lower()
            name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
            return (name.endswith(".ts.net") or name in ("localhost", "127.0.0.1", "[::1]")
                    or name in config.ALLOWED_HOSTS)

        def _cross_site(self, method):
            # A page on another site can make the browser send POST/PUT/DELETE here (it is reachable from the
            # tailnet with no password). Browsers mark such requests with Origin; refuse any whose origin isn't
            # this host. The phone page, curl and the iOS app send no Origin or this host's.
            if method == "GET":
                return False
            origin = self.headers.get("Origin")
            if not origin:
                return False
            mine = {(self.headers.get(h) or "").split(",")[0].strip().lower() for h in ("Host", "X-Forwarded-Host")} - {""}
            return urllib.parse.urlparse(origin).netloc.lower() not in mine

        def _handle(self, method):
            self._csp_sent = False
            if not self._host_ok():
                return self._json(421, {"error": "unknown host"})
            ok, login = self._who()
            if not ok:
                return self._json(403, {"error": "not allowed: " + (login or "no Tailscale user") + ". Only the logins in TL_ALLOWED_USERS may use this app."})
            if self._cross_site(method):
                return self._json(403, {"error": "cross-site request refused"})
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

        def do_DELETE(self):
            self._handle("DELETE")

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
