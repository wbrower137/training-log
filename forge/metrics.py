"""Weekly metrics with fixed definitions (docs/metrics.md). Same data in, same numbers out.

  python -m forge.metrics          # print the last 8 weeks

Weeks run Monday to Sunday in TL_TZ. Every number here is recomputed from the store
on each export; nothing is carried over from a previous run.
"""
import json
import math
import re
import sys
from datetime import date, timedelta

from . import oura, config, db, hr
from .sync_peloton import per_second

KG_LB = 2.2046226218
# Weekly body columns: column -> (Withings meastype, multiplier). Each is the mean of the week's readings.
BODY_COLS = {
    "weight_lb": (1, KG_LB), "body_fat_pct": (6, 1), "fat_mass_lb": (8, KG_LB), "lean_mass_lb": (5, KG_LB),
    "muscle_mass_lb": (76, KG_LB), "water_lb": (77, KG_LB), "bone_lb": (88, KG_LB), "visceral_fat": (170, 1),
    "standing_hr": (11, 1), "vascular_age": (155, 1), "eda_score": (196, 1), "bmr_kcal": (226, 1),
    "metabolic_age": (227, 1), "bp_sys": (10, 1), "bp_dia": (9, 1)}
# Weekly sleep columns from Oura nights: column -> (night field, decimals). Means over the week's nights.
SLEEP_COLS = {"sleep_h": ("sleep_h", 2), "deep_h": ("deep_h", 2), "rem_h": ("rem_h", 2), "sleep_eff": ("efficiency", 0),
              "sleep_score": ("sleep_score", 0), "readiness": ("readiness", 0), "sleep_rhr": ("rhr", 1),
              "sleep_hrv": ("hrv", 1), "breath": ("breath", 1)}
MAIN_LIFTS = ("squat", "bench", "rdl", "dbrow", "landminepress", "hipthrust")
E1RM_MAX_REPS = 10            # sets above this overstate the estimate and are ignored
PAIN_SITES = ("low_back", "shoulder_left", "shoulder_right")
BIG3 = ("McGill curl-up", "Side plank", "Bird dog")
RIDE_MIN_S = 20 * 60          # a ride counts toward the week from 20 minutes
VO2_FLOOR = 1.06              # x FTP, on 30-second average power
VO2_MIN_EFFORT_S = 120        # an effort counts from 2 minutes ...
VO2_SESSION_S = 8 * 60        # ... and 8 minutes of such efforts make a VO2 session
Z2 = (0.56, 0.75)             # x FTP, on 30-second average power
SMOOTH_S = 30
# Heart-rate measures on rides (ride_hr):
HR_Z2 = (0.65, 0.75)          # x max HR: zone 2 (Peloton's heart-rate zones)
HR_HARD = 0.75                # x max HR and above: zone 3 or harder
STEADY_SKIP_S = 10 * 60       # efficiency and drift leave out the first 10 minutes (warm-up, heart rate catching up)
STEADY_MIN_S = 30 * 60        # ... and need a ride of 30 minutes or more
BAND_W = (150, 175)           # heart rate at this power: 2-minute average power in the band ...
BAND_LAG_S = 120              # ... (heart rate lags power, so it's compared with the preceding 2 minutes)
BAND_MIN_S = 300              # ... with at least 5 minutes in the band
EST_FTP = 0.95                # estimated FTP = 95% of the best 20-minute power ...
EST_FTP_WEEKS = 6             # ... over the last 6 weeks
FTP_STALE = 1.10              # the FTP in use looks too high when it's more than 10% above the estimate ...
FTP_SETTLE_DAYS = 42          # ... and has been in use this long; a newer FTP isn't judged yet, because the
                              # estimate is only a floor until a hard 20 minutes has been ridden
FTP_LOW = 1.05                # the FTP in use is too low when the estimate is more than 5% above it
STALL_WEEKS = 6

