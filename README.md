# training-log

A self-hosted training log for one person: strength sessions logged on a phone, Peloton rides pulled at 1-second resolution, and a fixed set of metrics computed from both.

Nothing here depends on a vendor at run time. The code runs on a home Linux server ("forge"), the data lives in one SQLite file plus plain CSV exports, and every piece can be replaced without touching the others.

## Layers

| Layer | What it does | Where |
|---|---|---|
| Capture | Phone logging page for lifting; Peloton puller for completed rides; Oura later | `app/`, `sync/` |
| Transport | Phone saves every set locally first and syncs to forge when reachable (home Wi-Fi or Tailscale) | `app/` |
| Store | One SQLite file on forge; nightly Borg backup; CSV/JSON export pushed to a private data repo | `server/`, `export/` |
| Analyze | Metrics with written definitions, recomputed after each sync; reviews read the metrics, not the raw data | `metrics/` |

## Status

| Stage | Contents | State |
|---|---|---|
| 1 | Store, Peloton puller (1-second samples, full-history backfill), CSV export to the private data repo, nightly snapshot, health pings | Built |
| 2 | Phone logger: templates you can edit, exercise library with swaps and form cues, offline-first sync, pain button, assisted/unassisted marker for pull-ups, load suggestions ([rules](docs/progression.md)); Fitbod history import | Built |
| 3 | Weekly metrics with written [definitions](docs/metrics.md), exported after every change; [review](docs/review.md) inputs and format | Built |
| 4 | Supersets laid out by round, set timers and chimes, close-out with a set-by-set check against forge; Progress charts for every lift, weekly History, Status with the build stamp | Built |
| 5 | Heart rate recordings off the bike: the Cardio iPhone app ([`ios/`](ios/README.md)) records a Bluetooth strap with the phone locked and uploads to forge; zone 2 time joins the weekly total | First version |
| 6 | Trends dashboard by activity (overview, strength, cycling, heart rate, body); Withings scale pulled hourly ([INSTALL step 8](INSTALL.md)) | Built |
| 7 | The app opens on Today: what the week plan says to do today (lift, ride or rest), this week against the plan's targets, and the plan against what was done day by day. Sections: Today · Log · Trends · More; a session started today and not closed out reopens straight into Log | Built |
| 8 | Oura ring pulled hourly ([INSTALL step 9](INSTALL.md)): sleep on Trends, last night against your 4-week average on Today | Built |
| Later | The Cardio app through TestFlight | Not started |

Install: [INSTALL.md](INSTALL.md). The data repository is separate and private; this repository holds code only and never contains training data.

## Layout

| Path | What |
|---|---|
| `forge/schema.sql` | The store's tables |
| `forge/server.py` | HTTP API for the phone, static files, background jobs |
| `forge/peloton.py`, `forge/sync_peloton.py` | Peloton client (standard library only) and the sync |
| `forge/import_fitbod.py` | Fitbod CSV import |
| `forge/metrics.py` | Weekly metrics |
| `forge/export.py` | Deterministic CSV export, commit and push |
| `app/` | The phone logger (`index.html`, `store.js` for storage and the outbox, `progression.js` for load suggestions); More holds Progress, History, Session templates, Settings and Status (`status.html` redirects there). `cam.html` + `camreps.js`: an experimental camera page that counts and times reps with MediaPipe Pose running in the browser (video stays on the phone; the tracker code and model load from cdn.jsdelivr.net and storage.googleapis.com) |
| `docs/` | Progression rules, metric definitions, review format |
| `tests/` | `python3 -m unittest discover -s tests`; `node --test tests/*.cjs`; `node tests/app_smoke.mjs` (needs `npm i --no-save jsdom`) |

Runtime dependencies: Python's standard library, git and ssh. Nothing to `pip install`.

The Peloton endpoints and login flow follow [pylotoncycle](https://github.com/justmedude/pylotoncycle) (BSD-2-Clause).
