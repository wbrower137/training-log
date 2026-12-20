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
# Host names the server answers to, besides any *.ts.net name and loopback (blocks DNS-rebinding requests).
ALLOWED_HOSTS = {h.strip().lower() for h in os.environ.get("TL_ALLOWED_HOSTS", "").split(",") if h.strip()}

SYNC_MINUTES = int(os.environ.get("TL_SYNC_MINUTES", "30"))  # Peloton poll interval
BACKUP_HOUR = int(os.environ.get("TL_BACKUP_HOUR", "1"))     # local hour for the nightly snapshot
EXPORT_PUSH = os.environ.get("TL_EXPORT_PUSH", "1") != "0"   # 0 = commit locally, don't push

# Healthchecks.io (or any URL that accepts a GET ping); empty disables.
HC_PELOTON = os.environ.get("TL_HC_PELOTON", "")
HC_EXPORT = os.environ.get("TL_HC_EXPORT", "")
HC_WITHINGS = os.environ.get("TL_HC_WITHINGS", "")

# Withings scale (forge/withings.py). Leave the id and secret unset to turn it off.
WITHINGS_CLIENT_ID = os.environ.get("TL_WITHINGS_CLIENT_ID", "")
WITHINGS_SECRET = os.environ.get("TL_WITHINGS_SECRET", "")
WITHINGS_AUTH = Path(os.environ.get("TL_WITHINGS_AUTH", str(DATA / "withings_auth.json")))
# The public relay page registered with Withings as the redirect URL (docs/withings/callback.html on GitHub Pages).
WITHINGS_REDIRECT = os.environ.get("TL_WITHINGS_REDIRECT", "")
# Oura ring (forge/oura.py). Leave the id and secret unset to turn it off.
OURA_CLIENT_ID = os.environ.get("TL_OURA_CLIENT_ID", "")
OURA_SECRET = os.environ.get("TL_OURA_SECRET", "")
OURA_AUTH = Path(os.environ.get("TL_OURA_AUTH", str(DATA / "oura_auth.json")))
OURA_REDIRECT = os.environ.get("TL_OURA_REDIRECT", "")
OURA_SCOPES = os.environ.get("TL_OURA_SCOPES", "personal daily heartrate workout session spo2 stress heart_health")
OURA_START = os.environ.get("TL_OURA_START", "2020-01-01")   # first pull reaches back to here
OURA_MINUTES = max(15, int(os.environ.get("TL_OURA_MINUTES", "60")))
HC_OURA = os.environ.get("TL_HC_OURA", "")
WITHINGS_MINUTES = max(10, int(os.environ.get("TL_WITHINGS_MINUTES", "60")))  # Withings asks for no more than every 10 min