GROUPS = {
    "legs": {"squat", "frontsquat", "goblet", "splitsquat", "stepup", "revlunge", "speedsquat", "squatjump", "faststepup"},
    "hinge": {"rdl", "dbrdl", "slrdl", "goodmorning", "hipthrust", "dbhipthrust", "slhipthrust", "backext", "ballback"},
    "push": {"bench", "dbbench", "inclinedb", "pushup", "cgpushup", "fastpushup", "plyopush", "landminepress", "ohp",
             "dbpress", "arnold", "dip", "benchdip"},
    "pull": {"pullup", "chinup", "negpullup", "bandpulldown", "row", "chestrow", "dbrow", "landminerow", "invertedrow",
             "reardelt", "facepull", "pullapart", "ytraise"},
    "arms": {"curl", "hammer", "inclinecurl", "bandcurl", "skull", "ohext", "kickback"},
    "calves": {"calf", "slcalf", "seatedcalf"},
    "core": {"sideplank", "curlup", "deadbug", "birddog", "pallof", "kneeraise", "hangknee", "suitcase", "suitcasehold",
             "farmer", "farmerhold", "hang", "flexhang"},
}
# Imported exercises outside the library are grouped by words in their Fitbod name (first match wins).
NAME_RULES = [
    ("calves", r"calf"), ("arms", r"curl|tricep|skull|kickback"), ("pull", r"row|pull|pulldown|rear delt|reverse fly|face"),
    ("hinge", r"deadlift|hip thrust|bridge|good morning|back extension|superman|kickback"),
    ("legs", r"squat|lunge|step up|bound|leg extension"), ("push", r"press|push up|fly|dip|raise|punch"),
    ("core", r"crunch|plank|leg raise|knee raise|dead bug|twist|kick|climber|heel touch|pull-in|hold|bear"),
    ("hips", r"abduction|adduction|clam|hydrant|lateral walk|side step|hip flex"),
]


def group_of(key, fitbod_names):
    for g, keys in GROUPS.items():
        if key in keys:
            return g
    name = (fitbod_names.get(key) or key).lower()
    for g, pat in NAME_RULES:
        if re.search(pat, name):
            return g
    return "other"


def week_start(d: str) -> str:
    x = date.fromisoformat(d)
    return (x - timedelta(days=x.weekday())).isoformat()


def ride_zones(samples, ftp):
    """(vo2_seconds, z2_seconds) from 1-second power, smoothed over 30 s."""
    if not ftp or not samples:
        return 0, 0
    grid = per_second({t: p for t, p in samples if p is not None})
    if len(grid) < SMOOTH_S:
        return 0, 0
    smooth, run = [], sum(grid[:SMOOTH_S])
    smooth.append(run / SMOOTH_S)
    for i in range(SMOOTH_S, len(grid)):
        run += grid[i] - grid[i - SMOOTH_S]
        smooth.append(run / SMOOTH_S)
    vo2 = streak = 0
    for p in smooth + [0.0]:
        if p >= VO2_FLOOR * ftp:
            streak += 1
        else:
            if streak >= VO2_MIN_EFFORT_S:
                vo2 += streak
            streak = 0
    z2 = sum(1 for p in smooth if Z2[0] * ftp <= p <= Z2[1] * ftp)
    return vo2, z2


def _median(v):
    v = sorted(v)
    return None if not v else v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2


