"""Unified local store for health data pulled from WHOOP and Apple Health.

Both sources overlap on some concepts (heart rate, sleep, workouts) but
neither is simply a superset of the other -- WHOOP has recovery/strain
concepts Apple Health doesn't, Apple Health has raw step/activity data
WHOOP doesn't surface the same way. Rather than trying to silently merge
overlapping records into one fake "canonical" row (a real, hard, error-prone
problem), every row keeps an explicit `source` column and both sources'
data for the same real-world event (e.g. the same night's sleep) can
legitimately both exist as separate rows. Downstream consumers (brief.py,
tools/) make an explicit, documented precedence choice (prefer WHOOP for
sleep/recovery/strain since it's purpose-built for that; prefer Apple
Health for step count and other quantity metrics WHOOP doesn't track) --
that choice is visible in code, not hidden inside a merge algorithm.

Stored at ~/.cadence/cadence.db, chmod 0600, gitignored -- same "local
personal data, owner-only permissions" pattern as stacks' ~/.stacks/index.json.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Iterable

DEFAULT_DB_PATH = Path.home() / ".cadence" / "cadence.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sleep (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    duration_seconds REAL,
    performance_percent REAL,
    efficiency_percent REAL,
    light_seconds REAL,
    deep_seconds REAL,
    rem_seconds REAL,
    awake_seconds REAL,
    respiratory_rate REAL,
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS recovery (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    date TEXT NOT NULL,
    recovery_score_percent REAL,
    hrv_rmssd_milli REAL,
    resting_heart_rate REAL,
    spo2_percent REAL,
    skin_temp_celsius REAL,
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS workouts (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    activity_type TEXT,
    duration_seconds REAL,
    strain REAL,
    calories REAL,
    avg_heart_rate REAL,
    max_heart_rate REAL,
    distance_meters REAL,
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS daily_metrics (
    source TEXT NOT NULL,
    metric_name TEXT NOT NULL,
    date TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT,
    PRIMARY KEY (source, metric_name, date)
);

CREATE INDEX IF NOT EXISTS idx_sleep_start ON sleep(start_time);
CREATE INDEX IF NOT EXISTS idx_recovery_date ON recovery(date);
CREATE INDEX IF NOT EXISTS idx_workouts_start ON workouts(start_time);
CREATE INDEX IF NOT EXISTS idx_daily_metrics_date ON daily_metrics(metric_name, date);
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Opens (creating if needed) the local health-data store. Real personal
    data lives here -- parent dir created if missing, file restricted to
    owner read/write only (0600), same as stacks' index.json pattern.

    `path` defaults to the CURRENT value of module-level DEFAULT_DB_PATH,
    resolved here at call time -- deliberately NOT `path=DEFAULT_DB_PATH`
    in the signature, which would bind that value once at function
    *definition* time (import time) and silently ignore any later
    reassignment of `store.DEFAULT_DB_PATH` (e.g. test monkeypatching).
    That exact bug shipped once during this project's own development:
    a test that reassigned `store.DEFAULT_DB_PATH` before calling
    `connect()` still silently wrote to the real `~/.cadence/cadence.db`
    on the dev machine, because the stale bound default won. Caught by
    `tests/test_tools.py::test_tools_never_touch_real_default_db_path`
    after the fact -- don't revert this pattern back to a bound default."""
    if path is None:
        path = DEFAULT_DB_PATH
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.exists()
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    conn.commit()
    if is_new or oct(os.stat(path).st_mode)[-3:] != "600":
        os.chmod(path, 0o600)
    return conn


def _row_id(source: str, source_id: str) -> str:
    return f"{source}:{source_id}"


