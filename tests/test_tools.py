"""Real tests for tools/__init__.py -- calls each REGISTRY function for
real (through the actual store.connect() default-path code path, not a
passed-in connection), with store.DEFAULT_DB_PATH and config.DEFAULT_CONFIG_PATH
monkeypatched to isolated tmp paths so these never touch the real
~/.cadence/cadence.db or ~/.cadence/config.json."""

import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from cadence import config as config_module
from cadence import store, tools


@pytest.fixture(autouse=True)
def _isolate_default_db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DEFAULT_DB_PATH", tmp_path / "isolated-cadence.db")
    monkeypatch.setattr(config_module, "DEFAULT_CONFIG_PATH", tmp_path / "isolated-config.json")
    # Must also isolate this -- load_config()'s fallback dict points here,
    # and without isolating it a test with no config file would silently
    # read the REAL ~/.claude/usage-history.jsonl on this machine.
    monkeypatch.setattr(config_module, "DEFAULT_USAGE_HISTORY_PATH", tmp_path / "no-usage-history.jsonl")


def _seed_some_data():
    conn = store.connect()
    now = datetime.now(timezone.utc)
    store.upsert_sleep(
        conn, "whoop", "s1", start_time=(now - timedelta(hours=8)).isoformat(), end_time=now.isoformat(),
        duration_seconds=25200, performance_percent=85,
    )
    store.upsert_recovery(conn, "whoop", "c1", date=now.date().isoformat(), recovery_score_percent=70, hrv_rmssd_milli=55)
    store.upsert_workout(
        conn, "apple_health", "w1", start_time=(now - timedelta(hours=5)).isoformat(),
        end_time=(now - timedelta(hours=4, minutes=30)).isoformat(), activity_type="walking", calories=120,
    )
    store.upsert_daily_metric(conn, "apple_health", "step_count", now.date().isoformat(), 8000, "count")
    conn.commit()
    conn.close()


def test_registry_contains_all_expected_tools():
    expected = {
        "health_context", "get_sleep", "get_recovery", "get_workouts", "get_daily_metric",
        "get_trends", "get_baselines", "get_anomalies", "get_developer_rhythm", "get_body_code_correlations",
    }
    assert set(tools.REGISTRY.keys()) == expected


def test_health_context_tool_returns_real_summary():
    _seed_some_data()
    result = tools.health_context()
    assert isinstance(result, str)
    assert "WHOOP" in result


def test_get_sleep_tool():
    _seed_some_data()
    result = tools.get_sleep(days=7)
    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["source"] == "whoop"


def test_get_sleep_tool_dedupes_same_night_across_sources():
    _seed_some_data()  # seeds a whoop sleep starting 8h ago
    conn = store.connect()
    now = datetime.now(timezone.utc)
    # An apple_health row for the same night -- must be dropped by default.
    store.upsert_sleep(
        conn, "apple_health", "a1", start_time=(now - timedelta(hours=7, minutes=45)).isoformat(),
        end_time=now.isoformat(), duration_seconds=24000,
    )
    conn.commit()
    conn.close()

    deduped = tools.get_sleep(days=7)
    assert len(deduped) == 1
    assert deduped[0]["source"] == "whoop"

    raw = tools.get_sleep(days=7, dedupe=False)
    assert len(raw) == 2


def test_get_recovery_tool():
    _seed_some_data()
    result = tools.get_recovery(days=7)
    assert result[0]["recovery_score_percent"] == 70


def test_get_workouts_tool_combines_sources():
    _seed_some_data()
    result = tools.get_workouts(days=7)
    assert len(result) == 1
    assert result[0]["activity_type"] == "walking"


def test_get_daily_metric_tool():
    _seed_some_data()
    result = tools.get_daily_metric("step_count", days=7)
    assert len(result) == 1
    assert result[0]["value"] == 8000


def test_get_trends_tool_with_no_data_returns_none_fields():
    result = tools.get_trends("step_count")
    assert result == {"recent_avg": None, "prior_avg": None, "delta_percent": None}


def test_get_baselines_tool_empty_with_insufficient_history():
    _seed_some_data()  # only 1 day of recovery -- below MIN_BASELINE_DAYS
    assert tools.get_baselines() == {}


def test_get_baselines_tool_with_real_history():
    from datetime import date

    conn = store.connect()
    yesterday = date.today() - timedelta(days=1)
    for i in range(20):
        d = (yesterday - timedelta(days=i)).isoformat()
        store.upsert_recovery(conn, "whoop", f"c{i}", date=d, recovery_score_percent=70.0, resting_heart_rate=55.0)
    conn.commit()
    conn.close()

    result = tools.get_baselines()
    assert result["recovery_score"]["n"] == 20
    assert result["recovery_score"]["mean"] == 70.0


def test_get_anomalies_tool_empty_with_insufficient_history():
    _seed_some_data()
    assert tools.get_anomalies() == []


def test_get_anomalies_tool_flags_real_deviation():
    from datetime import date

    conn = store.connect()
    yesterday = date.today() - timedelta(days=1)
    for i, val in enumerate([54.0, 55.0, 56.0, 55.0] * 5):
        d = (yesterday - timedelta(days=i)).isoformat()
        store.upsert_recovery(conn, "whoop", f"c{i}", date=d, resting_heart_rate=val)
    store.upsert_recovery(conn, "whoop", "c_today", date=date.today().isoformat(), resting_heart_rate=75.0)
    conn.commit()
    conn.close()

    result = tools.get_anomalies()
    assert any(a["metric"] == "resting_heart_rate" and a["direction"] == "above" for a in result)


def test_tools_never_touch_real_default_db_path(tmp_path):
    """Sanity check on the isolation itself -- if DEFAULT_DB_PATH weren't
    actually monkeypatched, this would silently read/write the real
    ~/.cadence/cadence.db, which must never happen in a test run."""
    assert store.DEFAULT_DB_PATH == tmp_path / "isolated-cadence.db"
    assert "Downloads/cadence" not in str(store.DEFAULT_DB_PATH)


def _make_repo_with_commits(tmp_path, name: str, hours: list[int]):
    import os

    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True, capture_output=True)
    now = datetime.now()
    for i, hour in enumerate(hours):
        (repo / f"f{i}.txt").write_text(str(i))
        env = os.environ.copy()
        iso = now.replace(hour=hour, minute=0).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        env["GIT_AUTHOR_DATE"] = iso
        env["GIT_COMMITTER_DATE"] = iso
        subprocess.run(["git", "add", f"f{i}.txt"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", f"c{i}"], cwd=repo, check=True, capture_output=True, env=env)
    return str(repo)


def test_get_developer_rhythm_tool_no_repos_configured():
    result = tools.get_developer_rhythm()
    assert result["repo_paths_configured"] == 0
    assert result["commit_hour_histogram"] == {}
    assert result["late_night_share_percent"] is None


def test_get_developer_rhythm_tool_with_real_repo(tmp_path):
    repo = _make_repo_with_commits(tmp_path, "r1", [2, 2, 14])
    config_module.add_repo(repo)

    result = tools.get_developer_rhythm()
    assert result["repo_paths_configured"] == 1
    assert result["total_commits"] == 3
    assert result["late_night_commits"] == 2
    assert abs(result["late_night_share_percent"] - 66.67) < 0.1


def test_get_body_code_correlations_tool_empty_with_no_config():
    # No repos configured, no real usage-history file at the default path
    # in this isolated test env -- must return an empty list, not crash.
    assert tools.get_body_code_correlations() == []