def ride_hr(samples, max_hr, duration_s):
    """Heart-rate measures of one ride from 1-second (t, power, heart_rate) samples:
    hr_z2_s / hr_hard_s: seconds in heart-rate zone 2 / zone 3 and up (needs max_hr);
    ef: normalized power / mean heart rate after the first 10 minutes (rides of 30 min+);
    hr_band: median heart rate while the preceding 2-minute power is 150-175 W (5 min+ of it);
    drift: % fall in power per heartbeat from the first half to the second half of the steady part."""
    hrs = [(t, h) for t, _, h in samples if h]
    out = {"hr_z2_s": 0, "hr_hard_s": 0, "ef": None, "hr_band": None, "drift": None}
    if not hrs:
        return out
    hgrid = per_second({t: h for t, h in hrs})
    if max_hr:
        # Zone edges are whole bpm, fraction x max rounded down, as Peloton shows them.
        z2_lo, z2_hi, hard = (math.floor(f * max_hr + 1e-9) for f in (HR_Z2[0], HR_Z2[1], HR_HARD))
        out["hr_z2_s"] = sum(1 for h in hgrid if z2_lo <= h < z2_hi)
        out["hr_hard_s"] = sum(1 for h in hgrid if h >= hard)
    pgrid = per_second({t: p for t, p, _ in samples if p is not None})
    n = min(len(pgrid), len(hgrid))
    if n < BAND_LAG_S:
        return out
    # Heart rate at a fixed power.
    run, band = sum(pgrid[:BAND_LAG_S]), []
    for i in range(BAND_LAG_S, n):
        if BAND_W[0] <= run / BAND_LAG_S <= BAND_W[1] and hgrid[i] > 0:
            band.append(hgrid[i])
        run += pgrid[i] - pgrid[i - BAND_LAG_S]
    if len(band) >= BAND_MIN_S:
        out["hr_band"] = round(_median(band), 1)
    # Efficiency and drift on the steady part of longer rides.
    if (duration_s or 0) >= STEADY_MIN_S and n > STEADY_SKIP_S + 600:
        p, h = pgrid[STEADY_SKIP_S:n], hgrid[STEADY_SKIP_S:n]
        if sum(1 for x in h if x > 0) >= 0.8 * len(h):
            s30, run = [], sum(p[:SMOOTH_S])
            for i in range(SMOOTH_S, len(p)):
                s30.append(run / SMOOTH_S)
                run += p[i] - p[i - SMOOTH_S]
            np_ = (sum(x ** 4 for x in s30) / len(s30)) ** 0.25 if s30 else 0
            hv = [x for x in h if x > 0]
            if np_ and hv:
                out["ef"] = round(np_ / (sum(hv) / len(hv)), 3)
            half = len(p) // 2
            def ratio(pp, hh):
                hh2 = [x for x in hh if x > 0]
                return (sum(pp) / len(pp)) / (sum(hh2) / len(hh2)) if pp and hh2 else None
            a, b = ratio(p[:half], h[:half]), ratio(p[half:], h[half:])
            if a and b:
                out["drift"] = round((a / b - 1) * 100, 1)
    return out


def ftp_setting(conn):
    row = conn.execute("SELECT value FROM settings WHERE key = 'ftp'").fetchone()
    try:
        v = float(json.loads(row["value"])) if row else None
    except (TypeError, ValueError):
        v = None
    return v if v and v > 0 else None


def rides(conn):
    """One row per Peloton cycling workout with its zone seconds."""
    ftp_fixed = ftp_setting(conn)
    max_hr = hr.setting_max_hr(conn)
    out = []
    for w in conn.execute("SELECT id, local_date, title, duration_s, ftp, best_180s_w, best_1200s_w, work_kj FROM peloton_workouts "
                          "WHERE discipline = 'cycling' ORDER BY start_time, id").fetchall():
        ftp = ftp_fixed or w["ftp"]
        vo2 = z2 = 0
        if ftp:
            hit = conn.execute("SELECT vo2_s, z2_s FROM ride_zones WHERE workout_id = ? AND ftp = ?", (w["id"], ftp)).fetchone()
            if hit:
                vo2, z2 = hit["vo2_s"], hit["z2_s"]
            else:
                samples = conn.execute("SELECT t, power FROM peloton_samples WHERE workout_id = ? ORDER BY t",
                                       (w["id"],)).fetchall()
                vo2, z2 = ride_zones([(r["t"], r["power"]) for r in samples], ftp)
                with db.write_lock:
                    conn.execute("INSERT OR REPLACE INTO ride_zones (workout_id, ftp, vo2_s, z2_s) VALUES (?, ?, ?, ?)",
                                 (w["id"], ftp, vo2, z2))
                    conn.commit()
        key = int(max_hr or 0)
        hit = conn.execute("SELECT data FROM ride_hr WHERE workout_id = ? AND max_hr = ?", (w["id"], key)).fetchone()
        if hit:
            hm = json.loads(hit["data"])
        else:
            samples = conn.execute("SELECT t, power, heart_rate FROM peloton_samples WHERE workout_id = ? ORDER BY t",
                                   (w["id"],)).fetchall()
            hm = ride_hr([(r["t"], r["power"], r["heart_rate"]) for r in samples], max_hr, w["duration_s"])
            with db.write_lock:
                conn.execute("INSERT OR REPLACE INTO ride_hr (workout_id, max_hr, data) VALUES (?, ?, ?)", (w["id"], key, json.dumps(hm)))
                conn.commit()
        out.append({"id": w["id"], "local_date": w["local_date"], "title": w["title"], "duration_s": w["duration_s"],
                    "ftp_used": ftp, "vo2_s": vo2, "z2_s": z2, "vo2_session": int(vo2 >= VO2_SESSION_S),
                    "best_180s_w": w["best_180s_w"], "best_1200s_w": w["best_1200s_w"], "work_kj": w["work_kj"], **hm})
    return out


