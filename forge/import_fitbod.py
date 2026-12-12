"""Import a Fitbod "Export Workout Data" CSV into the store.

  python -m forge.import_fitbod /data/training-data/imports/fitbod/WorkoutExport-2026-12-09.csv

Safe to run again: every Fitbod session gets a fixed id (fitbod-<UTC timestamp>) and
is replaced, not duplicated. Cardio rows (rides, walks, runs) are skipped; Peloton's
own 1-second data covers rides. Weights arrive in kilograms per dumbbell and are
stored in pounds, rounded to the nearest half pound.

Exercises that match the logger's library get its keys, so history lines up with
new sessions; the rest get "fb_" + a slug of Fitbod's name and stay in the data.
"""
import argparse
import csv
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, db

KG_TO_LB = 2.2046226218

# Fitbod name -> logger key. Several Fitbod variants map to one key when the
# movement is the same; the band, if any, is recorded separately.
NAME_MAP = {
    "Back Squat": "squat", "Front Squat": "frontsquat", "Dumbbell Goblet Squat": "goblet",
    "Dumbbell Bulgarian Split Squat": "splitsquat", "Dumbbell Step Up": "stepup",
    "Barbell Bench Press": "bench", "Dumbbell Bench Press": "dbbench", "Dumbbell Incline Bench Press": "inclinedb",
    "Romanian Deadlift": "rdl", "Dumbbell Romanian Deadlift": "dbrdl",
    "Dumbbell Hip Thrust": "dbhipthrust", "Incline Back Extension": "backext",
    "Dumbbell Row": "dbrow", "Pull Up": "pullup", "Loop Band Pull Up": "pullup", "Loop Band Wide Grip Pull Up": "pullup",
    "Chin Up": "chinup", "Loop Band Chin Up": "chinup", "Loop Band Negative Pull Up": "negpullup",
    "Handle Band Lat Pulldown": "bandpulldown", "Loop Band Lat Pulldown": "bandpulldown",
    "Single Arm Overhead Press": "ohp", "Dumbbell Shoulder Press": "dbpress", "Standing Dumbbell Shoulder Press": "dbpress",
    "Arnold Dumbbell Press": "arnold", "Dumbbell Rear Delt Raise": "reardelt", "Loop Band Face Pull": "facepull",
    "Dumbbell Bicep Curl": "curl", "Hammer Curls": "hammer", "Incline Dumbbell Curl": "inclinecurl",
    "Handle Band Bicep Curl": "bandcurl",
    "Dumbbell Skullcrusher": "skull", "Dumbbell Kickbacks": "kickback", "Dumbbell Tricep Extension": "ohext",
    "Standing Dumbbell Tricep Extension": "ohext", "Bench Dip": "benchdip", "Dip": "dip",
    "Push Up": "pushup", "Hand Release Push Up": "pushup", "Tricep Push Up": "cgpushup",
    "Standing Dumbbell Calf Raise": "calf", "Single Leg Standing Calf Raise": "slcalf",
    "Seated Dumbbell Calf Raise": "seatedcalf",
    "Farmer's Walk": "farmer", "Dead Bug": "deadbug", "Side Bridge": "sideplank", "Dead Hang": "hang",
    "Vertical Knee Raise": "kneeraise", "Hanging Knee Raise": "hangknee",
}
CARDIO = {"Cycling", "Cycling - Stationary", "Running", "Walking"}
# Lifts loaded on the barbell. Fitbod adds its own bar weight to the plates, so if Fitbod's
# bar setting differs from the real bar, --bar-offset corrects these (real minus Fitbod's).
BARBELL_NAMES = {"Back Squat", "Front Squat", "Romanian Deadlift"}


def is_barbell(name: str) -> bool:
    return name in BARBELL_NAMES or "Barbell" in name


def key_for(name: str) -> str:
    if name in NAME_MAP:
        return NAME_MAP[name]
    return "fb_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:60]


