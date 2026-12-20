"""Withings scale: connect once with OAuth, then pull body measurements on a timer.

Setup (INSTALL step 8): create an app at developer.withings.com, register the public relay page
(docs/withings/callback.html, served by GitHub Pages) as its redirect URL, and put the app's
client id and secret in .env as TL_WITHINGS_CLIENT_ID and TL_WITHINGS_SECRET. Then tap
More > Settings > Connect Withings in the gym log.

Why a relay: Withings only redirects to a public https URL that answers HEAD, and forge is reachable
only on the tailnet. Forge puts its own https origin in the OAuth `state`; the relay page forwards the
browser (which is on the tailnet) to forge's /api/withings/callback with the same query string.

Tokens live in data/withings_auth.json (mode 600, kept out of backups like the Peloton token).
The access token lasts 3 hours and is refreshed as needed; every refresh returns a new refresh token,
which replaces the stored one at once (the old one stops working within 8 hours).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config, db

API = "https://wbsapi.withings.net"
AUTHORIZE = "https://account.withings.com/oauth2_user/authorize2"
SCOPE = "user.info,user.metrics"
ORIGIN_RE = re.compile(r"^https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net$")
KG_LB = 2.2046226218

# Measure types this app names; any other type the scale sends is stored too, under its number.
TYPES = {
    1: ("weight_kg", "Weight", "kg"),
    4: ("height_m", "Height", "m"),
    5: ("fat_free_kg", "Fat-free mass", "kg"),
    6: ("fat_pct", "Body fat", "%"),
    8: ("fat_kg", "Fat mass", "kg"),
    9: ("bp_dia", "Diastolic blood pressure", "mmHg"),
    10: ("bp_sys", "Systolic blood pressure", "mmHg"),
    11: ("heart_rate", "Standing heart rate", "bpm"),
    76: ("muscle_kg", "Muscle mass", "kg"),
    77: ("hydration_kg", "Water", "kg"),
    88: ("bone_kg", "Bone mass", "kg"),
    91: ("pwv", "Pulse wave velocity", "m/s"),
    155: ("vascular_age", "Vascular age", "years"),
    167: ("nerve_health", "Nerve health score", ""),
    168: ("ecw_kg", "Extracellular water", "kg"),
    169: ("icw_kg", "Intracellular water", "kg"),
    170: ("visceral_fat", "Visceral fat index", ""),
    196: ("eda_score", "Electrodermal activity score (feet)", ""),
    226: ("bmr_kcal", "Basal metabolic rate", "kcal/day"),
    227: ("metabolic_age", "Metabolic age", "years"),
}
NAME = {t: v[0] for t, v in TYPES.items()}


class WithingsError(Exception):
    pass


class NotConnected(WithingsError):
    pass


_pending = {}          # OAuth state -> expiry time; a sign-in has 10 minutes to come back
_pending_lock = threading.Lock()
_token_lock = threading.Lock()


def configured():
    return bool(config.WITHINGS_CLIENT_ID and config.WITHINGS_SECRET)


def connected():
    return config.WITHINGS_AUTH.exists()


def _b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def start_url(origin):
    """The Withings sign-in URL; `origin` is forge's https address as the browser sees it."""
    if not configured():
        raise WithingsError("TL_WITHINGS_CLIENT_ID and TL_WITHINGS_SECRET aren't set on forge")
    if not ORIGIN_RE.match(origin):
        raise WithingsError(f"open the gym log through its https://….ts.net address to connect (got {origin})")
    state = secrets.token_urlsafe(18) + "." + _b64(origin)
    now = time.time()
    with _pending_lock:
        for k in [k for k, exp in _pending.items() if exp < now]:
            del _pending[k]
        _pending[state] = now + 600
    q = {"response_type": "code", "client_id": config.WITHINGS_CLIENT_ID, "scope": SCOPE,
         "redirect_uri": config.WITHINGS_REDIRECT, "state": state}
    return AUTHORIZE + "?" + urllib.parse.urlencode(q)


def _post(path, params, token=None):
    req = urllib.request.Request(API + path, data=urllib.parse.urlencode(params).encode(), method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=30) as r:
        doc = json.loads(r.read().decode())
    if doc.get("status") != 0:
        raise WithingsError(f"Withings status {doc.get('status')}: {doc.get('error', '')}".strip())
    return doc.get("body") or {}


def _sign(*values):
    return hmac.new(config.WITHINGS_SECRET.encode(), ",".join(values).encode(), hashlib.sha256).hexdigest()


def _signed(params):
    """Fallback when the plain client_secret form is refused: nonce + HMAC signature."""
    ts = str(int(time.time()))
    nonce = _post("/v2/signature", {"action": "getnonce", "client_id": config.WITHINGS_CLIENT_ID, "timestamp": ts,
                                    "signature": _sign("getnonce", config.WITHINGS_CLIENT_ID, ts)})["nonce"]
    p = {k: v for k, v in params.items() if k != "client_secret"}
    p.update(nonce=nonce, signature=_sign(p["action"], p["client_id"], nonce))
    return _post("/v2/oauth2", p)