DEFAULT_PLAN = {"days": ["Z2", "A", "Z2", "B", "Rest", "Full", "Z2"], "rideMin": 45}   # same as the app's


def week_plan(conn):
    """Targets from the week plan: lift days, ride days, ride days x ride length."""
    row = conn.execute("SELECT value FROM settings WHERE key = 'weekplan'").fetchone()
    try:
        p = json.loads(row["value"]) if row else DEFAULT_PLAN
        days, ride_min = list(p["days"]), int(p.get("rideMin") or 45)
    except (TypeError, ValueError, KeyError):
        days, ride_min = DEFAULT_PLAN["days"], DEFAULT_PLAN["rideMin"]
    lifts = sum(d in ("A", "B", "Full") for d in days)
    rides_ = sum(d in ("Z2", "Intervals") for d in days)
    return {"lifts": lifts, "rides": rides_, "ride_min": rides_ * ride_min}


def daily(conn, days=14, through=None):
    """The same figures as weekly(), one row per day for the last `days` days ending `through`
    (default today), each with "day" (and "week" set to the same date, so the gym log's charts
    take either). Week-level judgements (estimated FTP, FTP check, week plan, stalled lifts) are
    left out: they need whole weeks."""
    return weekly(conn, through=through or date.today().isoformat(), bucket=lambda d: d[:10], days=days)


