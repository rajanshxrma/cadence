"""Real tests for brief.py's health_context() -- seeded against a real
SQLite store with dates relative to "now" (not hardcoded past dates), so
these stay correct no matter when the suite runs."""

from datetime import datetime, timedelta, timezone

from cadence import brief, store


def test_health_context_with_full_whoop_data(isolated_db):
    now = datetime.now(timezone.utc)
    store.upsert_sleep(
        isolated_db, "whoop", "s1", start_time=(now - timedelta(hours=8)).isoformat(), end_time=now.isoformat(),
        duration_seconds=25200, performance_percent=88, efficiency_percent=91, rem_seconds=6300, deep_seconds=4800,
    )
    store.upsert_recovery(
        isolated_db, "whoop", "c1", date=now.date().isoformat(),
        recovery_score_percent=72, hrv_rmssd_milli=58, resting_heart_rate=54,
    )
    store.upsert_workout(
        isolated_db, "whoop", "w1", start_time=(now - timedelta(hours=20)).isoformat(),
        end_time=(now - timedelta(hours=19, minutes=30)).isoformat(),
        activity_type="whoop_sport_1", strain=11.2, calories=340, duration_seconds=1800,
    )
    isolated_db.commit()

    context = brief.health_context(isolated_db)
    assert "WHOOP" in context
    assert "72%" in context  # recovery score
    assert "strain 11.2" in context
    assert "No recent sleep data" not in context


def test_health_context_falls_back_to_apple_health_vitals_when_no_whoop_recovery(isolated_db):
    now = datetime.now(timezone.utc)
    store.upsert_sleep(
        isolated_db, "apple_health", "s1", start_time=(now - timedelta(hours=7)).isoformat(), end_time=now.isoformat(),
        duration_seconds=21600, efficiency_percent=85,
    )
    store.upsert_daily_metric(isolated_db, "apple_health", "resting_heart_rate_bpm", now.date().isoformat(), 58)
    store.upsert_daily_metric(isolated_db, "apple_health", "hrv_sdnn_ms", now.date().isoformat(), 39)
    isolated_db.commit()

    context = brief.health_context(isolated_db)
    assert "Apple Health" in context
    assert "No WHOOP recovery score available" in context
    assert "RHR 58bpm" in context
    # Must NOT claim a WHOOP-style recovery percentage exists
    assert "Recovery (WHOOP)" not in context


def test_health_context_with_no_data_at_all(isolated_db):
    context = brief.health_context(isolated_db)
    assert "No recent sleep data" in context
    assert "No recovery or vitals data available" in context
    assert "No workouts logged" in context


def test_health_context_prefers_whoop_sleep_for_same_night(isolated_db):
    """When both sources report a session for roughly the same night,
    WHOOP must win (see brief.py's module docstring for why)."""
    now = datetime.now(timezone.utc)
    store.upsert_sleep(
        isolated_db, "whoop", "w1", start_time=(now - timedelta(hours=8)).isoformat(), end_time=now.isoformat(),
        duration_seconds=25200, performance_percent=90,
    )
    store.upsert_sleep(
        isolated_db, "apple_health", "a1", start_time=(now - timedelta(hours=7, minutes=45)).isoformat(),
        end_time=now.isoformat(), duration_seconds=24000,
    )
    isolated_db.commit()

    sleep, source = brief._latest_sleep(isolated_db)
    assert source == "whoop"


def test_trend_computes_delta_percent(isolated_db):
    now = datetime.now(timezone.utc)
    for i in range(7):
        d = (now - timedelta(days=i)).date().isoformat()
        store.upsert_daily_metric(isolated_db, "apple_health", "step_count", d, 9000)
    for i in range(7, 14):
        d = (now - timedelta(days=i)).date().isoformat()
        store.upsert_daily_metric(isolated_db, "apple_health", "step_count", d, 6000)
    isolated_db.commit()

    result = brief._trend(isolated_db, "step_count", window_days=7)
    assert result["recent_avg"] == 9000
    assert result["prior_avg"] == 6000
    assert abs(result["delta_percent"] - 50.0) < 0.01


def test_trend_returns_none_with_no_data(isolated_db):
    assert brief._trend(isolated_db, "step_count") is None