def upsert_sleep(conn: sqlite3.Connection, source: str, source_id: str, **fields: Any) -> None:
    """Idempotent -- re-importing/re-syncing the same record updates it in
    place rather than duplicating, so `import-apple-health`/`sync` are safe
    to run repeatedly."""
    row_id = _row_id(source, source_id)
    raw_json = json.dumps(fields.pop("raw", None)) if "raw" in fields else fields.get("raw_json")
    conn.execute(
        """
        INSERT INTO sleep (id, source, source_id, start_time, end_time, duration_seconds,
            performance_percent, efficiency_percent, light_seconds, deep_seconds,
            rem_seconds, awake_seconds, respiratory_rate, raw_json)
        VALUES (:id, :source, :source_id, :start_time, :end_time, :duration_seconds,
            :performance_percent, :efficiency_percent, :light_seconds, :deep_seconds,
            :rem_seconds, :awake_seconds, :respiratory_rate, :raw_json)
        ON CONFLICT(id) DO UPDATE SET
            start_time=excluded.start_time, end_time=excluded.end_time,
            duration_seconds=excluded.duration_seconds,
            performance_percent=excluded.performance_percent,
            efficiency_percent=excluded.efficiency_percent,
            light_seconds=excluded.light_seconds, deep_seconds=excluded.deep_seconds,
            rem_seconds=excluded.rem_seconds, awake_seconds=excluded.awake_seconds,
            respiratory_rate=excluded.respiratory_rate, raw_json=excluded.raw_json
        """,
        {
            "id": row_id,
            "source": source,
            "source_id": source_id,
            "start_time": fields.get("start_time"),
            "end_time": fields.get("end_time"),
            "duration_seconds": fields.get("duration_seconds"),
            "performance_percent": fields.get("performance_percent"),
            "efficiency_percent": fields.get("efficiency_percent"),
            "light_seconds": fields.get("light_seconds"),
            "deep_seconds": fields.get("deep_seconds"),
            "rem_seconds": fields.get("rem_seconds"),
            "awake_seconds": fields.get("awake_seconds"),
            "respiratory_rate": fields.get("respiratory_rate"),
            "raw_json": raw_json,
        },
    )


def upsert_recovery(conn: sqlite3.Connection, source: str, source_id: str, **fields: Any) -> None:
    row_id = _row_id(source, source_id)
    raw_json = json.dumps(fields.pop("raw", None)) if "raw" in fields else fields.get("raw_json")
    conn.execute(
        """
        INSERT INTO recovery (id, source, source_id, date, recovery_score_percent,
            hrv_rmssd_milli, resting_heart_rate, spo2_percent, skin_temp_celsius, raw_json)
        VALUES (:id, :source, :source_id, :date, :recovery_score_percent,
            :hrv_rmssd_milli, :resting_heart_rate, :spo2_percent, :skin_temp_celsius, :raw_json)
        ON CONFLICT(id) DO UPDATE SET
            date=excluded.date, recovery_score_percent=excluded.recovery_score_percent,
            hrv_rmssd_milli=excluded.hrv_rmssd_milli,
            resting_heart_rate=excluded.resting_heart_rate,
            spo2_percent=excluded.spo2_percent, skin_temp_celsius=excluded.skin_temp_celsius,
            raw_json=excluded.raw_json
        """,
        {
            "id": row_id,
            "source": source,
            "source_id": source_id,
            "date": fields.get("date"),
            "recovery_score_percent": fields.get("recovery_score_percent"),
            "hrv_rmssd_milli": fields.get("hrv_rmssd_milli"),
            "resting_heart_rate": fields.get("resting_heart_rate"),
            "spo2_percent": fields.get("spo2_percent"),
            "skin_temp_celsius": fields.get("skin_temp_celsius"),
            "raw_json": raw_json,
        },
    )


