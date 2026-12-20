"""Write the store out as CSV files in the private data repo, then commit and push.

Output is deterministic: the same database always produces byte-identical
files, so a commit happens only when something actually changed.

  python -m forge.export            # export, commit, push
  python -m forge.export --no-push  # export and commit only
"""
import argparse
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from . import oura, withings, config, db, hr, metrics

SESSION_COLS = ["id", "date", "template", "started_at", "finished_at", "updated_at", "warmup", "swaps", "note", "source"]
# extras: what the phone recorded beyond the sets, as JSON: ramp sets done, step-up box height (inches).
SESSION_EXTRAS = ("ramps", "box")
SET_COLS = ["date", "session_id", "template", "exercise", "planned_exercise", "set_no", "weight_lb", "reps", "seconds",
            "rir", "pain_site", "pain_score", "assist", "is_warmup", "logged_at", "source"]
WORKOUT_COLS = ["id", "local_date", "start_time", "end_time", "discipline", "title", "instructor", "duration_s", "ftp",
                "avg_power", "max_power", "work_kj", "avg_cadence", "avg_resistance", "avg_hr", "max_hr",
                "best_60s_w", "best_180s_w", "best_300s_w", "best_1200s_w", "calories", "distance_mi", "n_samples"]
SAMPLE_COLS = ["t", "power", "cadence", "resistance", "speed", "heart_rate", "segment"]


def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.1f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))
    return str(v)


