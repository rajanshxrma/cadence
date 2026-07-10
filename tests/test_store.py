"""Real tests for store.py -- a real SQLite file on disk, no mocks."""

import os

from cadence import store


def test_connect_creates_file_with_owner_only_permissions(tmp_path):
    db_path = tmp_path / "sub" / "cadence.db"
    conn = store.connect(db_path)
    conn.close()
    assert db_path.exists()
    assert oct(os.stat(db_path).st_mode)[-3:] == "600"


def test_upsert_sleep_is_idempotent(isolated_db):
    store.upsert_sleep(
        isolated_db, "whoop", "s1", start_time="2026-07-09T23:00:00Z", end_time="2026-07-10T07:00:00Z",
        duration_seconds=28800, performance_percent=80,
    )
    store.upsert_sleep(
        isolated_db, "whoop", "s1", start_time="2026-07-09T23:00:00Z", end_time="2026-07-10T07:05:00Z",
        duration_seconds=29100, performance_percent=92,
    )
    isolated_db.commit()
    rows = store.get_sleep(isolated_db, "2026-01-01", "2026-12-31")
    assert len(rows) == 1
    assert rows[0]["performance_percent"] == 92


def test_get_sleep_filters_by_source(isolated_db):
    store.upsert_sleep(isolated_db, "whoop", "w1", start_time="2026-07-09T23:00:00Z", end_time="2026-07-10T07:00:00Z")
    store.upsert_sleep(isolated_db, "apple_health", "a1", start_time="2026-07-09T22:30:00Z", end_time="2026-07-10T06:30:00Z")
    isolated_db.commit()

    whoop_only = store.get_sleep(isolated_db, "2026-01-01", "2026-12-31", source="whoop")
    assert len(whoop_only) == 1
    assert whoop_only[0]["source"] == "whoop"

    both = store.get_sleep(isolated_db, "2026-01-01", "2026-12-31")
    assert len(both) == 2


def test_daily_metric_upsert_overwrites_same_day(isolated_db):
    store.upsert_daily_metric(isolated_db, "apple_health", "step_count", "2026-07-09", 1000, "count")
    store.upsert_daily_metric(isolated_db, "apple_health", "step_count", "2026-07-09", 8432, "count")
    isolated_db.commit()
    rows = store.get_daily_metric(isolated_db, "step_count", "2026-01-01", "2026-12-31")
    assert len(rows) == 1
    assert rows[0]["value"] == 8432


def test_bulk_upsert_daily_metrics(isolated_db):
    store.bulk_upsert_daily_metrics(
        isolated_db,
        [
            ("apple_health", "step_count", "2026-07-08", 5000, "count"),
            ("apple_health", "step_count", "2026-07-09", 6000, "count"),
        ],
    )
    isolated_db.commit()
    rows = store.get_daily_metric(isolated_db, "step_count", "2026-01-01", "2026-12-31")
    assert len(rows) == 2
    assert [r["date"] for r in rows] == ["2026-07-08", "2026-07-09"]  # ASC order


def test_upsert_recovery_and_workout_round_trip(isolated_db):
    store.upsert_recovery(
        isolated_db, "whoop", "c1", date="2026-07-10", recovery_score_percent=78,
        hrv_rmssd_milli=65.2, resting_heart_rate=52,
    )
    store.upsert_workout(
        isolated_db, "whoop", "w1", start_time="2026-07-09T18:00:00Z", end_time="2026-07-09T18:32:00Z",
        activity_type="running", strain=11.2, calories=310,
    )
    isolated_db.commit()

    recovery = store.get_recovery(isolated_db, "2026-01-01", "2026-12-31")
    assert recovery[0]["recovery_score_percent"] == 78

    workouts = store.get_workouts(isolated_db, "2026-01-01", "2026-12-31")
    assert workouts[0]["activity_type"] == "running"
