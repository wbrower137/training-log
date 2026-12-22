"""Pull completed Peloton workouts into the store at 1-second resolution.

Run by the server every TL_SYNC_MINUTES. The first run walks the whole history;
later runs stop at the first page that holds nothing new. Workouts still in
progress are skipped and picked up on a later run once Peloton marks them
COMPLETE.

  python -m forge.sync_peloton --check   # test the login only
  python -m forge.sync_peloton           # sync now
  python -m forge.sync_peloton --full    # re-walk every page (fills any gaps)
"""
import argparse
import json
import sys
import zlib
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config, db
from .peloton import Peloton, PelotonAuthError, PelotonError

SLUGS = {"output": "power", "cadence": "cadence", "resistance": "resistance",
         "speed": "speed", "heart_rate": "heart_rate"}
BEST_WINDOWS = (60, 180, 300, 1200)


def parse_graph(graph):
    """Performance graph -> list of sample dicts keyed by our column names."""
    if not graph:
        return []
    secs = graph.get("seconds_since_pedaling_start") or []
    series = {}
    for m in graph.get("metrics") or []:
        col = SLUGS.get(m.get("slug"))
        if col:
            series[col] = m.get("values") or []
    segments = []
    for s in graph.get("segment_list") or []:
        try:
            start = int(s["start_time_offset"])
            segments.append((start, start + int(s["length"]), s.get("name")))
        except (KeyError, TypeError, ValueError):
            continue
    rows = []
    for i, t in enumerate(secs):
        if t is None:
            continue
        row = {"t": int(t)}
        for col, vals in series.items():
            v = vals[i] if i < len(vals) else None
            row[col] = float(v) if isinstance(v, (int, float)) else None
        row["segment"] = next((name for a, b, name in segments if a <= t < b), None)
        rows.append(row)
    # Duplicate offsets would break the primary key; keep the last reading.
    return list({r["t"]: r for r in rows}.values())


def per_second(values_by_t, max_fill=5):
    """Values on a 1-second grid. A gap of up to max_fill seconds repeats the
    last reading (covers coarser sampling); a longer gap counts as zero, the way
    a power meter sees you stop pedaling."""
    if not values_by_t:
        return []
    t0, t1 = min(values_by_t), max(values_by_t)
    out, last, last_t = [], 0.0, t0
    for t in range(t0, t1 + 1):
        v = values_by_t.get(t)
        if v is not None:
            last, last_t = v, t
            out.append(v)
        else:
            out.append(last if t - last_t <= max_fill else 0.0)
    return out


def best_mean(values_by_t, window):
    """Best average over `window` consecutive seconds, or None if the ride is shorter."""
    series = per_second(values_by_t)
    if len(series) < window:
        return None
    run = sum(series[:window])
    best = run
    for i in range(window, len(series)):
        run += series[i] - series[i - window]
        best = max(best, run)
    return round(best / window, 1)


def summarize(samples):
    power = {r["t"]: r.get("power") for r in samples if r.get("power") is not None}
    hr = [r["heart_rate"] for r in samples if r.get("heart_rate")]
    cad = [r["cadence"] for r in samples if r.get("cadence") is not None]
    res = [r["resistance"] for r in samples if r.get("resistance") is not None]
    grid = per_second(power)
    out = {
        "avg_power": round(sum(grid) / len(grid), 1) if grid else None,
        "max_power": max(power.values()) if power else None,
        "work_kj": round(sum(grid) / 1000.0, 1) if grid else None,  # J = W x 1 s, summed per second
        "avg_cadence": round(sum(cad) / len(cad), 1) if cad else None,
        "avg_resistance": round(sum(res) / len(res), 1) if res else None,
        "avg_hr": round(sum(hr) / len(hr), 1) if hr else None,
        "max_hr": max(hr) if hr else None,
    }
    for w in BEST_WINDOWS:
        out[f"best_{w}s_w"] = best_mean(power, w)
    return out


def local_date(ts):
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), ZoneInfo(config.TZ)).date().isoformat()


def _num(x):
    return float(x) if isinstance(x, (int, float)) else None


