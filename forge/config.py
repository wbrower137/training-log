"""Settings, all from environment variables so the container needs no config file."""
import os
from pathlib import Path

DATA = Path(os.environ.get("TL_DATA", "/data"))
DB_PATH = Path(os.environ.get("TL_DB", str(DATA / "training.sqlite3")))
PELOTON_AUTH = Path(os.environ.get("TL_PELOTON_AUTH", str(DATA / "peloton_auth.json")))
EXPORT_REPO = Path(os.environ.get("TL_EXPORT_REPO", str(DATA / "training-data")))
SSH_KEY = Path(os.environ.get("TL_SSH_KEY", str(DATA / "ssh" / "id_ed25519")))
BACKUP_DIR = Path(os.environ.get("TL_BACKUP_DIR", str(DATA / "backup")))
APP_DIR = Path(os.environ.get("TL_APP_DIR", str(Path(__file__).resolve().parent.parent / "app")))
# Written into the image by forge/buildinfo.py: the commit it was built from.
BUILD_FILE = Path(os.environ.get("TL_BUILD_FILE", str(Path(__file__).resolve().parent.parent / "build.json")))

TZ = os.environ.get("TL_TZ", "America/Chicago")
BIND = os.environ.get("TL_BIND", "0.0.0.0")
PORT = int(os.environ.get("TL_PORT", "8095"))

SYNC_MINUTES = int(os.environ.get("TL_SYNC_MINUTES", "30"))  # Peloton poll interval
BACKUP_HOUR = int(os.environ.get("TL_BACKUP_HOUR", "1"))     # local hour for the nightly snapshot
EXPORT_PUSH = os.environ.get("TL_EXPORT_PUSH", "1") != "0"   # 0 = commit locally, don't push

# Healthchecks.io (or any URL that accepts a GET ping); empty disables.
HC_PELOTON = os.environ.get("TL_HC_PELOTON", "")
HC_EXPORT = os.environ.get("TL_HC_EXPORT", "")
