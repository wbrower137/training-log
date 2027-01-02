"""Heart rate recordings from the phone's Cardio app: storage, zones, and the API's work.

A recording is one session of any activity (yard work, a walk) with a strap's heart rate
about once a second and the beat-to-beat (RR) intervals the strap sent with it.

Zones follow Peloton's five, as a fraction of max heart rate:
  Z1 < 65%, Z2 65-75%, Z3 75-85%, Z4 85-95%, Z5 >= 95%.
Each zone starts at its fraction of max rounded down, as Peloton shows them: at a max of 180,
Z1 <= 116, Z2 117-134, Z3 135-152, Z4 153-170, Z5 >= 171.
Max heart rate comes from the gym log's setting (settings key "maxhr"); a recording made
before that was set falls back to the value the app had. Time inside a Peloton ride is left
out of the zones, so a ride recorded both ways isn't counted twice.
"""
import json
import math
import re
from datetime import date, datetime, timedelta

from . import db

HR_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ZONE_TOP = (0.65, 0.75, 0.85, 0.95)   # upper edges of zones 1-4, as a fraction of max HR
GAP_CAP_S = 5                         # a sample counts until the next one, but at most this long
MAX_SAMPLES = 100_000                 # about 27 hours at one a second


class BadRecording(ValueError):
    pass


def _iso(s, field):
    if not isinstance(s, str) or len(s) > 40:
        raise BadRecording(f"{field} must be an ISO 8601 time")
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise BadRecording(f"{field} must be an ISO 8601 time") from None


def zone_floors(max_hr):
    """Lowest bpm of zones 2-5: fraction x max, rounded down (Peloton's rule)."""
    return [math.floor(top * max_hr + 1e-9) for top in ZONE_TOP]


def zone_of(bpm, max_hr):
    return 1 + sum(1 for f in zone_floors(max_hr) if bpm >= f)


def save(conn, rid, doc):
    """Store (or replace) one recording. doc is what the app uploads:
    {startedAt, endedAt, localDate, activity, device?, note?, maxHr?, samples: [[t_ms, bpm, [rr_ms...], contact], ...]}
    contact is 1, 0 or null (the strap doesn't report it)."""
    if not HR_ID_RE.match(rid or ""):
        raise BadRecording("bad recording id")
    if not isinstance(doc, dict):
        raise BadRecording("body must be an object")
    start, end = _iso(doc.get("startedAt"), "startedAt"), _iso(doc.get("endedAt"), "endedAt")
    if end < start:
        raise BadRecording("endedAt is before startedAt")
    day = doc.get("localDate")
    if not isinstance(day, str) or not DATE_RE.match(day):
        raise BadRecording("localDate must be YYYY-MM-DD")
    activity = doc.get("activity")
    if not isinstance(activity, str) or not activity.strip() or len(activity) > 60:
        raise BadRecording("activity must be 1-60 characters")
    device = doc.get("device") or None
    note = (doc.get("note") or "")[:2000]
    max_hr = doc.get("maxHr")
    if max_hr is not None and not (isinstance(max_hr, int) and 100 <= max_hr <= 230):
        raise BadRecording("maxHr must be 100-230")
    samples = doc.get("samples")
    if not isinstance(samples, list) or len(samples) > MAX_SAMPLES:
        raise BadRecording("samples must be a list")
    rows, last_t = [], -1
    for s in samples:
        if not (isinstance(s, list) and 2 <= len(s) <= 4):
            raise BadRecording("each sample is [t_ms, bpm, rr_ms, contact]")
        t, bpm = s[0], s[1]
        rr = s[2] if len(s) > 2 and s[2] is not None else []
        contact = s[3] if len(s) > 3 else None
        if not (isinstance(t, int) and t > last_t) or not (isinstance(bpm, int) and 20 <= bpm <= 250):
            raise BadRecording("sample times must increase and bpm be 20-250")
        if not (isinstance(rr, list) and len(rr) <= 12 and all(isinstance(x, (int, float)) and 150 <= x <= 3000 for x in rr)):
            raise BadRecording("rr_ms must be up to 12 intervals of 150-3000 ms")
        if contact not in (None, 0, 1, True, False):
            raise BadRecording("contact must be 1, 0 or null")
        last_t = t
        rows.append((rid, t, bpm, " ".join(f"{x:g}" for x in rr) or None, None if contact is None else int(contact)))
    bpms = [r[2] for r in rows]
    with db.write_lock:
        conn.execute("DELETE FROM hr_samples WHERE session_id = ?", (rid,))
        conn.execute(
            "INSERT OR REPLACE INTO hr_sessions (id, started_at, ended_at, local_date, activity, device, note, app_max_hr, "
            "n_samples, avg_hr, peak_hr, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (rid, start.isoformat(), end.isoformat(), day, activity.strip(), device, note, max_hr, len(rows),
             round(sum(bpms) / len(bpms), 1) if bpms else None, max(bpms) if bpms else None, db.now_iso()))
        conn.executemany("INSERT INTO hr_samples (session_id, t_ms, bpm, rr_ms, contact) VALUES (?, ?, ?, ?, ?)", rows)
        conn.commit()
    return len(rows)


