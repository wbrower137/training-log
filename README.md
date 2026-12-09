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
| 1 | Store, Peloton puller (1-second samples, full-history backfill), CSV export to the private data repo, nightly snapshot, health pings, status page | Built; see [INSTALL.md](INSTALL.md) |
| 2 | Phone logger: templates, exercise library with swaps and cues, offline-first sync, pain button, load suggestions | Next |
| 3 | Metrics with written definitions, recomputed after each sync; review inputs | After stage 2 |

The data repository is separate and private; this repository holds code only and never contains training data.

## Layout

| Path | What |
|---|---|
| `forge/schema.sql` | The store's tables |
| `forge/server.py` | HTTP API for the phone, static files, background jobs |
| `forge/peloton.py` | Peloton client (standard library only) |
| `forge/sync_peloton.py` | Pulls completed workouts and their 1-second samples |
| `forge/export.py` | Deterministic CSV export, commit and push |
| `app/` | What the phone loads |
| `tests/` | `python3 -m unittest discover -s tests` (runs against a fake Peloton) |

Runtime dependencies: Python's standard library, git and ssh. Nothing to `pip install`.

The Peloton endpoints and login flow follow [pylotoncycle](https://github.com/justmedude/pylotoncycle) (BSD-2-Clause).