def _f(x):
    try:
        return float(str(x).strip())
    except ValueError:
        return 0.0


def parse(path, bar_offset=0.0):
    """CSV -> {session_id: session dict with sets}. bar_offset (lb) is added to barbell lifts."""
    sessions = {}
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            stamp, name = (row.get("Date") or "").strip(), (row.get("Exercise") or "").strip()
            if not stamp or not name or name in CARDIO:
                continue
            when = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S %z").astimezone(timezone.utc)
            sid = "fitbod-" + when.strftime("%Y-%m-%dT%H%M%SZ")
            s = sessions.setdefault(sid, {
                "id": sid,
                "date": when.astimezone(ZoneInfo(config.TZ)).date().isoformat(),
                "started_at": when.isoformat().replace("+00:00", "Z"),
                "sets": [], "counts": {},
            })
            key = key_for(name)
            n = s["counts"][key] = s["counts"].get(key, 0) + 1
            kg, reps, sec = _f(row.get("Weight(kg)")), int(_f(row.get("Reps"))), _f(row.get("Duration(s)"))
            s["sets"].append({
                "exercise": key, "set_no": n,
                "weight_lb": round((kg * KG_TO_LB + (bar_offset if is_barbell(name) else 0)) * 2) / 2 if kg > 0 else None,
                "reps": reps if reps > 0 or not sec else None,
                "seconds": int(round(sec)) if sec > 0 else None,
                "is_warmup": 1 if str(row.get("isWarmup", "")).strip().lower() == "true" else 0,
                # Pull-ups and chin-ups are always done with the same assistance.
                "assist": "assisted" if key in ("pullup", "chinup") or (key == "negpullup" and "Band" in name) else None,
                "fitbod_name": name,
            })
    return sessions


def load(conn, sessions, band_levels=None):
    """Write parsed sessions; band_levels maps '<session id>|<key>' -> e.g. 'blue/medium'."""
    band_levels = band_levels or {}
    names = {}
    with db.write_lock:
        for s in sessions.values():
            conn.execute(
                "INSERT OR REPLACE INTO strength_sessions (id, date, template, started_at, finished_at, updated_at, "
                "warmup, swaps, note, app_state, source) VALUES (?, ?, 'Fitbod', ?, NULL, ?, '[]', '{}', '', '{}', 'fitbod')",
                (s["id"], s["date"], s["started_at"], s["started_at"]))
            conn.execute("DELETE FROM strength_sets WHERE session_id = ?", (s["id"],))
            for x in s["sets"]:
                assist = band_levels.get(f"{s['id']}|{x['exercise']}", x["assist"])
                conn.execute(
                    "INSERT INTO strength_sets (session_id, exercise, set_no, weight_lb, reps, seconds, is_warmup, "
                    "logged_at, assist) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (s["id"], x["exercise"], x["set_no"], x["weight_lb"], x["reps"], x["seconds"], x["is_warmup"],
                     s["started_at"], assist))
                names[x["exercise"]] = x["fitbod_name"]
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('fitbod_names', ?)",
                     (json.dumps(dict(sorted(names.items()))),))
        conn.commit()
    return sum(len(s["sets"]) for s in sessions.values())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", type=Path)
    ap.add_argument("--bands", type=Path, help="JSON of band levels by '<session id>|<key>'")
    ap.add_argument("--bar-offset", type=float, default=0.0,
                    help="pounds to add to barbell lifts: your real bar minus the bar Fitbod assumed "
                         "(28.5 lb bar logged in Fitbod as 25 lb: 3.5)")
    args = ap.parse_args(argv)
    sessions = parse(args.csv, args.bar_offset)
    bands = json.loads(args.bands.read_text()) if args.bands else None
    n = load(db.connect(config.DB_PATH), sessions, bands)
    print(f"Imported {len(sessions)} Fitbod sessions, {n} sets" +
          (f"; barbell lifts corrected by {args.bar_offset:+g} lb." if args.bar_offset else "."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