def delete(conn, rid):
    with db.write_lock:
        n = conn.execute("DELETE FROM hr_sessions WHERE id = ?", (rid,)).rowcount
        conn.execute("DELETE FROM hr_samples WHERE session_id = ?", (rid,))
        conn.commit()
    return n


def setting_max_hr(conn):
    row = conn.execute("SELECT value FROM settings WHERE key = 'maxhr'").fetchone()
    try:
        v = json.loads(row["value"]) if row else None
    except ValueError:
        return None
    return int(v) if isinstance(v, (int, float)) and 100 <= v <= 230 else None


def _ride_windows(conn, start_s, end_s):
    return [(r["start_time"], r["end_time"]) for r in conn.execute(
        "SELECT start_time, end_time FROM peloton_workouts WHERE end_time > ? AND start_time < ?", (start_s, end_s))]


def zones(conn, s, max_hr=None):
    """Seconds in each zone for one recording, plus seconds left out (no skin contact, or inside a Peloton ride)."""
    max_hr = max_hr or setting_max_hr(conn) or s["app_max_hr"]
    out = {"max_hr_used": max_hr, **{f"z{i}_s": 0 for i in range(1, 6)}, "no_contact_s": 0, "in_ride_s": 0}
    if not max_hr:
        return out
    t0 = datetime.fromisoformat(s["started_at"]).timestamp()
    rides = _ride_windows(conn, t0, datetime.fromisoformat(s["ended_at"]).timestamp())
    pts = conn.execute("SELECT t_ms, bpm, contact FROM hr_samples WHERE session_id = ? ORDER BY t_ms", (s["id"],)).fetchall()
    secs = {k: 0.0 for k in out if k.endswith("_s")}
    for i, p in enumerate(pts):
        dur = min((pts[i + 1]["t_ms"] - p["t_ms"]) / 1000, GAP_CAP_S) if i + 1 < len(pts) else 1.0
        at = t0 + p["t_ms"] / 1000
        if any(a <= at < b for a, b in rides):
            secs["in_ride_s"] += dur
        elif p["contact"] == 0:
            secs["no_contact_s"] += dur
        else:
            secs[f"z{zone_of(p['bpm'], max_hr)}_s"] += dur
    out.update({k: round(v) for k, v in secs.items()})
    return out


def sessions(conn, since=None, limit=None):
    """Recordings newest first, each with its zone seconds; no samples."""
    q, args = "SELECT * FROM hr_sessions", []
    if since:
        q += " WHERE local_date >= ?"
        args.append(since)
    q += " ORDER BY started_at DESC"
    if limit:
        q += " LIMIT ?"
        args.append(int(limit))
    max_hr = setting_max_hr(conn)
    return [_row(conn, s, max_hr) for s in conn.execute(q, args).fetchall()]


def _row(conn, s, max_hr=None):
    d = {k: s[k] for k in s.keys()}
    d["duration_s"] = round(datetime.fromisoformat(s["ended_at"]).timestamp() - datetime.fromisoformat(s["started_at"]).timestamp())
    d.update(zones(conn, s, max_hr))
    return d


def one(conn, rid):
    s = conn.execute("SELECT * FROM hr_sessions WHERE id = ?", (rid,)).fetchone()
    if not s:
        return None
    d = _row(conn, s)
    d["samples"] = [[r["t_ms"], r["bpm"], [float(x) for x in (r["rr_ms"] or "").split()], r["contact"]]
                    for r in conn.execute("SELECT t_ms, bpm, rr_ms, contact FROM hr_samples WHERE session_id = ? ORDER BY t_ms", (rid,))]
    return d


def activities(conn):
    """Activity names, most recently used first, for the app's picker."""
    return [r[0] for r in conn.execute("SELECT activity FROM hr_sessions GROUP BY activity ORDER BY MAX(started_at) DESC LIMIT 30")]