def _requesttoken(extra):
    p = {"action": "requesttoken", "client_id": config.WITHINGS_CLIENT_ID, "client_secret": config.WITHINGS_SECRET, **extra}
    try:
        return _post("/v2/oauth2", p)
    except WithingsError as e:
        if "status 342" not in str(e) and "status 503" not in str(e):
            raise
        return _signed(p)


def _save(tok):
    auth = {"userid": tok.get("userid"), "access_token": tok["access_token"], "refresh_token": tok["refresh_token"],
            "scope": tok.get("scope"), "expires_at": int(time.time()) + int(tok.get("expires_in", 10800))}
    path = config.WITHINGS_AUTH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(auth, f, indent=2)
    os.replace(tmp, path)
    return auth


def finish(code, state):
    """Exchange the code from the callback for tokens. The code is good for 30 seconds."""
    with _pending_lock:
        exp = _pending.pop(state, None)
    if not exp or exp < time.time():
        raise WithingsError("this sign-in link is unknown or expired; start again from Settings")
    return _save(_requesttoken({"grant_type": "authorization_code", "code": code, "redirect_uri": config.WITHINGS_REDIRECT}))


def access_token():
    with _token_lock:
        if not connected():
            raise NotConnected("not connected")
        auth = json.loads(config.WITHINGS_AUTH.read_text())
        if auth.get("expires_at", 0) - 300 > time.time():
            return auth["access_token"]
        return _save(_requesttoken({"grant_type": "refresh_token", "refresh_token": auth["refresh_token"]}))["access_token"]


def disconnect():
    try:
        config.WITHINGS_AUTH.unlink()
    except FileNotFoundError:
        pass


def store(conn, groups):
    """Upsert measure groups from getmeas; returns how many groups were new."""
    tz = ZoneInfo(config.TZ)
    added = 0
    for g in groups:
        if g.get("category", 1) != 1:     # 2 = a goal the user set, not a measurement
            continue
        ts = int(g["date"])
        day = datetime.fromtimestamp(ts, tz).date().isoformat()
        if not conn.execute("SELECT 1 FROM body_measures WHERE grpid = ? LIMIT 1", (g["grpid"],)).fetchone():
            added += 1
        for m in g.get("measures", []):
            value = m["value"] * 10 ** m["unit"]
            conn.execute("INSERT INTO body_measures (grpid, type, measured_at, local_date, value, attrib, device) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (grpid, type) DO UPDATE SET "
                         "measured_at = excluded.measured_at, local_date = excluded.local_date, value = excluded.value, "
                         "attrib = excluded.attrib, device = excluded.device",
                         (g["grpid"], m["type"], ts, day, round(value, 4), g.get("attrib"), g.get("deviceid")))
    conn.commit()
    return added


def sync(conn):
    token = access_token()
    since = int(db.get_meta(conn, "withings_lastupdate") or 1)
    added, offset = 0, None
    while True:
        p = {"action": "getmeas", "category": 1, "lastupdate": since}
        if offset:
            p["offset"] = offset
        body = _post("/measure", p, token)
        added += store(conn, body.get("measuregrps", []))
        if not body.get("more"):
            break
        offset = body.get("offset")
    if body.get("updatetime"):
        db.set_meta(conn, "withings_lastupdate", str(int(body["updatetime"])))
    return added


def run_once(conn):
    """Returns (ok, added, message); a forge with no Withings setup or no sign-in just skips."""
    if not configured() or not connected():
        return True, 0, "not connected"
    run = db.start_run(conn, "withings")
    try:
        added = sync(conn)
        db.finish_run(conn, run, True, added, f"{added} new weigh-in(s)")
        return True, added, f"{added} new weigh-in(s)"
    except (WithingsError, OSError, KeyError, ValueError) as e:
        db.finish_run(conn, run, False, 0, f"{type(e).__name__}: {e}")
        return False, 0, f"{type(e).__name__}: {e}"


def measures(conn, since=None):
    """Weigh-ins, newest first: one dict per group with each named value."""
    rows = conn.execute("SELECT grpid, type, measured_at, local_date, value FROM body_measures"
                        + (" WHERE local_date >= ?" if since else "") + " ORDER BY measured_at DESC, grpid, type",
                        (since,) if since else ()).fetchall()
    out, by = [], {}
    for r in rows:
        g = by.get(r["grpid"])
        if g is None:
            g = by[r["grpid"]] = {"grpid": r["grpid"], "local_date": r["local_date"], "measured_at": r["measured_at"]}
            out.append(g)
        g[NAME.get(r["type"], f"type_{r['type']}")] = r["value"]
    return out


def status(conn):
    latest = next((m for m in measures(conn) if "weight_kg" in m), None)
    return {"configured": configured(), "connected": connected(), "last": db.last_run(conn, "withings"),
            "count": conn.execute("SELECT COUNT(DISTINCT grpid) FROM body_measures").fetchone()[0],
            "latest": latest, "redirect": config.WITHINGS_REDIRECT}
