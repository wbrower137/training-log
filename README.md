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

Under construction. The data repository is separate and private; this repository holds code only and never contains training data.
