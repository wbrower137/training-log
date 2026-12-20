"""Weekly metrics with fixed definitions (docs/metrics.md). Same data in, same numbers out.

  python -m forge.metrics          # print the last 8 weeks

Weeks run Monday to Sunday in TL_TZ. Every number here is recomputed from the store
on each export; nothing is carried over from a previous run.
"""
import json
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
    out = []
    for w in conn.execute("SELECT id, local_date, title, duration_s, ftp, best_180s_w, best_1200s_w FROM peloton_workouts "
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
        out.append({"id": w["id"], "local_date": w["local_date"], "title": w["title"], "duration_s": w["duration_s"],
                    "ftp_used": ftp, "vo2_s": vo2, "z2_s": z2, "vo2_session": int(vo2 >= VO2_SESSION_S),
                    "best_180s_w": w["best_180s_w"], "best_1200s_w": w["best_1200s_w"]})
    return out


def weekly(conn, through=None):
    names = json.loads((conn.execute("SELECT value FROM meta WHERE key = 'fitbod_names'").fetchone() or ["{}"])[0])
    weeks = {}

    def wk(d):
        k = week_start(d)
        if k not in weeks:
            weeks[k] = {"week": k, "strength_sessions": 0, "big3_sessions": 0, "hard_sets": 0,
                        **{f"sets_{g}": 0 for g in list(GROUPS) + ["hips", "other"]},
                        **{f"e1rm_{x}": None for x in MAIN_LIFTS},
                        **{f"pain_{p}": 0 for p in PAIN_SITES}, "pain_other": 0,
                        "rides": 0, "ride_min": 0, "vo2_sessions": 0, "vo2_min": 0, "z2_min": 0,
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

    for r in rides(conn):
        if not r["local_date"] or (r["duration_s"] or 0) < RIDE_MIN_S:
            continue
        row = wk(r["local_date"])
        row["rides"] += 1
        row["ride_min"] += round((r["duration_s"] or 0) / 60)
        row["vo2_sessions"] += r["vo2_session"]
        row["vo2_min"] += round(r["vo2_s"] / 60)
        row["z2_min"] += round(r["z2_s"] / 60)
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
        body.setdefault(week_start(r["local_date"]), {}).setdefault(r["type"], []).append(r["value"])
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
        by.setdefault(week_start(n["day"]), []).append(n)
    for k, ns in by.items():
        row = wk(k)
        row["nights"] = len(ns)
        for col, (field, dp) in SLEEP_COLS.items():
            v = [n[field] for n in ns if n.get(field) is not None]
            if v:
                row[col] = round(sum(v) / len(v), dp)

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
    for i, row in enumerate(rows):
        row["minimum_week"] = int(row["strength_sessions"] >= 2 and row["vo2_sessions"] >= 1)
        row["full_week"] = int(row["strength_sessions"] >= 3 and row["rides"] >= 2 and row["vo2_sessions"] >= 1)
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
