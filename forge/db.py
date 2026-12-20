"""SQLite connection and small helpers."""
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql")

# SQLite allows one writer at a time; the server's threads share this lock so a
# phone upload and a Peloton sync never fight over the write lock.
write_lock = threading.Lock()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def connect(path, init=True) -> sqlite3.Connection:
    """Open the store; with init, create any missing tables first."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if init:
        conn.executescript(SCHEMA.read_text())
        migrate(conn)
    return conn


# Columns added after a table first shipped; CREATE TABLE IF NOT EXISTS won't add them.
ADDED_COLUMNS = [
    ("strength_sessions", "app_state", "TEXT"),
    ("strength_sets", "assist", "TEXT"),
]


def migrate(conn) -> None:
    for table, col, typ in ADDED_COLUMNS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    conn.commit()


def snapshot(conn, dest) -> None:
    """Consistent copy of the live database (safe while the server is writing)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    out = sqlite3.connect(tmp)
    with out:
        conn.backup(out)
    out.close()
    tmp.replace(dest)


def start_run(conn, source: str) -> int:
    cur = conn.execute("INSERT INTO sync_runs (source, started_at) VALUES (?, ?)", (source, now_iso()))
    conn.commit()
    return cur.lastrowid


def finish_run(conn, run_id: int, ok: bool, new_items: int = 0, message: str = "") -> None:
    conn.execute(
        "UPDATE sync_runs SET finished_at = ?, ok = ?, new_items = ?, message = ? WHERE id = ?",
        (now_iso(), int(ok), new_items, message[:2000], run_id),
    )
    conn.commit()


def last_run(conn, source: str):
    row = conn.execute(
        "SELECT * FROM sync_runs WHERE source = ? AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1", (source,)
    ).fetchone()
    return dict(row) if row else None


def get_meta(conn, key: str):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