def store_workout(conn, w, graph):
    samples = parse_graph(graph)
    s = summarize(samples)
    ride = w.get("ride") or {}
    instr = ride.get("instructor") or {}
    ov = w.get("overall_summary") or {}
    start, end = w.get("start_time"), w.get("end_time")
    duration = (int(end) - int(start)) if start and end else ride.get("duration")
    row = {
        "id": w["id"],
        "start_time": start,
        "end_time": end,
        "local_date": local_date(start),
        "discipline": w.get("fitness_discipline"),
        "title": ride.get("title") or w.get("name"),
        "instructor": instr.get("name") or w.get("instructor_name"),
        "ride_id": ride.get("id"),
        "duration_s": duration,
        "ftp": _num((w.get("ftp_info") or {}).get("ftp")),
        # Computed from the samples when there are any, so every ride is summarized
        # the same way; Peloton's own summary fills in when there are none.
        "avg_power": s["avg_power"] if s["avg_power"] is not None else _num(ov.get("avg_power")),
        "max_power": s["max_power"] if s["max_power"] is not None else _num(ov.get("max_power")),
        "work_kj": s["work_kj"] if s["work_kj"] is not None else (
            round(_num(w.get("total_work")) / 1000.0, 1) if _num(w.get("total_work")) else None),
        "avg_cadence": s["avg_cadence"] if s["avg_cadence"] is not None else _num(ov.get("avg_cadence")),
        "avg_resistance": s["avg_resistance"] if s["avg_resistance"] is not None else _num(ov.get("avg_resistance")),
        "avg_hr": s["avg_hr"] if s["avg_hr"] is not None else (_num(ov.get("avg_heart_rate")) or None),
        "max_hr": s["max_hr"] if s["max_hr"] is not None else (_num(ov.get("max_heart_rate")) or None),
        "best_60s_w": s["best_60s_w"],
        "best_180s_w": s["best_180s_w"],
        "best_300s_w": s["best_300s_w"],
        "best_1200s_w": s["best_1200s_w"],
        "calories": _num(ov.get("calories")),
        "distance_mi": _num(ov.get("distance")),
        "n_samples": len(samples),
        "fetched_at": db.now_iso(),
    }
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with db.write_lock:
        conn.execute(f"INSERT OR REPLACE INTO peloton_workouts ({cols}) VALUES ({marks})", tuple(row.values()))
        conn.execute("DELETE FROM peloton_samples WHERE workout_id = ?", (w["id"],))
        conn.execute("DELETE FROM ride_zones WHERE workout_id = ?", (w["id"],))
        conn.execute("DELETE FROM ride_hr WHERE workout_id = ?", (w["id"],))
        conn.executemany(
            "INSERT INTO peloton_samples (workout_id, t, power, cadence, resistance, speed, heart_rate, segment) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(w["id"], r["t"], r.get("power"), r.get("cadence"), r.get("resistance"), r.get("speed"),
              r.get("heart_rate"), r.get("segment")) for r in samples],
        )
        for kind, body in (("workout", w), ("performance_graph", graph)):
            if body is not None:
                conn.execute("INSERT OR REPLACE INTO peloton_raw (workout_id, kind, body) VALUES (?, ?, ?)",
                             (w["id"], kind, zlib.compress(json.dumps(body).encode())))
        conn.commit()
    return row


def not_peloton(w):
    """Reason to skip a workout Peloton didn't record itself, or None to keep it."""
    if w.get("is_peloton_originated_workout") is False:
        return "not recorded by Peloton (" + str(w.get("device_type_display_name") or w.get("device_type") or "outside source") + ")"
    if w.get("device_type") == "apple_health":
        return "imported from Apple Health"
    return None


def skip(conn, wid, reason):
    with db.write_lock:
        for t in ("peloton_samples", "ride_zones", "ride_hr"):
            conn.execute(f"DELETE FROM {t} WHERE workout_id = ?", (wid,))
        conn.execute("DELETE FROM peloton_raw WHERE workout_id = ?", (wid,))
        conn.execute("DELETE FROM peloton_workouts WHERE id = ?", (wid,))
        conn.execute("INSERT OR REPLACE INTO peloton_skipped (id, reason, seen_at) VALUES (?, ?, ?)",
                     (wid, reason, db.now_iso()))
        conn.commit()