# ---------- today's zone 2, adjusted for recovery ----------
#
# The rule, and where each part comes from (docs/metrics.md has the full note):
#   * HRV is the median of Oura's 5-minute RMSSD over the second half of the night (oura.late_hrv),
#     falling back to Oura's whole-night average when the series is short. It is analysed as
#     ln(RMSSD), compared as a 7-day average against a rolling 60-day normal range of mean ± 0.5 SD
#     (AIS HRV best-practice guide; Plews; Vesterinen 2016).
#   * Two nights in a row below the 60-day mean − 1 SD count as an acute drop (after Kiviniemi 2007,
#     who eased off after a drop below the 10-day mean − SD or a two-day decline).
#   * Oura readiness is shown but does not decide: it already includes HRV.
#   * The studies change what kind of session is done (easy instead of hard), not the bpm of
#     zone 2. Lowering the zone 2 ceiling by a few beats on poor days is this app's own rule,
#     chosen to keep easy days easy; the shifts below are not from the literature.
SHIFTS = {"normal": (0, 0), "low": (0, -5), "very_low": (-5, -8)}
ADVICE = {
    "normal": "Recovery looks normal. Zone 2 as usual; harder work is fine if planned.",
    "low": "Recovery is below your normal. Keep today easy: zone 2 with a lower ceiling, nothing harder.",
    "very_low": "Recovery is well below your normal. An easy session or rest; keep to the low end of zone 2.",
    "unknown": "Not enough Oura history yet (needs 14 nights in the last 60 days). Using your standard zone 2.",
    "waiting": "Oura hasn't posted last night yet. Using your standard zone 2 until it does.",
}
MIN_BASE_NIGHTS = 14


def z2_band(max_hr):
    """Peloton's zone 2 as whole bpm, e.g. 117-134 at a max of 180 (the same as the gym log's z2Band)."""
    if not max_hr:
        return None
    f = zone_floors(max_hr)
    return [f[0], f[1] - 1]


def night_hrv(n):
    """The HRV the rule uses for one night: second-half median, else Oura's whole-night average."""
    v = n.get("hrv_late") or n.get("hrv")
    return v if v and v > 0 else None


def recovery(nights, max_hr, today):
    """Today's zone 2 from Oura nights (oura.nights rows, any order). today is a date.
    Returns a dict the HR Log app and the gym log show as is."""
    t = today.isoformat()
    rows = sorted((n for n in nights if night_hrv(n) and n["day"] <= t), key=lambda n: n["day"])
    base = z2_band(max_hr)
    out = {"max_hr": max_hr, "z2_base": base, "z2": base, "status": "unknown", "reasons": [], "fresh": False,
           "night": None, "hrv_last": None, "hrv_night_avg": None, "hrv_7d": None, "hrv_normal": None, "readiness": None}
    if rows:
        last = rows[-1]
        out.update(night=last["day"], hrv_last=night_hrv(last), hrv_night_avg=last.get("hrv"),
                   readiness=last.get("readiness"), fresh=last["day"] == t)
    d60 = (today - timedelta(days=60)).isoformat()
    d7 = (today - timedelta(days=7)).isoformat()
    ln60 = [math.log(night_hrv(n)) for n in rows if n["day"] > d60]
    ln7 = [math.log(night_hrv(n)) for n in rows if n["day"] > d7]
    if len(ln60) < MIN_BASE_NIGHTS or len(ln7) < 3:
        out["advice"] = ADVICE["unknown"]
        return out
    mean = sum(ln60) / len(ln60)
    sd = (sum((x - mean) ** 2 for x in ln60) / (len(ln60) - 1)) ** 0.5
    lo, hi = mean - 0.5 * sd, mean + 0.5 * sd
    avg7 = sum(ln7) / len(ln7)
    out.update(hrv_7d=round(math.exp(avg7), 1), hrv_normal=[round(math.exp(lo), 1), round(math.exp(hi), 1)])
    if not out["fresh"]:
        out.update(status="waiting", advice=ADVICE["waiting"])
        return out
    low7 = avg7 < lo
    prev = rows[-2] if len(rows) > 1 and rows[-2]["day"] == (today - timedelta(days=1)).isoformat() else None
    acute = (math.log(night_hrv(rows[-1])) < mean - sd and prev is not None and math.log(night_hrv(prev)) < mean - sd)
    reasons = []
    if low7:
        reasons.append(f"7-day HRV {math.exp(avg7):.0f} ms is below your normal range ({math.exp(lo):.0f}–{math.exp(hi):.0f} ms)")
    if acute:
        reasons.append(f"the last two nights ({night_hrv(prev):.0f} and {night_hrv(rows[-1]):.0f} ms) were well below "
                       f"your 60-day average ({math.exp(mean):.0f} ms)")
    status = "very_low" if (low7 and acute) else "low" if (low7 or acute) else "normal"
    a, b = SHIFTS[status]
    out.update(status=status, reasons=reasons, advice=ADVICE[status],
               z2=[base[0] + a, base[1] + b] if base else None)
    return out
