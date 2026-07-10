"""Real tests for apple_health.py -- a real synthetic export.zip/export.xml
parsed end-to-end, no mocks. See conftest.py for the fixture data."""

from datetime import datetime, timezone

from cadence import apple_health, store


def test_import_export_from_zip(isolated_db, synthetic_export_zip):
    result = apple_health.import_export(synthetic_export_zip, isolated_db)
    # Two sleep sessions in the fixture: one full night (07-09/07-10) and
    # one isolated segment two days later (07-11/07-12), split by the
    # >2h gap -- see test_group_sleep_sessions_splits_on_gap below.
    assert result["sleep_sessions"] == 2
    assert result["workouts"] == 1
    assert result["daily_metric_points"] == 5  # steps, active energy, RHR, HRV, distance


def test_import_export_from_bare_xml(isolated_db, synthetic_export_xml):
    """The non-.zip code path (a bare export.xml) works the same way."""
    result = apple_health.import_export(synthetic_export_xml, isolated_db)
    assert result["sleep_sessions"] == 2
    assert result["workouts"] == 1


def test_environmental_audio_exposure_is_not_imported(isolated_db, synthetic_export_zip):
    """Confirms the curated allowlist actually filters -- the fixture
    includes an EnvironmentalAudioExposure record that must NOT show up as
    a daily metric."""
    apple_health.import_export(synthetic_export_zip, isolated_db)
    rows = store.get_daily_metric(isolated_db, "environmental_audio_exposure", "2026-01-01", "2026-12-31")
    assert rows == []


def test_sleep_session_stage_totals_are_correct(isolated_db, synthetic_export_zip):
    apple_health.import_export(synthetic_export_zip, isolated_db)
    # End bound must be past 2026-07-10 (not exactly that date) -- stored
    # start_time is a full ISO timestamp like "2026-07-10T03:00:00Z",
    # which sorts *after* the bare date string "2026-07-10" lexically.
    sessions = store.get_sleep(isolated_db, "2026-07-09", "2026-07-11", source="apple_health")
    assert len(sessions) == 1
    session = sessions[0]
    # Core segments: 23:05-00:30 (85min) + 02:20-04:30 (130min) = 215min = 12900s
    assert session["light_seconds"] == 12900.0
    # Deep: 00:30-01:45 = 75min = 4500s
    assert session["deep_seconds"] == 4500.0
    # REM: 04:30-06:50 = 140min = 8400s
    assert session["rem_seconds"] == 8400.0
    # Awake: 01:45-02:20 = 35min = 2100s
    assert session["awake_seconds"] == 2100.0


def test_workout_unit_conversion(isolated_db, synthetic_export_zip):
    apple_health.import_export(synthetic_export_zip, isolated_db)
    workouts = store.get_workouts(isolated_db, "2026-01-01", "2026-12-31")
    w = workouts[0]
    assert w["activity_type"] == "running"
    assert w["duration_seconds"] == 32 * 60
    assert w["calories"] == 310.0
    assert abs(w["distance_meters"] - 2.5 * 1609.344) < 0.01


def test_step_count_is_summed_not_averaged(isolated_db, synthetic_export_zip):
    apple_health.import_export(synthetic_export_zip, isolated_db)
    rows = store.get_daily_metric(isolated_db, "step_count", "2026-01-01", "2026-12-31")
    assert rows[0]["value"] == 120 + 450 + 900


def test_heart_rate_is_averaged_not_summed(isolated_db, synthetic_export_zip):
    """Only one RestingHeartRate record in the fixture, so this mainly
    confirms the metric lands in the AVG bucket and isn't accidentally
    treated as cumulative."""
    apple_health.import_export(synthetic_export_zip, isolated_db)
    rows = store.get_daily_metric(isolated_db, "resting_heart_rate_bpm", "2026-01-01", "2026-12-31")
    assert rows[0]["value"] == 54.0


def test_group_sleep_sessions_splits_on_gap():
    """Two segments more than 2h apart must become two separate sessions,
    not one merged session spanning days."""
    night1_start = datetime(2026, 7, 9, 23, 0, tzinfo=timezone.utc)
    night1_end = datetime(2026, 7, 10, 6, 0, tzinfo=timezone.utc)
    night2_start = datetime(2026, 7, 11, 23, 0, tzinfo=timezone.utc)
    night2_end = datetime(2026, 7, 12, 6, 0, tzinfo=timezone.utc)
    records = [
        (night1_start, night1_end, "HKCategoryValueSleepAnalysisAsleepCore"),
        (night2_start, night2_end, "HKCategoryValueSleepAnalysisAsleepCore"),
    ]
    sessions = apple_health._group_sleep_sessions(records)
    assert len(sessions) == 2


def test_group_sleep_sessions_merges_contiguous_segments():
    """Segments less than 2h apart (normal stage transitions within one
    night) must merge into one session."""
    base = datetime(2026, 7, 9, 23, 0, tzinfo=timezone.utc)
    records = [
        (base, base.replace(hour=23, minute=30), "HKCategoryValueSleepAnalysisAsleepCore"),
        (base.replace(hour=23, minute=31), base.replace(day=10, hour=1), "HKCategoryValueSleepAnalysisAsleepDeep"),
    ]
    sessions = apple_health._group_sleep_sessions(records)
    assert len(sessions) == 1


def test_normalize_activity_type():
    assert apple_health._normalize_activity_type("HKWorkoutActivityTypeRunning") == "running"
    assert (
        apple_health._normalize_activity_type("HKWorkoutActivityTypeTraditionalStrengthTraining")
        == "traditional_strength_training"
    )
