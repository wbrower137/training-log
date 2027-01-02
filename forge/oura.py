"""Oura ring: connect once with OAuth, then pull sleep, readiness, activity and workouts on a timer.

Setup (INSTALL step 9): register an API application at https://cloud.ouraring.com/oauth/applications with
the public relay page (docs/oura/callback.html on GitHub Pages) as its redirect URI, and put its client id
and secret in .env as TL_OURA_CLIENT_ID and TL_OURA_SECRET. Then More > Settings > Connect Oura.
The relay works as for Withings (forge/withings.py): forge's https origin rides in the OAuth state.

Every document Oura returns is kept whole in `oura_docs` (kind, id, day, JSON), so nothing is lost if we
later want a field we don't chart yet; metrics.py reads what it needs with json_extract.
Tokens live in data/oura_auth.json (mode 600, kept out of backups). Refresh tokens are single use:
each refresh stores the new one at once.
"""
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

from . import config, db
from .withings import ORIGIN_RE, _b64

AUTHORIZE = "https://cloud.ouraring.com/oauth/authorize"
TOKEN = "https://api.ouraring.com/oauth/token"
API = "https://api.ouraring.com/v2/usercollection/"
# What forge pulls; each is GET API + kind?start_date&end_date[&next_token].
KINDS = ("sleep", "daily_sleep", "daily_readiness", "daily_activity", "workout", "daily_spo2", "daily_stress")


class OuraError(Exception):
    pass


class NotConnected(OuraError):
    pass


_pending = {}
_pending_lock = threading.Lock()
_token_lock = threading.Lock()


def configured():
    return bool(config.OURA_CLIENT_ID and config.OURA_SECRET)


def connected():
    return config.OURA_AUTH.exists()


def start_url(origin):
    if not configured():
        raise OuraError("TL_OURA_CLIENT_ID and TL_OURA_SECRET aren't set on forge")
    if not ORIGIN_RE.match(origin):
        raise OuraError(f"open the gym log through its https://….ts.net address to connect (got {origin})")
    state = secrets.token_urlsafe(18) + "." + _b64(origin)
    now = time.time()
    with _pending_lock:
        for k in [k for k, exp in _pending.items() if exp < now]:
            del _pending[k]
        _pending[state] = now + 600
    q = {"response_type": "code", "client_id": config.OURA_CLIENT_ID, "redirect_uri": config.OURA_REDIRECT,
         "scope": config.OURA_SCOPES, "state": state}
    return AUTHORIZE + "?" + urllib.parse.urlencode(q)


