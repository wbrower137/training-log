-- training-log store. One SQLite file; every table is plain enough to read
-- with the sqlite3 command line or any analysis tool.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

-- One row per strength session (a template run on a given day).
CREATE TABLE IF NOT EXISTS strength_sessions (
  id          TEXT PRIMARY KEY,            -- e.g. 2026-12-09-A
  date        TEXT NOT NULL,               -- local date, YYYY-MM-DD
  template    TEXT,                        -- A, B, Full, or the source's name
  started_at  TEXT,                        -- ISO 8601 UTC
  finished_at TEXT,
  updated_at  TEXT NOT NULL,               -- last edit on the phone; newer wins
  warmup      TEXT,                        -- JSON array of warm-up items ticked
  swaps       TEXT,                        -- JSON object {planned: used}
  note        TEXT,
  app_state   TEXT,                        -- JSON the phone app keeps with the session (extra sets)
  source      TEXT NOT NULL DEFAULT 'log'  -- log | fitbod | gymlog
);
CREATE INDEX IF NOT EXISTS strength_sessions_date ON strength_sessions(date);

-- One row per set. Weight is per side for dumbbells, total for barbells.
CREATE TABLE IF NOT EXISTS strength_sets (
  session_id       TEXT NOT NULL REFERENCES strength_sessions(id) ON DELETE CASCADE,
  exercise         TEXT NOT NULL,          -- exercise key actually done
  planned_exercise TEXT,                   -- template key when swapped
  set_no           INTEGER NOT NULL,
  weight_lb        REAL,
  reps             INTEGER,
  seconds          INTEGER,
  rir              REAL,                   -- reps in reserve
  pain_site        TEXT,                   -- body site, e.g. knee_left, low_back (see server.PAIN_SITES)
  pain_score       INTEGER,                -- 0-5
  assist           TEXT,                   -- band used for assistance or resistance, e.g. blue/medium
  is_warmup        INTEGER NOT NULL DEFAULT 0,
  logged_at        TEXT,
  PRIMARY KEY (session_id, exercise, set_no)
);
CREATE INDEX IF NOT EXISTS strength_sets_exercise ON strength_sets(exercise);

