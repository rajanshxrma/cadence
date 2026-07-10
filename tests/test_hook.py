"""Real tests for hook.py -- real SQLite stores and real state files in
tmp_path, no mocks. Every test passes explicit state_path/db_path so the
suite can never consume the real "first injection of the day" or read the
real ~/.cadence store."""

from datetime import datetime, timedelta, timezone

from cadence import hook, store


def _seed_healthy_day(db_path, recovery=72.0, sleep_hours=7.5):
    conn = store.connect(db_path)
    now = datetime.now(timezone.utc)
    store.upsert_sleep(
        conn, "whoop", "s1",
        start_time=(now - timedelta(hours=sleep_hours)).isoformat(), end_time=now.isoformat(),
        duration_seconds=sleep_hours * 3600, performance_percent=88,
    )
    store.upsert_recovery(
        conn, "whoop", "c1", date=now.date().isoformat(),
        recovery_score_percent=recovery, hrv_rmssd_milli=60, resting_heart_rate=52,
    )
    conn.commit()
    conn.close()


def test_first_session_of_day_injects(tmp_path):
    db = tmp_path / "c.db"
    state = tmp_path / "state.json"
    _seed_healthy_day(db)

    payload = hook.hook_payload(state_path=state, db_path=db)
    assert payload is not None
    assert "health context" in payload
    assert "Recovery (WHOOP): 72%" in payload


def test_second_session_same_day_is_silent(tmp_path):
    db = tmp_path / "c.db"
    state = tmp_path / "state.json"
    _seed_healthy_day(db)

    assert hook.hook_payload(state_path=state, db_path=db) is not None
    assert hook.hook_payload(state_path=state, db_path=db) is None  # already injected today


def test_missing_store_is_silent_and_does_not_mark_injected(tmp_path):
    state = tmp_path / "state.json"
    assert hook.hook_payload(state_path=state, db_path=tmp_path / "nope.db") is None
    # Must not have consumed today's injection -- once data exists, the
    # first real session should still get the brief.
    assert not state.exists()


def test_low_recovery_adds_adaptive_hint(tmp_path):
    db = tmp_path / "c.db"
    state = tmp_path / "state.json"
    _seed_healthy_day(db, recovery=38.0)

    payload = hook.hook_payload(state_path=state, db_path=db)
    assert "Low recovery today (38%)" in payload
    assert "lighter work" in payload


def test_high_recovery_adds_positive_hint(tmp_path):
    db = tmp_path / "c.db"
    state = tmp_path / "state.json"
    _seed_healthy_day(db, recovery=91.0)

    payload = hook.hook_payload(state_path=state, db_path=db)
    assert "High recovery today (91%)" in payload


def test_short_sleep_adds_hint(tmp_path):
    db = tmp_path / "c.db"
    state = tmp_path / "state.json"
    _seed_healthy_day(db, sleep_hours=4.8)

    payload = hook.hook_payload(state_path=state, db_path=db)
    assert "Short sleep last night (4.8h)" in payload


def test_stale_data_nudges_instead_of_going_silent_forever(tmp_path):
    """Historical rows that have aged past the brief's lookback must
    produce a re-sync nudge, NOT permanent silence -- otherwise the hook
    quietly dies the day the launchd sync breaks and nobody finds out."""
    db = tmp_path / "c.db"
    state = tmp_path / "state.json"
    conn = store.connect(db)
    now = datetime.now(timezone.utc)
    old_date = (now - timedelta(days=5)).date().isoformat()
    store.upsert_recovery(conn, "whoop", "c1", date=old_date, recovery_score_percent=70)
    store.upsert_sleep(
        conn, "whoop", "s1",
        start_time=(now - timedelta(days=5, hours=8)).isoformat(),
        end_time=(now - timedelta(days=5)).isoformat(), duration_seconds=28800,
    )
    conn.commit()
    conn.close()

    payload = hook.hook_payload(state_path=state, db_path=db)
    assert payload is not None
    assert "stale" in payload
    assert "cadence sync" in payload
    assert old_date in payload  # says HOW stale, not just "stale"
    # And it still respects once-per-day: second call today is silent.
    assert hook.hook_payload(state_path=state, db_path=db) is None


def test_hook_json_shape(capsys, tmp_path):
    db = tmp_path / "c.db"
    state = tmp_path / "state.json"
    _seed_healthy_day(db)

    import json

    hook.print_hook_json(hook.hook_payload(state_path=state, db_path=db))
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "Recovery" in parsed["hookSpecificOutput"]["additionalContext"]


def test_silent_prints_nothing(capsys):
    hook.print_hook_json(None)
    assert capsys.readouterr().out == ""
