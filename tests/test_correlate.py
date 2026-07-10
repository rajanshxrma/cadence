"""Real tests for correlate.py -- real git repos (with controlled commit
timestamps via GIT_AUTHOR_DATE), real synthetic usage-history.jsonl, real
SQLite health data. No mocks anywhere in this file."""

import json
import os
import subprocess
from datetime import date, datetime, timedelta

from cadence import correlate, store


def _make_repo(tmp_path, name: str, commit_datetimes: list[datetime]):
    """A real git repo with commits at exact, controlled author dates."""
    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)

    for i, dt in enumerate(commit_datetimes):
        (repo / f"file{i}.txt").write_text(f"content {i}")
        env = os.environ.copy()
        iso = dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        env["GIT_AUTHOR_DATE"] = iso
        env["GIT_COMMITTER_DATE"] = iso
        subprocess.run(["git", "add", f"file{i}.txt"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", f"commit {i}"], cwd=repo, check=True, capture_output=True, env=env)

    return str(repo)


def test_commit_hour_histogram_real_repo(tmp_path):
    now = datetime.now()
    commits = [
        now.replace(hour=2, minute=0), now.replace(hour=2, minute=30),
        now.replace(hour=14, minute=0),
    ]
    repo = _make_repo(tmp_path, "repo1", commits)
    histogram = correlate.commit_hour_histogram([repo], window_days=30)
    assert histogram.get(2) == 2
    assert histogram.get(14) == 1


def test_daily_commit_features_late_night_detection(tmp_path):
    now = datetime.now()
    commits = [now.replace(hour=1), now.replace(hour=3), now.replace(hour=15)]
    repo = _make_repo(tmp_path, "repo1", commits)
    features = correlate.daily_commit_features([repo], window_days=30)
    today_key = now.date().isoformat()
    assert features[today_key]["commit_count"] == 3
    assert features[today_key]["late_night_count"] == 2
    assert features[today_key]["first_hour"] == 1
    assert features[today_key]["last_hour"] == 15


def test_commit_timestamps_returns_empty_for_nonexistent_repo():
    assert correlate._commit_timestamps("/nonexistent/path/to/nothing") == []


def test_commit_timestamps_returns_empty_for_non_git_dir(tmp_path):
    not_a_repo = tmp_path / "not_a_repo"
    not_a_repo.mkdir()
    assert correlate._commit_timestamps(str(not_a_repo)) == []


def test_one_bad_repo_path_does_not_break_the_others(tmp_path):
    now = datetime.now()
    good_repo = _make_repo(tmp_path, "good", [now.replace(hour=10)])
    features = correlate.daily_commit_features([good_repo, "/nonexistent/bad/path"], window_days=30)
    assert features[now.date().isoformat()]["commit_count"] == 1


def test_daily_usage_features_takes_peak_not_average(tmp_path):
    usage_path = tmp_path / "usage-history.jsonl"
    today = date.today()
    rows = [
        {"ts": f"{today.isoformat()}T08:00:00+00:00", "five_hour_pct": 10, "seven_day_pct": 50},
        {"ts": f"{today.isoformat()}T14:00:00+00:00", "five_hour_pct": 80, "seven_day_pct": 60},
        {"ts": f"{today.isoformat()}T20:00:00+00:00", "five_hour_pct": 30, "seven_day_pct": 55},
    ]
    usage_path.write_text("\n".join(json.dumps(r) for r in rows))

    features = correlate.daily_usage_features(str(usage_path), window_days=30)
    assert features[today.isoformat()]["peak_5h_pct"] == 80
    assert features[today.isoformat()]["peak_7d_pct"] == 60


def test_daily_usage_features_missing_file_returns_empty(tmp_path):
    assert correlate.daily_usage_features(str(tmp_path / "nope.jsonl")) == {}


def test_daily_usage_features_skips_malformed_lines(tmp_path):
    usage_path = tmp_path / "usage-history.jsonl"
    usage_path.write_text('{"bad json"\nnot json at all\n{"ts": "' + date.today().isoformat() + 'T08:00:00+00:00", "five_hour_pct": 40}')
    features = correlate.daily_usage_features(str(usage_path), window_days=30)
    assert features[date.today().isoformat()]["peak_5h_pct"] == 40


def test_daily_health_features_keys_sleep_by_end_date(isolated_db):
    now = datetime.now()
    # Sleep starting late one night, ending the next morning -- must be
    # keyed by the END date (the morning), not the start date.
    start = now.replace(hour=23, minute=0) - timedelta(days=1)
    end = now.replace(hour=7, minute=0)
    store.upsert_sleep(isolated_db, "whoop", "s1", start_time=start.isoformat() + "Z",
                        end_time=end.isoformat() + "Z", duration_seconds=28800, efficiency_percent=90)
    isolated_db.commit()

    features = correlate.daily_health_features(isolated_db, window_days=30)
    assert features[end.date().isoformat()]["sleep_hours"] == 8.0


def test_two_group_result_refuses_below_min_n():
    result = correlate._two_group_result("test", "a", [1.0] * 13, "b", [1.0] * 20, "note")
    assert result is None  # group_a has only 13, below MIN_N_PER_GROUP=14


def test_two_group_result_computes_real_delta():
    result = correlate._two_group_result("test", "a", [80.0] * 15, "b", [60.0] * 15, "note")
    assert result is not None
    assert result.group_a_mean == 80.0
    assert result.group_b_mean == 60.0
    assert result.delta == 20.0
    assert abs(result.delta_percent - 33.33) < 0.1


def test_late_night_cost_full_pipeline(tmp_path, isolated_db):
    """End-to-end: real git repo + real health rows, confirming the whole
    join and honesty-guard logic together, not just each piece alone."""
    base = datetime.now() - timedelta(days=1)
    commit_times = []
    for i in range(20):
        d = base - timedelta(days=i)
        commit_times.append(d.replace(hour=2))  # every day: a late-night commit
    repo = _make_repo(tmp_path, "repo1", commit_times)

    for i in range(20):
        d = (base - timedelta(days=i)).date()
        # Late-night-coding days get LOWER recovery, on purpose.
        store.upsert_recovery(isolated_db, "whoop", f"late{i}", date=d.isoformat(), recovery_score_percent=50.0)
    # 20 more days with NO commits at all, higher recovery.
    for i in range(20, 40):
        d = (base - timedelta(days=i)).date()
        store.upsert_recovery(isolated_db, "whoop", f"normal{i}", date=d.isoformat(), recovery_score_percent=80.0)
    isolated_db.commit()

    result = correlate.late_night_cost(isolated_db, [repo], window_days=90)
    assert result is not None
    assert result.group_a_n == 20  # late-night days
    assert result.group_b_n == 20  # normal days
    assert result.group_a_mean == 50.0
    assert result.group_b_mean == 80.0
    assert "not a causal claim" in result.note


def test_late_night_cost_silent_below_min_n(tmp_path, isolated_db):
    base = datetime.now()
    commit_times = [base.replace(hour=2) - timedelta(days=i) for i in range(5)]  # only 5 days -- below MIN_N
    repo = _make_repo(tmp_path, "repo1", commit_times)
    for i in range(5):
        d = (base - timedelta(days=i)).date()
        store.upsert_recovery(isolated_db, "whoop", f"c{i}", date=d.isoformat(), recovery_score_percent=50.0)
    isolated_db.commit()

    assert correlate.late_night_cost(isolated_db, [repo], window_days=90) is None


def test_sleep_to_output_full_pipeline(tmp_path, isolated_db):
    base = datetime.now() - timedelta(days=1)
    commit_times = []
    for i in range(15):
        d = base - timedelta(days=i)
        # short-sleep days get 1 commit, normal-sleep days get 10 commits
        commit_times.append(d.replace(hour=10))
    for i in range(15, 30):
        d = base - timedelta(days=i)
        for _ in range(10):
            commit_times.append(d.replace(hour=11))

    repo = _make_repo(tmp_path, "repo1", commit_times)

    for i in range(15):
        d = (base - timedelta(days=i)).date()
        store.upsert_sleep(isolated_db, "whoop", f"short{i}", start_time=f"{d.isoformat()}T22:00:00Z",
                            end_time=f"{d.isoformat()}T03:00:00Z", duration_seconds=5 * 3600)
    for i in range(15, 30):
        d = (base - timedelta(days=i)).date()
        store.upsert_sleep(isolated_db, "whoop", f"normal{i}", start_time=f"{d.isoformat()}T22:00:00Z",
                            end_time=f"{d.isoformat()}T06:00:00Z", duration_seconds=8 * 3600)
    isolated_db.commit()

    result = correlate.sleep_to_output(isolated_db, [repo], window_days=90)
    assert result is not None
    assert result.group_a_n == 15
    assert result.group_b_n == 15
    assert result.group_a_mean < result.group_b_mean  # short sleep -> fewer commits


def test_usage_strain_coupling_next_day_join(tmp_path, isolated_db):
    # 40 usage days, alternating heavy/normal, gives 20 per group -- must
    # clear MIN_N_PER_GROUP=14 per group, not just 20 total.
    usage_path = tmp_path / "usage-history.jsonl"
    base = date.today() - timedelta(days=45)
    rows = []
    for i in range(40):
        d = base + timedelta(days=i)
        pct = 90 if i % 2 == 0 else 20
        rows.append({"ts": f"{d.isoformat()}T12:00:00+00:00", "five_hour_pct": pct, "seven_day_pct": 50})
    usage_path.write_text("\n".join(json.dumps(r) for r in rows))

    conn = isolated_db
    for i in range(41):  # one extra day so every usage day has a "next day" health row
        d = base + timedelta(days=i)
        # next-day recovery LOWER after a heavy-usage day (i-1 was heavy if (i-1) even)
        score = 50.0 if (i - 1) % 2 == 0 else 80.0
        store.upsert_recovery(conn, "whoop", f"r{i}", date=d.isoformat(), recovery_score_percent=score)
    conn.commit()

    result = correlate.usage_strain_coupling(conn, str(usage_path), window_days=60)
    assert result is not None
    assert "next-day" in result.note.lower() or "following" in result.note.lower()
