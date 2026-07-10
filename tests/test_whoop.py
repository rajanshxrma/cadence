"""Real tests for whoop.py's normalization logic against synthetic,
WHOOP-v2-shaped JSON fixtures -- no live token, no network call, matching
this portfolio's "no live credentials in CI" constraint. See whoop.py's
module docstring for why these fixtures are best-documented-effort rather
than captured-from-a-real-account."""

from datetime import date

from cadence import store, whoop


def test_iso_datetime_produces_full_datetime_not_bare_date():
    """Regression test for a real bug found against a live WHOOP account:
    a bare date string in the start/end query params silently 404s --
    WHOOP requires a full ISO8601 datetime. See whoop.py's module
    docstring for the full story."""
    result = whoop._iso_datetime(date(2026, 6, 10))
    assert result == "2026-06-10T00:00:00.000Z"
    assert "T" in result and result.endswith("Z")


def test_normalize_recovery():
    recovery = {
        "cycle_id": 12345,
        "created_at": "2026-07-10T06:00:00.000Z",
        "score_state": "SCORED",
        "score": {
            "recovery_score": 78,
            "resting_heart_rate": 52,
            "hrv_rmssd_milli": 65.2,
            "spo2_percentage": 97.5,
            "skin_temp_celsius": 33.1,
        },
    }
    normalized = whoop._normalize_recovery(recovery)
    assert normalized["source_id"] == "12345"
    assert normalized["date"] == "2026-07-10"
    assert normalized["recovery_score_percent"] == 78
    assert normalized["hrv_rmssd_milli"] == 65.2


def test_normalize_recovery_filters_unscored():
    pending = {"cycle_id": 1, "created_at": "2026-07-10T06:00:00.000Z", "score_state": "PENDING_SCORE"}
    assert whoop._normalize_recovery(pending) is None
    unscorable = {"cycle_id": 2, "created_at": "2026-07-10T06:00:00.000Z", "score_state": "UNSCORABLE"}
    assert whoop._normalize_recovery(unscorable) is None


def test_normalize_sleep_converts_millis_to_seconds():
    sleep = {
        "id": "sleep-uuid-1",
        "start": "2026-07-09T23:00:00.000Z",
        "end": "2026-07-10T07:00:00.000Z",
        "score_state": "SCORED",
        "score": {
            "stage_summary": {
                "total_in_bed_time_milli": 28800000,
                "total_awake_time_milli": 1200000,
                "total_light_sleep_time_milli": 14400000,
                "total_slow_wave_sleep_time_milli": 5400000,
                "total_rem_sleep_time_milli": 7800000,
            },
            "respiratory_rate": 15.2,
            "sleep_performance_percentage": 91,
            "sleep_efficiency_percentage": 88.5,
        },
    }
    normalized = whoop._normalize_sleep(sleep)
    assert normalized["duration_seconds"] == 28800.0
    assert normalized["light_seconds"] == 14400.0
    assert normalized["deep_seconds"] == 5400.0
    assert normalized["rem_seconds"] == 7800.0
    assert normalized["performance_percent"] == 91


def test_normalize_workout_converts_kilojoule_to_kcal():
    workout = {
        "id": "workout-uuid-1",
        "start": "2026-07-09T18:00:00.000Z",
        "end": "2026-07-09T18:32:00.000Z",
        "sport_id": 1,
        "sport_name": "running",
        "score_state": "SCORED",
        "score": {
            "strain": 12.4,
            "average_heart_rate": 142,
            "max_heart_rate": 168,
            "kilojoule": 1297.0,
            "distance_meter": 4023.36,
        },
    }
    normalized = whoop._normalize_workout(workout)
    assert abs(normalized["calories"] - (1297.0 * 0.239006)) < 0.01
    assert normalized["strain"] == 12.4
    assert normalized["distance_meters"] == 4023.36


def test_normalize_workout_prefers_sport_name_over_sport_id():
    workout = {"id": "w1", "start": "2026-07-09T18:00:00.000Z", "end": "2026-07-09T18:32:00.000Z",
               "sport_id": 42, "sport_name": "weightlifting", "score_state": "SCORED", "score": {}}
    normalized = whoop._normalize_workout(workout)
    assert normalized["activity_type"] == "weightlifting"


def test_normalize_workout_falls_back_to_sport_id_when_name_missing():
    workout = {"id": "w2", "start": "2026-07-09T18:00:00.000Z", "end": "2026-07-09T18:32:00.000Z",
               "sport_id": 42, "score_state": "SCORED", "score": {}}
    normalized = whoop._normalize_workout(workout)
    assert normalized["activity_type"] == "whoop_sport_42"


def test_normalized_recovery_round_trips_through_store(isolated_db):
    """The normalize -> store.upsert chain that whoop.sync() actually
    runs, end to end against a real SQLite file."""
    recovery = {
        "cycle_id": 999,
        "created_at": "2026-07-10T06:00:00.000Z",
        "score_state": "SCORED",
        "score": {"recovery_score": 55, "resting_heart_rate": 60, "hrv_rmssd_milli": 40},
    }
    normalized = whoop._normalize_recovery(recovery)
    source_id = normalized.pop("source_id")
    store.upsert_recovery(isolated_db, "whoop", source_id, **normalized)
    isolated_db.commit()

    rows = store.get_recovery(isolated_db, "2026-01-01", "2026-12-31")
    assert rows[0]["recovery_score_percent"] == 55
    assert rows[0]["raw_json"] is not None
