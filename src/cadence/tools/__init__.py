"""MCP-exposed tools -- thin, typed adapters over store.py/brief.py.

Mirrors orchard's `REGISTRY` convention (one dict mapping tool name ->
function, so server.py doesn't need to know about each tool individually).
Unlike orchard's tools (each wrapping real AppleScript/subprocess logic
substantial enough to earn its own module), cadence's tools are all thin
queries over the same local store -- kept together in this one file rather
than fragmented into six near-empty modules.

Each function opens its own short-lived SQLite connection rather than
sharing one across calls -- simpler and safer for an MCP server that may
field concurrent tool calls, and SQLite connection overhead is negligible
for a local, small (~single-user) database."""

from __future__ import annotations

from cadence import baselines as baselines_module
from cadence import brief, store
from cadence import config as config_module
from cadence import correlate as correlate_module


def health_context() -> str:
    """Returns a natural-language summary of recent physiological state:
    last sleep, current recovery (or raw vitals if no WHOOP recovery score
    is available), the most recent workout, and a step-count trend. This
    is the tool to call for "how is rajan doing" -- everything else below
    is for a more specific follow-up question."""
    conn = store.connect()
    try:
        return brief.health_context(conn)
    finally:
        conn.close()


def get_sleep(days: int = 7, dedupe: bool = True) -> list[dict]:
    """Returns sleep session records from the last `days` days, newest
    first, across both WHOOP and Apple Health (each row's `source` field
    says which). By default, nights covered by both sources return only
    the WHOOP row (it wins the same-night precedence rule) so durations
    can be summed without double-counting; pass dedupe=False to get every
    raw row from both sources. Use this for sleep detail beyond what
    health_context() summarizes -- e.g. a specific night's stage breakdown."""
    conn = store.connect()
    try:
        start = _days_ago(days)
        end = _today_plus_one()
        rows = [dict(r) for r in store.get_sleep(conn, start, end)]
        return brief.dedupe_sleep_rows(rows) if dedupe else rows
    finally:
        conn.close()


def get_recovery(days: int = 7) -> list[dict]:
    """Returns raw WHOOP recovery records (recovery score, HRV, resting
    heart rate, SpO2, skin temp) from the last `days` days, newest first.
    WHOOP-only -- Apple Health has no equivalent computed recovery score."""
    conn = store.connect()
    try:
        start = _days_ago(days)
        end = _today_plus_one()
        return [dict(r) for r in store.get_recovery(conn, start, end)]
    finally:
        conn.close()


def get_workouts(days: int = 7) -> list[dict]:
    """Returns workout records from the last `days` days, newest first,
    across both sources. WHOOP rows include strain/heart-rate; Apple
    Health rows include whatever the Health app logged for that workout."""
    conn = store.connect()
    try:
        start = _days_ago(days)
        end = _today_plus_one()
        whoop = [dict(r) for r in store.get_workouts(conn, start, end, source="whoop")]
        apple_health = [dict(r) for r in store.get_workouts(conn, start, end, source="apple_health")]
        combined = whoop + apple_health
        combined.sort(key=lambda r: r["start_time"], reverse=True)
        return combined
    finally:
        conn.close()


def get_daily_metric(metric: str, days: int = 7) -> list[dict]:
    """Returns a daily time series for one metric (e.g. "step_count",
    "active_energy_kcal", "resting_heart_rate_bpm", "hrv_sdnn_ms",
    "respiratory_rate_bpm", "vo2max", "exercise_minutes",
    "walking_running_distance_m", "basal_energy_kcal") over the last
    `days` days, oldest first. All of these come from Apple Health except
    where WHOOP populates the same concept via get_recovery()."""
    conn = store.connect()
    try:
        start = _days_ago(days)
        end = _today_plus_one()
        return [dict(r) for r in store.get_daily_metric(conn, metric, start, end)]
    finally:
        conn.close()


def get_trends(metric: str, window_days: int = 7) -> dict:
    """Compares the average of `metric` (see get_daily_metric for valid
    names) over the last `window_days` days against the `window_days`
    before that -- e.g. window_days=7 answers "is this week's step count
    up or down vs last week." Returns recent_avg, prior_avg, and
    delta_percent (None if there's no prior-window data to compare against)."""
    conn = store.connect()
    try:
        result = brief._trend(conn, metric, window_days)
        return result or {"recent_avg": None, "prior_avg": None, "delta_percent": None}
    finally:
        conn.close()


