"""Real tests for baselines.py -- real SQLite stores, real date math, no
mocks. The honesty guardrail (silence below MIN_BASELINE_DAYS) is the
thing most worth pinning down with tests."""

from datetime import date, timedelta

from cadence import baselines, store


def _seed_recovery_history(conn, days: int, score: float = 70.0, hrv: float = 60.0, rhr: float = 55.0):
    """Seeds `days` days of recovery ending YESTERDAY (never today -- see
    baselines.py's module docstring on why today is excluded)."""
    yesterday = date.today() - timedelta(days=1)
    for i in range(days):
        d = (yesterday - timedelta(days=i)).isoformat()
        store.upsert_recovery(
            conn, "whoop", f"c{i}", date=d,
            recovery_score_percent=score, hrv_rmssd_milli=hrv, resting_heart_rate=rhr,
        )
    conn.commit()


def test_compute_baseline_returns_none_below_minimum(isolated_db):
    assert baselines.compute_baseline([70.0] * (baselines.MIN_BASELINE_DAYS - 1)) is None


def test_compute_baseline_returns_stats_at_minimum(isolated_db):
    values = [70.0] * baselines.MIN_BASELINE_DAYS
    result = baselines.compute_baseline(values)
    assert result is not None
    assert result["n"] == baselines.MIN_BASELINE_DAYS
    assert result["mean"] == 70.0
    assert result["std"] == 0.0


def test_zscore_handles_zero_std_without_crashing(isolated_db):
    baseline = {"mean": 70.0, "std": 0.0, "n": 20}
    assert baselines.zscore(75.0, baseline) is None  # meaningless to "deviate" from a constant, not an error


def test_zscore_computes_correctly():
    baseline = {"mean": 70.0, "std": 5.0, "n": 20}
    assert baselines.zscore(80.0, baseline) == 2.0
    assert baselines.zscore(60.0, baseline) == -2.0


def test_get_baselines_omits_metrics_with_insufficient_history(isolated_db):
    _seed_recovery_history(isolated_db, days=5)  # below MIN_BASELINE_DAYS
    result = baselines.get_baselines(isolated_db)
    assert "recovery_score" not in result


def test_get_baselines_includes_metrics_with_enough_history(isolated_db):
    _seed_recovery_history(isolated_db, days=20, score=70.0, hrv=60.0, rhr=55.0)
    result = baselines.get_baselines(isolated_db)
    assert result["recovery_score"]["n"] == 20
    assert result["recovery_score"]["mean"] == 70.0
    assert result["hrv"]["mean"] == 60.0
    assert result["resting_heart_rate"]["mean"] == 55.0


def test_detect_anomalies_flags_real_deviation(isolated_db):
    # 20 days of RHR with real (small) variance around ~55, then today's
    # value spikes to 70 -- a std of exactly 0 (identical values every
    # day) would make zscore mathematically undefined by design (see
    # test_zscore_handles_zero_std_without_crashing), so this needs a
    # realistic, slightly-varying baseline, not a constant one.
    yesterday = date.today() - timedelta(days=1)
    for i, val in enumerate([54.0, 55.0, 56.0, 55.0] * 5):
        d = (yesterday - timedelta(days=i)).isoformat()
        store.upsert_recovery(isolated_db, "whoop", f"c{i}", date=d, resting_heart_rate=val)
    today = date.today().isoformat()
    store.upsert_recovery(isolated_db, "whoop", "c_today", date=today, recovery_score_percent=70.0,
                           hrv_rmssd_milli=60.0, resting_heart_rate=70.0)
    isolated_db.commit()

    anomalies = baselines.detect_anomalies(isolated_db)
    rhr_anomalies = [a for a in anomalies if a["metric"] == "resting_heart_rate"]
    assert len(rhr_anomalies) == 1
    assert rhr_anomalies[0]["direction"] == "above"
    assert rhr_anomalies[0]["value"] == 70.0


def test_detect_anomalies_silent_with_insufficient_history(isolated_db):
    _seed_recovery_history(isolated_db, days=5, rhr=55.0)
    today = date.today().isoformat()
    store.upsert_recovery(isolated_db, "whoop", "c_today", date=today, resting_heart_rate=90.0)
    isolated_db.commit()

    # Even though 90 is wildly different from 55, there isn't enough
    # history to trust a baseline -- must stay silent, not overclaim.
    assert baselines.detect_anomalies(isolated_db) == []


def test_detect_anomalies_silent_when_nothing_deviates(isolated_db):
    _seed_recovery_history(isolated_db, days=20, rhr=55.0)
    today = date.today().isoformat()
    store.upsert_recovery(isolated_db, "whoop", "c_today", date=today, resting_heart_rate=55.5)
    isolated_db.commit()
    assert baselines.detect_anomalies(isolated_db) == []


def test_detect_anomalies_marks_serious_tier(isolated_db):
    _seed_recovery_history(isolated_db, days=20, rhr=55.0)
    # Seed near-zero variance except a huge z eventually -- use a tiny std
    # by keeping all 20 days at exactly 55.0 (std=0 -> zscore None, skip),
    # so instead vary slightly to get a real, small std, then a huge spike.
    yesterday = date.today() - timedelta(days=1)
    for i, val in enumerate([54.0, 56.0] * 10):
        d = (yesterday - timedelta(days=i)).isoformat()
        store.upsert_recovery(isolated_db, "whoop", f"c{i}", date=d, resting_heart_rate=val)
    today = date.today().isoformat()
    store.upsert_recovery(isolated_db, "whoop", "c_today", date=today, resting_heart_rate=90.0)
    isolated_db.commit()

    anomalies = baselines.detect_anomalies(isolated_db)
    rhr = next(a for a in anomalies if a["metric"] == "resting_heart_rate")
    assert rhr["serious"] is True
    assert abs(rhr["z_score"]) >= baselines.SERIOUS_Z


def test_format_anomaly_is_human_readable(isolated_db):
    a = {"display_name": "Resting heart rate", "value": 70.0, "unit": "bpm", "direction": "above",
         "n": 20, "baseline_mean": 55.0, "baseline_std": 3.0, "z_score": 5.0}
    text = baselines.format_anomaly(a)
    assert "Resting heart rate" in text
    assert "70.0bpm" in text
    assert "above" in text
    assert "20-day baseline" in text


def test_baseline_excludes_today_from_window(isolated_db):
    """Today's value must never leak into its own baseline window --
    seed a wildly different value for today and confirm it doesn't shift
    the computed mean at all."""
    _seed_recovery_history(isolated_db, days=20, rhr=55.0)
    today = date.today().isoformat()
    store.upsert_recovery(isolated_db, "whoop", "c_today", date=today, resting_heart_rate=200.0)
    isolated_db.commit()

    result = baselines.get_baselines(isolated_db)
    assert result["resting_heart_rate"]["mean"] == 55.0  # unaffected by today's 200
