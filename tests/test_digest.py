"""Real tests for digest.py. generate_digest()/write_digest() are tested
against real SQLite data and a real throwaway directory. commit_and_push
is tested against a real scratch git repo (init'd in tmp_path) with no
remote -- exercises the real git plumbing without touching the actual
ai-brain repo or needing network access."""

import subprocess
from datetime import datetime, timedelta, timezone

from cadence import digest, store


def test_generate_digest_with_no_data(isolated_db):
    text = digest.generate_digest(isolated_db)
    assert "no data this week" in text
    assert "none logged this week" in text
    assert "Not enough history yet" in text


def test_generate_digest_with_real_data(isolated_db):
    now = datetime.now(timezone.utc)
    store.upsert_sleep(
        isolated_db, "whoop", "s1", start_time=(now - timedelta(hours=8)).isoformat(), end_time=now.isoformat(),
        duration_seconds=28800,
    )
    store.upsert_recovery(isolated_db, "whoop", "c1", date=now.date().isoformat(), recovery_score_percent=75)
    store.upsert_workout(
        isolated_db, "whoop", "w1", start_time=(now - timedelta(hours=5)).isoformat(),
        end_time=(now - timedelta(hours=4, minutes=30)).isoformat(), activity_type="running",
    )
    isolated_db.commit()

    text = digest.generate_digest(isolated_db)
    assert "1 night(s) logged, avg 8.0h" in text
    assert "avg 75%" in text
    assert "1 logged (WHOOP: 1, Apple Health: 0)" in text


def test_generate_digest_includes_current_anomalies(isolated_db):
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date()
    for i, val in enumerate([54.0, 55.0, 56.0, 55.0] * 5):
        d = (yesterday - timedelta(days=i)).isoformat()
        store.upsert_recovery(isolated_db, "whoop", f"c{i}", date=d, resting_heart_rate=val)
    store.upsert_recovery(isolated_db, "whoop", "c_today", date=datetime.now(timezone.utc).date().isoformat(),
                           resting_heart_rate=90.0)
    isolated_db.commit()

    text = digest.generate_digest(isolated_db)
    assert "## Current deviations" in text
    assert "Resting heart rate" in text


def test_write_digest_creates_dated_file(isolated_db, tmp_path):
    ai_brain = tmp_path / "ai-brain"
    path = digest.write_digest(isolated_db, ai_brain_path=ai_brain)
    assert path.exists()
    assert path.parent == ai_brain / "digests" / "cadence"
    assert path.read_text().startswith("# cadence health digest")


def test_commit_and_push_digest_against_real_scratch_repo(isolated_db, tmp_path):
    """Real git operations, real repo -- just not the actual ai-brain repo.
    A bare remote in tmp_path stands in for origin so `git push` has
    something real to push to without touching the network."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)

    ai_brain = tmp_path / "ai-brain"
    ai_brain.mkdir()
    subprocess.run(["git", "init"], cwd=ai_brain, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=ai_brain, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=ai_brain, check=True, capture_output=True)
    (ai_brain / "README.md").write_text("test repo")
    subprocess.run(["git", "add", "README.md"], cwd=ai_brain, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ai_brain, check=True, capture_output=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=ai_brain, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", str(remote)], cwd=ai_brain, check=True, capture_output=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=ai_brain, check=True, capture_output=True)

    path = digest.write_digest(isolated_db, ai_brain_path=ai_brain)
    digest.commit_and_push_digest(path, ai_brain_path=ai_brain)

    log = subprocess.run(["git", "log", "--oneline", "-1"], cwd=ai_brain, capture_output=True, text=True, check=True)
    assert "weekly health digest" in log.stdout
    # Confirm it actually reached the remote, not just the local commit.
    remote_log = subprocess.run(
        ["git", "log", "--oneline", "-1", "main"], cwd=remote, capture_output=True, text=True, check=True
    )
    assert "weekly health digest" in remote_log.stdout