def get_baselines() -> dict:
    """Returns rajan's personal 30-day rolling baselines (mean/std/n) for
    each tracked metric (recovery score, HRV, resting heart rate,
    respiratory rate, sleep duration/efficiency). A metric is OMITTED
    entirely if there isn't yet enough history to trust a baseline (14+
    days) -- absence means "not enough data," never zero or null standing
    in for real numbers."""
    conn = store.connect()
    try:
        return baselines_module.get_baselines(conn)
    finally:
        conn.close()


def get_anomalies() -> list[dict]:
    """Returns today's metrics that deviate meaningfully (|z| >= 1.5) from
    rajan's own 30-day personal baseline -- e.g. a resting heart rate
    well above his normal range. Empty list means nothing deviates, OR
    there isn't enough history yet to say (both are honest, silent
    outcomes -- call get_baselines() to check which). Each result is an
    observational flag, not a diagnosis -- describes what changed, not why."""
    conn = store.connect()
    try:
        return baselines_module.detect_anomalies(conn)
    finally:
        conn.close()


def get_developer_rhythm(window_days: int = 90) -> dict:
    """Returns a commit-hour histogram (0-23, local time) across the git
    repos configured via `cadence config add-repo`, plus the late-night
    share (commits landing 00:00-05:59). Empty histogram means no repos
    are configured yet, or no commits landed in the window -- distinguish
    by checking whether repo_paths_configured is 0."""
    cfg = config_module.load_config()
    repo_paths = cfg.get("repo_paths", [])
    histogram = correlate_module.commit_hour_histogram(repo_paths, window_days) if repo_paths else {}
    total = sum(histogram.values())
    late_night = sum(c for h, c in histogram.items() if h < 6)
    return {
        "repo_paths_configured": len(repo_paths),
        "commit_hour_histogram": histogram,
        "total_commits": total,
        "late_night_commits": late_night,
        "late_night_share_percent": (late_night / total * 100) if total else None,
    }


def get_body_code_correlations(window_days: int = 90) -> list[dict]:
    """Returns observational correlations between rajan's sleep/recovery,
    his commit activity (from configured repos), and his Claude usage
    history -- e.g. "recovery score on days with a late-night commit vs.
    without." Each result only appears if there's 14+ days of real
    overlapping data for BOTH sides of the comparison (see correlate.py's
    module docstring for the full honesty guardrail); an empty or short
    list means there genuinely isn't enough history yet for one or more
    comparisons, not that nothing correlates. Every result is explicitly
    observational, not a causal claim -- see each result's "note" field."""
    cfg = config_module.load_config()
    repo_paths = cfg.get("repo_paths", [])
    usage_path = cfg.get("usage_history_path", str(config_module.DEFAULT_USAGE_HISTORY_PATH))

    conn = store.connect()
    try:
        results = [
            correlate_module.late_night_cost(conn, repo_paths, window_days) if repo_paths else None,
            correlate_module.sleep_to_output(conn, repo_paths, window_days) if repo_paths else None,
            correlate_module.usage_strain_coupling(conn, usage_path, window_days),
        ]
        return [
            {
                "label": r.label, "group_a_label": r.group_a_label, "group_a_mean": r.group_a_mean,
                "group_a_n": r.group_a_n, "group_b_label": r.group_b_label, "group_b_mean": r.group_b_mean,
                "group_b_n": r.group_b_n, "delta": r.delta, "delta_percent": r.delta_percent, "note": r.note,
            }
            for r in results if r is not None
        ]
    finally:
        conn.close()


def _days_ago(days: int) -> str:
    from datetime import date, timedelta

    return (date.today() - timedelta(days=days)).isoformat()


def _today_plus_one() -> str:
    from datetime import date, timedelta

    return (date.today() + timedelta(days=1)).isoformat()


REGISTRY = {
    "health_context": health_context,
    "get_sleep": get_sleep,
    "get_recovery": get_recovery,
    "get_workouts": get_workouts,
    "get_daily_metric": get_daily_metric,
    "get_trends": get_trends,
    "get_baselines": get_baselines,
    "get_anomalies": get_anomalies,
    "get_developer_rhythm": get_developer_rhythm,
    "get_body_code_correlations": get_body_code_correlations,
}