def _csv(cols, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow([_fmt(r[c]) for c in cols])
    return buf.getvalue()


def _write_if_changed(path: Path, text: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text() == text:
        return False
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
    return True


def write_files(conn, repo: Path) -> int:
    """Returns how many files changed."""
    changed = 0
    # Test sessions (testing mode on the phone) stay on forge only.
    sessions = []
    for r in conn.execute(f"SELECT {', '.join(SESSION_COLS)}, app_state FROM strength_sessions WHERE source != 'test' ORDER BY date, id"):
        row = {c: r[c] for c in SESSION_COLS}
        try:
            st = json.loads(r["app_state"] or "{}")
        except ValueError:
            st = {}
        extras = {k: st[k] for k in SESSION_EXTRAS if st.get(k)}
        row["extras"] = json.dumps(extras, sort_keys=True, separators=(",", ":")) if extras else ""
        sessions.append(row)
    changed += _write_if_changed(repo / "strength" / "sessions.csv", _csv(SESSION_COLS + ["extras"], sessions))
    sets = conn.execute(
        "SELECT s.date, x.session_id, s.template, x.exercise, x.planned_exercise, x.set_no, x.weight_lb, x.reps, "
        "x.seconds, x.rir, x.pain_site, x.pain_score, x.assist, x.is_warmup, x.logged_at, s.source "
        "FROM strength_sets x JOIN strength_sessions s ON s.id = x.session_id WHERE s.source != 'test' "
        "ORDER BY s.date, x.session_id, x.logged_at, x.exercise, x.set_no"
    ).fetchall()
    changed += _write_if_changed(repo / "strength" / "sets.csv", _csv(SET_COLS, sets))
    workouts = conn.execute(f"SELECT {', '.join(WORKOUT_COLS)} FROM peloton_workouts ORDER BY start_time, id").fetchall()
    changed += _write_if_changed(repo / "cardio" / "workouts.csv", _csv(WORKOUT_COLS, workouts))
    wanted = set()
    for w in workouts:
        if not w["n_samples"]:
            continue
        day = w["local_date"] or "unknown"
        path = repo / "cardio" / "streams" / day[:4] / f"{day}_{w['id'][:8]}.csv"
        wanted.add(path)
        if path.exists():
            continue  # a ride's samples never change once stored; skip re-reading thousands of them
        rows = conn.execute(f"SELECT {', '.join(SAMPLE_COLS)} FROM peloton_samples WHERE workout_id = ? ORDER BY t",
                            (w["id"],)).fetchall()
        changed += _write_if_changed(path, _csv(SAMPLE_COLS, rows))
    for old in (repo / "cardio" / "streams").glob("*/*.csv"):  # workouts since removed from the store
        if old not in wanted:
            old.unlink()
            changed += 1
    recs = hr.sessions(conn)
    if recs:
        cols = ["id", "local_date", "started_at", "ended_at", "duration_s", "activity", "device", "n_samples", "avg_hr",
                "peak_hr", "max_hr_used", "z1_s", "z2_s", "z3_s", "z4_s", "z5_s", "no_contact_s", "in_ride_s", "note"]
        changed += _write_if_changed(repo / "cardio" / "hr_sessions.csv", _csv(cols, sorted(recs, key=lambda r: r["started_at"])))
    kept = set()
    for r in recs:
        path = repo / "cardio" / "hr_streams" / r["local_date"][:4] / f"{r['local_date']}_{r['id'][:8]}.csv"
        kept.add(path)
        rows = conn.execute("SELECT t_ms, bpm, rr_ms, contact FROM hr_samples WHERE session_id = ? ORDER BY t_ms", (r["id"],)).fetchall()
        changed += _write_if_changed(path, _csv(["t_ms", "bpm", "rr_ms", "contact"], rows))
    for old in (repo / "cardio" / "hr_streams").glob("*/*.csv"):
        if old not in kept:
            old.unlink()
            changed += 1
    body = conn.execute("SELECT local_date, measured_at, grpid, type, value FROM body_measures ORDER BY measured_at, grpid, type").fetchall()
    if body:
        rows = [{"local_date": r["local_date"], "measured_at": r["measured_at"], "grpid": r["grpid"], "type": r["type"],
                 "name": withings.NAME.get(r["type"], ""), "value": r["value"]} for r in body]
        changed += _write_if_changed(repo / "body" / "measures.csv", _csv(["local_date", "measured_at", "grpid", "type", "name", "value"], rows))
    for kind in oura.KINDS:
        docs = conn.execute("SELECT data FROM oura_docs WHERE kind = ? ORDER BY day, id", (kind,)).fetchall()
        if docs:
            changed += _write_if_changed(repo / "oura" / f"{kind}.jsonl", "".join(r["data"] + "\n" for r in docs))
    ns = oura.nights(conn)
    if ns:
        changed += _write_if_changed(repo / "oura" / "nights.csv", _csv(list(ns[0]), list(reversed(ns))))
    weeks = metrics.weekly(conn)
    if weeks:
        changed += _write_if_changed(repo / "metrics" / "weekly.csv", _csv(list(weeks[0]), weeks))
    ride_rows = metrics.rides(conn)
    if ride_rows:
        changed += _write_if_changed(repo / "metrics" / "rides.csv", _csv(list(ride_rows[0]), ride_rows))
    for row in conn.execute("SELECT key, value FROM settings ORDER BY key"):
        text = json.dumps(json.loads(row["value"]), indent=2, sort_keys=True) + "\n"
        changed += _write_if_changed(repo / "settings" / f"{row['key']}.json", text)
    return changed


def _git(repo: Path, *args, check=True):
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "forge", "GIT_AUTHOR_EMAIL": "forge@localhost",
        "GIT_COMMITTER_NAME": "forge", "GIT_COMMITTER_EMAIL": "forge@localhost",
    })
    if config.SSH_KEY.exists():
        known = config.SSH_KEY.parent / "known_hosts"
        env["GIT_SSH_COMMAND"] = (f"ssh -i {config.SSH_KEY} -o IdentitiesOnly=yes "
                                  f"-o UserKnownHostsFile={known} -o StrictHostKeyChecking=accept-new")
    return subprocess.run(["git", "-C", str(repo), *args], env=env, check=check, capture_output=True, text=True)


def export(conn, repo=None, push=None):
    """Returns (ok, message)."""
    repo = Path(repo or config.EXPORT_REPO)
    push = config.EXPORT_PUSH if push is None else push
    if not (repo / ".git").exists():
        return False, f"{repo} is not a git clone of the data repo; see INSTALL.md"
    run = db.start_run(conn, "export")
    try:
        if push:
            _git(repo, "pull", "--rebase", "--quiet", check=False)  # in case the README changed upstream
        n = write_files(conn, repo)
        _git(repo, "add", "-A")
        if _git(repo, "diff", "--cached", "--quiet", check=False).returncode == 0:
            msg = "nothing changed"
        else:
            _git(repo, "commit", "-q", "-m", f"Export {db.now_iso()}")
            msg = f"committed {n} changed file(s)"
            if push:
                _git(repo, "push", "-q", "origin", "HEAD")
                msg += " and pushed"
        db.finish_run(conn, run, True, n, msg)
        return True, msg
    except subprocess.CalledProcessError as e:
        msg = f"git {' '.join(e.cmd[3:5])} failed: {(e.stderr or '').strip()[:500]}"
        db.finish_run(conn, run, False, 0, msg)
        return False, msg


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-push", action="store_true")
    args = ap.parse_args(argv)
    ok, msg = export(db.connect(config.DB_PATH), push=not args.no_push and config.EXPORT_PUSH)
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