-- One row per completed Peloton workout (rides and anything else Peloton logs).
CREATE TABLE IF NOT EXISTS peloton_workouts (
  id             TEXT PRIMARY KEY,
  start_time     INTEGER,                  -- unix seconds, UTC
  end_time       INTEGER,
  local_date     TEXT,
  discipline     TEXT,                     -- cycling, strength, stretching, ...
  title          TEXT,
  instructor     TEXT,
  ride_id        TEXT,
  duration_s     INTEGER,
  ftp            REAL,                     -- FTP Peloton had on file for this workout
  avg_power      REAL,
  max_power      REAL,
  work_kj        REAL,
  avg_cadence    REAL,
  avg_resistance REAL,
  avg_hr         REAL,
  max_hr         REAL,
  best_60s_w     REAL,
  best_180s_w    REAL,
  best_300s_w    REAL,
  best_1200s_w   REAL,
  calories       REAL,
  distance_mi    REAL,
  n_samples      INTEGER NOT NULL DEFAULT 0,
  fetched_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS peloton_workouts_date ON peloton_workouts(local_date);

-- 1-second samples. t is seconds since pedaling started.
CREATE TABLE IF NOT EXISTS peloton_samples (
  workout_id  TEXT NOT NULL REFERENCES peloton_workouts(id) ON DELETE CASCADE,
  t           INTEGER NOT NULL,
  power       REAL,
  cadence     REAL,
  resistance  REAL,
  speed       REAL,
  heart_rate  REAL,
  segment     TEXT,
  PRIMARY KEY (workout_id, t)
) WITHOUT ROWID;

-- Exactly what Peloton returned, zlib-compressed JSON, so the samples can be
-- re-derived if the parser ever turns out to be wrong.
-- Workouts in Peloton's history that Peloton didn't record (for example, imported from
-- Apple Health). Kept as ids only, so the sync doesn't fetch them again.
CREATE TABLE IF NOT EXISTS peloton_skipped (
  id      TEXT PRIMARY KEY,
  reason  TEXT NOT NULL,
  seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS peloton_raw (
  workout_id TEXT NOT NULL,
  kind       TEXT NOT NULL,                -- workout | performance_graph
  body       BLOB NOT NULL,
  PRIMARY KEY (workout_id, kind)
);

-- Small JSON documents the phone app edits: gear (bar and plates), templates, bands.
CREATE TABLE IF NOT EXISTS settings (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- Zone seconds per ride at a given FTP, so metrics don't re-scan every sample on each export.
-- Heart-rate measures per ride (metrics.ride_hr), cached per max heart rate (0 = none set).
CREATE TABLE IF NOT EXISTS ride_hr (
  workout_id TEXT NOT NULL,
  max_hr     INTEGER NOT NULL,
  data       TEXT NOT NULL,              -- JSON: hr_z2_s, hr_hard_s, ef, hr_band, drift
  PRIMARY KEY (workout_id, max_hr)
);

CREATE TABLE IF NOT EXISTS ride_zones (
  workout_id TEXT NOT NULL,
  ftp        REAL NOT NULL,
  vo2_s      INTEGER NOT NULL,
  z2_s       INTEGER NOT NULL,
  PRIMARY KEY (workout_id, ftp)
);

-- Heart rate recordings from the phone's Cardio app (yard work, walks: anything off the bike).
CREATE TABLE IF NOT EXISTS hr_sessions (
  id          TEXT PRIMARY KEY,            -- the app's recording id
  started_at  TEXT NOT NULL,               -- ISO 8601 with offset
  ended_at    TEXT NOT NULL,
  local_date  TEXT NOT NULL,               -- YYYY-MM-DD on the phone when it started
  activity    TEXT NOT NULL,
  device      TEXT,                        -- the strap's Bluetooth name, e.g. M7-12345
  note        TEXT,
  app_max_hr  INTEGER,                     -- the max HR the app had; zones use the gym log's setting first
  n_samples   INTEGER NOT NULL,
  avg_hr      REAL,
  peak_hr     INTEGER,
  received_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS hr_sessions_date ON hr_sessions (local_date);

CREATE TABLE IF NOT EXISTS hr_samples (
  session_id TEXT NOT NULL,
  t_ms       INTEGER NOT NULL,             -- milliseconds since started_at
  bpm        INTEGER NOT NULL,
  rr_ms      TEXT,                         -- beat-to-beat intervals sent with this sample, space-separated
  contact    INTEGER,                      -- 1 skin contact, 0 none, NULL not reported
  PRIMARY KEY (session_id, t_ms)
);

-- Withings scale weigh-ins: one row per measure type per group (a group is one weigh-in).
-- Values are SI as Withings sends them (kg, %, bpm, m/s); type numbers are Withings' meastype codes.
CREATE TABLE IF NOT EXISTS body_measures (
  grpid       INTEGER NOT NULL,
  type        INTEGER NOT NULL,
  measured_at INTEGER NOT NULL,            -- unix seconds
  local_date  TEXT NOT NULL,
  value       REAL NOT NULL,
  attrib      INTEGER,                     -- 0 = measured by the device and assigned to you
  device      TEXT,
  PRIMARY KEY (grpid, type)
);
CREATE INDEX IF NOT EXISTS body_measures_date ON body_measures (local_date);

-- Oura ring documents, kept whole as Oura sends them (forge/oura.py): kind is the API collection
-- (sleep, daily_sleep, daily_readiness, daily_activity, workout, daily_spo2, daily_stress).
CREATE TABLE IF NOT EXISTS oura_docs (
  kind       TEXT NOT NULL,
  id         TEXT NOT NULL,
  day        TEXT NOT NULL,
  data       TEXT NOT NULL,              -- JSON
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (kind, id)
);
CREATE INDEX IF NOT EXISTS oura_docs_day ON oura_docs (kind, day);

CREATE TABLE IF NOT EXISTS sync_runs (
  id          INTEGER PRIMARY KEY,
  source      TEXT NOT NULL,               -- peloton | withings | oura | export | backup
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  ok          INTEGER,
  new_items   INTEGER,
  message     TEXT
);