def weekly(conn, through=None, bucket=None, days=None):
    key = bucket or week_start
    names = json.loads((conn.execute("SELECT value FROM meta WHERE key = 'fitbod_names'").fetchone() or ["{}"])[0])
    weeks = {}

    def wk(d):
        k = key(d)
        if k not in weeks:
            weeks[k] = {"week": k, "strength_sessions": 0, "big3_sessions": 0, "hard_sets": 0,
                        **{f"sets_{g}": 0 for g in list(GROUPS) + ["hips", "other"]},
                        **{f"e1rm_{x}": None for x in MAIN_LIFTS},
                        **{f"pain_{p}": 0 for p in PAIN_SITES}, "pain_other": 0,
                        "rides": 0, "ride_min": 0, "vo2_sessions": 0, "vo2_min": 0, "z2_min": 0,
                        "ride_z2_min": 0, "ride_z2_pwr_min": 0, "ride_hard_min": 0, "ride_kj": 0,
                        "ride_ef": None, "ride_hr_band": None, "ride_drift": None, "ftp_used": None, "est_ftp": None, "ftp_stale": 0, "ftp_check": None, "ftp_since": None,
                        "hr_sessions": 0, "hr_min": 0, "hr_z2_min": 0,
                        "best_180s_w": None, "best_1200s_w": None,
                        "weigh_ins": 0, "bp_readings": 0, **{k: None for k in BODY_COLS},
                        "nights": 0, **{k: None for k in SLEEP_COLS}}
        return weeks[k]

    # While Fitbod and this logger run side by side, a day logged in both counts once: this logger's copy.
    logged_days = {r[0] for r in conn.execute("SELECT DISTINCT date FROM strength_sessions WHERE source = 'log'")}
    # Test sessions (testing mode on the phone) never count.
    for s in conn.execute("SELECT id, date, warmup, source FROM strength_sessions "
                          "WHERE source IN ('log', 'fitbod') ORDER BY date").fetchall():
        if s["source"] == "fitbod" and s["date"] in logged_days:
            continue
        sets = conn.execute("SELECT exercise, weight_lb, reps, pain_site FROM strength_sets "
                            "WHERE session_id = ? AND is_warmup = 0", (s["id"],)).fetchall()
        if not sets:
            continue
        row = wk(s["date"])
        row["strength_sessions"] += 1
        warm = json.loads(s["warmup"] or "[]")
        if all(any(w.startswith(b) for w in warm) for b in BIG3):
            row["big3_sessions"] += 1
        for x in sets:
            row["hard_sets"] += 1
            row[f"sets_{group_of(x['exercise'], names)}"] += 1
            if x["exercise"] in MAIN_LIFTS and x["weight_lb"] and x["reps"] and x["reps"] <= E1RM_MAX_REPS:
                e = round(x["weight_lb"] * (1 + x["reps"] / 30.0), 1)
                k = f"e1rm_{x['exercise']}"
                row[k] = e if row[k] is None else max(row[k], e)
            if x["pain_site"]:
                row[f"pain_{x['pain_site']}" if x["pain_site"] in PAIN_SITES else "pain_other"] += 1

    max_hr = hr.setting_max_hr(conn)
    per_week = {}
    all_rides = rides(conn)
    # When each FTP came into use: the first ride of the latest unbroken run with that value.
    ftp_runs = []
    for r in all_rides:
        if r["ftp_used"] and (not ftp_runs or ftp_runs[-1][1] != r["ftp_used"]):
            ftp_runs.append((r["local_date"], r["ftp_used"]))
    for r in all_rides:
        if not r["local_date"] or (r["duration_s"] or 0) < RIDE_MIN_S:
            continue
        row = wk(r["local_date"])
        row["rides"] += 1
        row["ride_min"] += round((r["duration_s"] or 0) / 60)
        row["vo2_sessions"] += r["vo2_session"]
        row["vo2_min"] += round(r["vo2_s"] / 60)
        row["ride_z2_pwr_min"] += round(r["z2_s"] / 60)
        row["ride_z2_min"] += round(r["hr_z2_s"] / 60)
        row["ride_hard_min"] += round(r["hr_hard_s"] / 60)
        # Zone 2 counts by heart rate once a max heart rate is set; until then, by power.
        row["z2_min"] += round((r["hr_z2_s"] if max_hr else r["z2_s"]) / 60)
        row["ride_kj"] += round(r["work_kj"] or 0)
        if r["ftp_used"]:
            row["ftp_used"] = r["ftp_used"]
        pw = per_week.setdefault(row["week"], {"ef": [], "hr_band": [], "drift": []})
        for k in pw:
            if r.get(k) is not None:
                pw[k].append(r[k])
        for k in ("best_180s_w", "best_1200s_w"):
            if r[k] is not None:
                row[k] = r[k] if row[k] is None else max(row[k], r[k])

    # Heart rate recordings from the Cardio app add their zone 2 time (by heart rate) to the week's z2_min.
    for s in hr.sessions(conn):
        row = wk(s["local_date"])
        row["hr_sessions"] += 1
        row["hr_min"] += round(s["duration_s"] / 60)
        row["hr_z2_min"] += round(s["z2_s"] / 60)
        row["z2_min"] += round(s["z2_s"] / 60)

    # Withings weigh-ins: the week's mean of each reading, in pounds and percent.
    body = {}
    types = sorted({t for t, _ in BODY_COLS.values()})
    for r in conn.execute(f"SELECT type, local_date, value FROM body_measures WHERE type IN ({','.join(map(str, types))})"):
        body.setdefault(key(r["local_date"]), {}).setdefault(r["type"], []).append(r["value"])
    for k, b in body.items():
        row = wk(k)
        row["weigh_ins"] = len(b.get(1, []))
        row["bp_readings"] = len(b.get(10, []))
        for col, (t, scale) in BODY_COLS.items():
            if b.get(t):
                row[col] = round(sum(b[t]) / len(b[t]) * scale, 1)

    # Oura: one night per day (the main sleep); weekly means.
    by = {}
    for n in oura.nights(conn):
        by.setdefault(key(n["day"]), []).append(n)
    for k, ns in by.items():
        row = wk(k)
        row["nights"] = len(ns)
        for col, (field, dp) in SLEEP_COLS.items():
            v = [n[field] for n in ns if n.get(field) is not None]
            if v:
                row[col] = round(sum(v) / len(v), dp)

    if days:
        end = date.fromisoformat(through)
        out = []
        for i in range(days - 1, -1, -1):
            row = wk((end - timedelta(days=i)).isoformat())
            pw = per_week.get(row["week"], {})
            for col, k, dp in (("ride_ef", "ef", 3), ("ride_hr_band", "hr_band", 1), ("ride_drift", "drift", 1)):
                m = _median(pw.get(k, []))
                row[col] = None if m is None else round(m, dp)
            row["day"] = row["week"]
            out.append(row)
        return out
    if not weeks:
        return []
    # Fill empty weeks so gaps show up as zeros, not as missing rows.
    first = date.fromisoformat(min(weeks))
    last = date.fromisoformat(week_start(through or max(weeks)))
    d = first
    while d <= last:
        wk(d.isoformat())
        d += timedelta(days=7)
    rows = [weeks[k] for k in sorted(weeks)]
    plan = week_plan(conn)
    for i, row in enumerate(rows):
        pw = per_week.get(row["week"], {})
        for col, k, dp in (("ride_ef", "ef", 3), ("ride_hr_band", "hr_band", 1), ("ride_drift", "drift", 1)):
            m = _median(pw.get(k, []))
            row[col] = None if m is None else round(m, dp)
        best = [r["best_1200s_w"] for r in rows[max(0, i - EST_FTP_WEEKS + 1):i + 1] if r["best_1200s_w"]]
        row["est_ftp"] = round(EST_FTP * max(best)) if best else None
        # The estimate comes from rides that may not have been all-out, so it is a floor. Above the
        # FTP in use it proves the FTP too low; below, it only says the FTP is unproven, and calls it
        # too high once that FTP has been in use for FTP_SETTLE_DAYS without a ride to back it.
        wk_end = (date.fromisoformat(row["week"]) + timedelta(days=6)).isoformat()
        since = next((d for d, f in reversed(ftp_runs) if d <= wk_end), None)
        row["ftp_since"] = since
        f, e = row["ftp_used"], row["est_ftp"]
        check = None
        if f and e:
            if e > FTP_LOW * f:
                check = "low"
            elif f > FTP_STALE * e:
                settled = since and (date.fromisoformat(wk_end) - date.fromisoformat(since)).days >= FTP_SETTLE_DAYS
                check = "high" if settled else "unproven"
        row["ftp_check"] = check
        row["ftp_stale"] = int(check in ("high", "low"))
        # The week against the week plan (settings `weekplan`; the app's default plan until one is saved).
        row["minimum_week"] = int(row["strength_sessions"] >= plan["lifts"] and row["rides"] >= plan["rides"])
        row["full_week"] = int(row["minimum_week"] and row["ride_min"] >= plan["ride_min"])
        window = rows[max(0, i - STALL_WEEKS + 1):i + 1]
        stalled = []
        for lift in MAIN_LIFTS:
            vals = [r[f"e1rm_{lift}"] for r in window if r[f"e1rm_{lift}"] is not None]
            if len(window) == STALL_WEEKS and len(vals) >= 3 and max(vals) <= vals[0]:
                stalled.append(lift)
        row["stalled_lifts"] = " ".join(stalled)
    return rows


def main():
    rows = weekly(db.connect(config.DB_PATH))
    keys = ["week", "strength_sessions", "big3_sessions", "hard_sets", "rides", "vo2_sessions", "z2_min",
            "e1rm_squat", "e1rm_bench", "minimum_week", "stalled_lifts"]
    print("\t".join(keys))
    for r in rows[-8:]:
        print("\t".join("" if r[k] is None else str(r[k]) for k in keys))
    return 0


if __name__ == "__main__":
    sys.exit(main())