def drop_stored_outside_workouts(conn, log=print):
    """One-time cleanup of workouts stored before the filter existed."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'peloton_outside_cleanup'").fetchone():
        return 0
    n = 0
    for r in conn.execute("SELECT workout_id, body FROM peloton_raw WHERE kind = 'workout'").fetchall():
        reason = not_peloton(json.loads(zlib.decompress(r["body"])))
        if reason:
            skip(conn, r["workout_id"], reason)
            n += 1
    with db.write_lock:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('peloton_outside_cleanup', ?)", (db.now_iso(),))
        conn.commit()
    if n:
        log(f"peloton: removed {n} stored workouts that Peloton didn't record", flush=True)
    return n


def sync(conn, client, full=False, page_size=50, log=print):
    """Returns the number of workouts added.

    Until one walk has reached the oldest workout, every run walks all pages, so a
    backfill interrupted by a restart or an error picks up where it stopped."""
    drop_stored_outside_workouts(conn, log)
    done = conn.execute("SELECT value FROM meta WHERE key = 'peloton_backfill_done'").fetchone()
    full = full or not done
    added, page, reached_end = 0, 0, False
    while True:
        data = client.workouts_page(page, page_size)
        items = data.get("data") or []
        if not items:
            reached_end = True
            break
        page_had_new = False
        for item in items:
            wid = item.get("id")
            if not wid or item.get("status") != "COMPLETE":
                continue  # still in progress, or abandoned without finishing
            if conn.execute("SELECT 1 FROM peloton_workouts WHERE id = ? UNION SELECT 1 FROM peloton_skipped WHERE id = ?",
                            (wid, wid)).fetchone():
                continue
            page_had_new = True
            reason = not_peloton(item)
            if reason:
                skip(conn, wid, reason)
                continue
            detail = client.workout(wid)
            reason = not_peloton(detail)
            if reason:
                skip(conn, wid, reason)
                continue
            try:
                graph = client.performance_graph(wid, every_n=1)
            except PelotonError as e:
                if e.status not in (404, 400):
                    raise
                graph = None  # some workout types have no graph
            store_workout(conn, detail, graph)
            added += 1
            if added % 25 == 0:
                log(f"peloton: {added} new workouts so far (page {page + 1} of {data.get('page_count', '?')})", flush=True)
        page += 1
        page_count = data.get("page_count")
        if page_count is not None and page >= int(page_count):
            reached_end = True
            break
        if not full and not page_had_new:
            break
    if reached_end and not done:
        with db.write_lock:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('peloton_backfill_done', ?)", (db.now_iso(),))
            conn.commit()
        log(f"peloton: history backfill complete ({added} workouts this run)", flush=True)
    return added


def run_once(conn, full=False):
    """Sync with bookkeeping; returns (ok, added, message)."""
    run = db.start_run(conn, "peloton")
    try:
        client = Peloton(config.PELOTON_AUTH)
        added = sync(conn, client, full=full)
        db.finish_run(conn, run, True, added, f"{added} new workout(s)")
        return True, added, f"{added} new workout(s)"
    except (PelotonAuthError, PelotonError, OSError, KeyError, ValueError) as e:
        db.finish_run(conn, run, False, 0, f"{type(e).__name__}: {e}")
        return False, 0, f"{type(e).__name__}: {e}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="test the login and exit")
    ap.add_argument("--full", action="store_true", help="re-walk every page")
    args = ap.parse_args(argv)
    if args.check:
        try:
            me = Peloton(config.PELOTON_AUTH).me()
        except (PelotonAuthError, PelotonError) as e:
            print(f"Login failed: {e}", file=sys.stderr)
            return 1
        print(f"Logged in as {me.get('username')}; Peloton reports {me.get('total_workouts')} workouts.")
        return 0
    conn = db.connect(config.DB_PATH)
    ok, added, msg = run_once(conn, full=args.full)
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