def upsert_workout(conn: sqlite3.Connection, source: str, source_id: str, **fields: Any) -> None:
    row_id = _row_id(source, source_id)
    raw_json = json.dumps(fields.pop("raw", None)) if "raw" in fields else fields.get("raw_json")
    conn.execute(
        """
        INSERT INTO workouts (id, source, source_id, start_time, end_time, activity_type,
            duration_seconds, strain, calories, avg_heart_rate, max_heart_rate,
            distance_meters, raw_json)
        VALUES (:id, :source, :source_id, :start_time, :end_time, :activity_type,
            :duration_seconds, :strain, :calories, :avg_heart_rate, :max_heart_rate,
            :distance_meters, :raw_json)
        ON CONFLICT(id) DO UPDATE SET
            start_time=excluded.start_time, end_time=excluded.end_time,
            activity_type=excluded.activity_type, duration_seconds=excluded.duration_seconds,
            strain=excluded.strain, calories=excluded.calories,
            avg_heart_rate=excluded.avg_heart_rate, max_heart_rate=excluded.max_heart_rate,
            distance_meters=excluded.distance_meters, raw_json=excluded.raw_json
        """,
        {
            "id": row_id,
            "source": source,
            "source_id": source_id,
            "start_time": fields.get("start_time"),
            "end_time": fields.get("end_time"),
            "activity_type": fields.get("activity_type"),
            "duration_seconds": fields.get("duration_seconds"),
            "strain": fields.get("strain"),
            "calories": fields.get("calories"),
            "avg_heart_rate": fields.get("avg_heart_rate"),
            "max_heart_rate": fields.get("max_heart_rate"),
            "distance_meters": fields.get("distance_meters"),
            "raw_json": raw_json,
        },
    )


def upsert_daily_metric(
    conn: sqlite3.Connection, source: str, metric_name: str, date: str, value: float, unit: str | None = None
) -> None:
    """Daily metrics are stored pre-aggregated (one row per source/metric/day)
    -- Apple Health emits many small same-day records for things like step
    count, so the importer sums same-day values before calling this rather
    than storing thousands of raw increments."""
    conn.execute(
        """
        INSERT INTO daily_metrics (source, metric_name, date, value, unit)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(source, metric_name, date) DO UPDATE SET value=excluded.value, unit=excluded.unit
        """,
        (source, metric_name, date, value, unit),
    )


def bulk_upsert_daily_metrics(conn: sqlite3.Connection, rows: Iterable[tuple[str, str, str, float, str | None]]) -> None:
    conn.executemany(
        """
        INSERT INTO daily_metrics (source, metric_name, date, value, unit)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(source, metric_name, date) DO UPDATE SET value=excluded.value, unit=excluded.unit
        """,
        list(rows),
    )


def get_sleep(conn: sqlite3.Connection, start_date: str, end_date: str, source: str | None = None) -> list[sqlite3.Row]:
    query = "SELECT * FROM sleep WHERE start_time >= ? AND start_time <= ?"
    params: list[Any] = [start_date, end_date]
    if source:
        query += " AND source = ?"
        params.append(source)
    query += " ORDER BY start_time DESC"
    return conn.execute(query, params).fetchall()


def get_recovery(conn: sqlite3.Connection, start_date: str, end_date: str, source: str | None = None) -> list[sqlite3.Row]:
    query = "SELECT * FROM recovery WHERE date >= ? AND date <= ?"
    params: list[Any] = [start_date, end_date]
    if source:
        query += " AND source = ?"
        params.append(source)
    query += " ORDER BY date DESC"
    return conn.execute(query, params).fetchall()


def get_workouts(conn: sqlite3.Connection, start_date: str, end_date: str, source: str | None = None) -> list[sqlite3.Row]:
    query = "SELECT * FROM workouts WHERE start_time >= ? AND start_time <= ?"
    params: list[Any] = [start_date, end_date]
    if source:
        query += " AND source = ?"
        params.append(source)
    query += " ORDER BY start_time DESC"
    return conn.execute(query, params).fetchall()


def get_daily_metric(conn: sqlite3.Connection, metric_name: str, start_date: str, end_date: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM daily_metrics WHERE metric_name = ? AND date >= ? AND date <= ? ORDER BY date ASC",
        (metric_name, start_date, end_date),
    ).fetchall()
