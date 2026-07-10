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


def test_health_context_includes_anomaly_when_baseline_deviates(isolated_db):
    now = datetime.now(timezone.utc)
    store.upsert_sleep(
        isolated_db, "whoop", "s1", start_time=(now - timedelta(hours=8)).isoformat(), end_time=now.isoformat(),
        duration_seconds=25200, performance_percent=88,
    )
    yesterday_date = (now - timedelta(days=1)).date()
    for i, val in enumerate([54.0, 55.0, 56.0, 55.0] * 5):
        d = (yesterday_date - timedelta(days=i)).isoformat()
        store.upsert_recovery(isolated_db, "whoop", f"c{i}", date=d, resting_heart_rate=val)
    store.upsert_recovery(isolated_db, "whoop", "c_today", date=now.date().isoformat(),
                           recovery_score_percent=70, resting_heart_rate=75.0)
    isolated_db.commit()

    context = brief.health_context(isolated_db)
    assert "⚠" in context
    assert "Resting heart rate" in context


def test_health_context_omits_anomaly_section_with_insufficient_history(isolated_db):
    # Reuses the standard fixture from the full-whoop-data test -- only 1
    # day of recovery history, well below MIN_BASELINE_DAYS.
    now = datetime.now(timezone.utc)
    store.upsert_recovery(isolated_db, "whoop", "c1", date=now.date().isoformat(), resting_heart_rate=90.0)
    isolated_db.commit()
    context = brief.health_context(isolated_db)
    assert "⚠" not in context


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
    # Windows are complete days ending at YESTERDAY (today is excluded as
    # an incomplete day -- see _trend's docstring): recent = days 1-7 ago,
    # prior = days 8-14 ago.
    from datetime import date

    today = date.today()
    for i in range(1, 8):
        d = (today - timedelta(days=i)).isoformat()
        store.upsert_daily_metric(isolated_db, "apple_health", "step_count", d, 9000)
    for i in range(8, 15):
        d = (today - timedelta(days=i)).isoformat()
        store.upsert_daily_metric(isolated_db, "apple_health", "step_count", d, 6000)
    isolated_db.commit()

    result = brief._trend(isolated_db, "step_count", window_days=7)
    assert result["recent_avg"] == 9000
    assert result["prior_avg"] == 6000
    assert abs(result["delta_percent"] - 50.0) < 0.01


def test_trend_excludes_today_partial_day(isolated_db):
    """Regression test for a real bug found against live data: today is an
    incomplete day, and counting its partial value as a full day drags the
    recent average down (first live run reported steps 'down 56%', partly
    an artifact of a 3am run). Today's value must not affect the trend."""
    from datetime import date

    today = date.today()
    for i in range(1, 15):
        d = (today - timedelta(days=i)).isoformat()
        store.upsert_daily_metric(isolated_db, "apple_health", "step_count", d, 9000)
    # A tiny partial-day value for today -- must be ignored entirely.
    store.upsert_daily_metric(isolated_db, "apple_health", "step_count", today.isoformat(), 12)
    isolated_db.commit()

    result = brief._trend(isolated_db, "step_count", window_days=7)
    assert result["recent_avg"] == 9000  # unaffected by today's 12 steps
    assert result["delta_percent"] == 0.0


def test_trend_returns_none_with_no_data(isolated_db):
    assert brief._trend(isolated_db, "step_count") is None


def test_dedupe_sleep_rows_drops_apple_health_same_night(isolated_db):
    now = datetime.now(timezone.utc)
    rows = [
        {"source": "whoop", "start_time": (now - timedelta(hours=8)).isoformat()},
        {"source": "apple_health", "start_time": (now - timedelta(hours=7, minutes=30)).isoformat()},
        {"source": "apple_health", "start_time": (now - timedelta(days=3)).isoformat()},
    ]
    deduped = brief.dedupe_sleep_rows(rows)
    # Same-night apple_health row dropped; the apple_health-only night 3
    # days ago (no whoop coverage) survives.
    assert len(deduped) == 2
    assert {r["source"] for r in deduped} == {"whoop", "apple_health"}
    assert all(
        not (r["source"] == "apple_health" and "hours=7" in str(r)) for r in deduped
    )


def test_dedupe_sleep_rows_keeps_everything_when_no_whoop(isolated_db):
    now = datetime.now(timezone.utc)
    rows = [
        {"source": "apple_health", "start_time": (now - timedelta(hours=8)).isoformat()},
        {"source": "apple_health", "start_time": (now - timedelta(days=1, hours=8)).isoformat()},
    ]
    assert brief.dedupe_sleep_rows(rows) == rows