def _token_request(params):
    p = {"client_id": config.OURA_CLIENT_ID, "client_secret": config.OURA_SECRET, **params}
    req = urllib.request.Request(TOKEN, data=urllib.parse.urlencode(p).encode(), method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise OuraError(f"Oura token request failed: HTTP {e.code} {e.read()[:200].decode(errors='replace')}") from None


def _save(tok):
    auth = {"access_token": tok["access_token"], "refresh_token": tok["refresh_token"], "scope": tok.get("scope"),
            "expires_at": int(time.time()) + int(tok.get("expires_in", 86400))}
    path = config.OURA_AUTH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(auth, f, indent=2)
    os.replace(tmp, path)
    return auth


def finish(code, state):
    with _pending_lock:
        exp = _pending.pop(state, None)
    if not exp or exp < time.time():
        raise OuraError("this sign-in link is unknown or expired; start again from Settings")
    return _save(_token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": config.OURA_REDIRECT}))


def access_token():
    with _token_lock:
        if not connected():
            raise NotConnected("not connected")
        auth = json.loads(config.OURA_AUTH.read_text())
        if auth.get("expires_at", 0) - 300 > time.time():
            return auth["access_token"]
        return _save(_token_request({"grant_type": "refresh_token", "refresh_token": auth["refresh_token"]}))["access_token"]


def disconnect():
    try:
        config.OURA_AUTH.unlink()
    except FileNotFoundError:
        pass


def _get(kind, params, token):
    req = urllib.request.Request(API + kind + "?" + urllib.parse.urlencode(params))
    req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise OuraError(f"{kind}: HTTP {e.code}") from None


def fetch(kind, start, end, token, get=None):
    """All documents of one kind between two days (inclusive), following next_token."""
    get = get or _get
    out, nxt = [], None
    while True:
        p = {"start_date": start, "end_date": end}
        if nxt:
            p["next_token"] = nxt
        body = get(kind, p, token)
        out.extend(body.get("data", []))
        nxt = body.get("next_token")
        if not nxt:
            return out


def store(conn, kind, docs):
    added = 0
    with db.write_lock:
        for d in docs:
            did = d.get("id") or f"{kind}:{d.get('day')}"
            day = d.get("day") or (d.get("start_datetime") or d.get("bedtime_start") or "")[:10]
            if not conn.execute("SELECT 1 FROM oura_docs WHERE kind = ? AND id = ?", (kind, did)).fetchone():
                added += 1
            conn.execute("INSERT INTO oura_docs (kind, id, day, data, fetched_at) VALUES (?, ?, ?, ?, ?) "
                         "ON CONFLICT (kind, id) DO UPDATE SET day = excluded.day, data = excluded.data, fetched_at = excluded.fetched_at",
                         (kind, did, day, json.dumps(d, sort_keys=True, separators=(",", ":")), db.now_iso()))
        conn.commit()
    return added


def sync(conn, today=None, get=None):
    """Pull every kind from the last synced day (less 3, as Oura revises recent nights) through tomorrow.
    The first run starts at TL_OURA_START. Kinds the app wasn't granted are skipped, not fatal."""
    token = access_token()
    today = today or date.today()
    last = db.get_meta(conn, "oura_synced_through")
    start = (date.fromisoformat(last) - timedelta(days=3)).isoformat() if last else config.OURA_START
    end = (today + timedelta(days=1)).isoformat()
    added, skipped = 0, []
    # Long first pulls go a year at a time.
    s = date.fromisoformat(start)
    while s.isoformat() <= end:
        e = min(date.fromisoformat(end), s + timedelta(days=365))
        for kind in KINDS:
            try:
                added += store(conn, kind, fetch(kind, s.isoformat(), e.isoformat(), token, get))
            except OuraError as err:
                if "HTTP 401" in str(err) and kind in ("sleep", "daily_sleep"):
                    raise
                if kind not in skipped:
                    skipped.append(kind)
        s = e + timedelta(days=1)
    db.set_meta(conn, "oura_synced_through", today.isoformat())
    return added, skipped


def run_once(conn):
    if not configured() or not connected():
        return True, 0, "not connected"
    run = db.start_run(conn, "oura")
    try:
        added, skipped = sync(conn)
        msg = f"{added} new document(s)" + (f"; not available: {', '.join(skipped)}" if skipped else "")
        db.finish_run(conn, run, True, added, msg)
        return True, added, msg
    except (OuraError, OSError, KeyError, ValueError) as e:
        db.finish_run(conn, run, False, 0, f"{type(e).__name__}: {e}")
        return False, 0, f"{type(e).__name__}: {e}"


MAIN_SLEEP_SQL = """
SELECT day, data FROM oura_docs WHERE kind = 'sleep' AND json_extract(data, '$.type') = 'long_sleep'
{where} ORDER BY day, json_extract(data, '$.total_sleep_duration') DESC
"""


def late_hrv(d):
    """Median of Oura's 5-minute RMSSD values over the second half of the night (at least 12 of them,
    an hour's worth), else None. HRV usually climbs through the night, and an evening drink or a late
    meal holds down the first half; the second half is the better picture of the morning."""
    items = (d.get("hrv") or {}).get("items") or []
    v = sorted(x for x in items[len(items) // 2:] if x)
    if len(v) < 12:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def nights(conn, since=None):
    """One row per night (the day's longest main sleep), newest first, with the daily scores."""
    rows = conn.execute(MAIN_SLEEP_SQL.format(where="AND day >= ?" if since else ""), (since,) if since else ()).fetchall()
    best = {}
    for r in rows:
        best.setdefault(r["day"], json.loads(r["data"]))
    score = lambda kind: {r["day"]: json.loads(r["data"]).get("score") for r in conn.execute(  # noqa: E731
        "SELECT day, data FROM oura_docs WHERE kind = ?" + (" AND day >= ?" if since else ""), (kind, since) if since else (kind,))}
    ss, rs = score("daily_sleep"), score("daily_readiness")
    out = []
    for day in sorted(best, reverse=True):
        d = best[day]
        h = lambda k: round(d[k] / 3600, 2) if d.get(k) is not None else None  # noqa: E731
        out.append({"day": day, "bedtime_start": d.get("bedtime_start"), "bedtime_end": d.get("bedtime_end"),
                    "sleep_h": h("total_sleep_duration"), "in_bed_h": h("time_in_bed"), "deep_h": h("deep_sleep_duration"),
                    "rem_h": h("rem_sleep_duration"), "light_h": h("light_sleep_duration"), "awake_h": h("awake_time"),
                    "efficiency": d.get("efficiency"), "latency_min": round(d["latency"] / 60) if d.get("latency") is not None else None,
                    "rhr": d.get("lowest_heart_rate"), "avg_hr": d.get("average_heart_rate"), "hrv": d.get("average_hrv"),
                    "hrv_late": late_hrv(d),
                    "breath": d.get("average_breath"),
                    "temp_dev": (d.get("readiness") or {}).get("temperature_deviation"),
                    "sleep_score": ss.get(day), "readiness": rs.get(day)})
    return out


def status(conn):
    n = nights(conn, (date.today() - timedelta(days=14)).isoformat())
    return {"configured": configured(), "connected": connected(), "last": db.last_run(conn, "oura"),
            "count": conn.execute("SELECT COUNT(*) FROM oura_docs WHERE kind = 'sleep'").fetchone()[0],
            "latest": n[0] if n else None, "redirect": config.OURA_REDIRECT}
