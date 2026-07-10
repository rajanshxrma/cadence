"""The correlation engine: git commit activity + Claude usage + health,
one place. This is cadence's actual differentiator -- not "health data in
an MCP server" (several of those already exist publicly), but the one
combination nobody else is positioned to build, because it needs all
three time-series living on the same machine.

Fully generic by design: point CADENCE_MIRROR_REPOS (via ~/.cadence/
config.json, see config.py) at your own repos and this works for anyone,
not just rajan. No repo paths or personal data are hardcoded here or
committed anywhere in this public repo.

HONESTY GUARDRAILS -- read this before touching the thresholds below.
This module computes simple two-group mean comparisons on the user's own
history, nothing more sophisticated (no regression, no significance
testing) -- and it is explicit about that limitation rather than dressing
up small-sample arithmetic as statistics:

1. Every comparison REFUSES to return a result when either group has
   fewer than MIN_N_PER_GROUP days of real, overlapping data. Silence is
   the honest answer below that threshold, never a confident-sounding
   number built on noise.
2. Every CorrelationResult carries an explicit methodology note
   describing exactly how the two variables were date-joined and stating
   plainly that this is an observational correlation on personal data,
   not a causal claim, not adjusted for confounders.
3. Join direction is chosen deliberately per comparison and documented,
   not applied uniformly by convenience -- see each function's docstring
   for why same-day vs next-day joins are used where they are.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from cadence import store

MIN_N_PER_GROUP = 14  # matches baselines.py's honesty guard -- same philosophy, same number
DEFAULT_WINDOW_DAYS = 90

_LATE_NIGHT_HOURS = range(0, 6)  # 00:00-05:59
_SHORT_SLEEP_HOURS = 6.0
_HIGH_USAGE_PCT = 70


@dataclass(frozen=True)
class CorrelationResult:
    label: str
    group_a_label: str
    group_a_mean: float
    group_a_n: int
    group_b_label: str
    group_b_mean: float
    group_b_n: int
    delta: float
    delta_percent: float | None
    note: str


def _commit_timestamps(repo_path: str) -> list[datetime]:
    """Real author-date commit timestamps via `git log`, local timezone as
    git recorded it. Returns [] for anything that isn't a real,
    accessible git repo -- one bad path in config must never break the
    whole mirror for every other repo."""
    try:
        result = subprocess.run(
            ["git", "-C", repo_path, "log", "--pretty=%aI"],  # strict ISO 8601 with offset
            capture_output=True, text=True, timeout=30, check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return []
    timestamps = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            timestamps.append(datetime.fromisoformat(line))
        except ValueError:
            continue
    return timestamps


def commit_hour_histogram(repo_paths: list[str], window_days: int = DEFAULT_WINDOW_DAYS) -> dict[int, int]:
    """Commit count per local hour-of-day (0-23), across all given repos,
    within the window. Purely descriptive -- "when you build.\""""
    cutoff = date.today() - timedelta(days=window_days)
    histogram: dict[int, int] = defaultdict(int)
    for repo in repo_paths:
        for ts in _commit_timestamps(repo):
            if ts.date() < cutoff:
                continue
            histogram[ts.hour] += 1
    return dict(sorted(histogram.items()))


def daily_commit_features(repo_paths: list[str], window_days: int = DEFAULT_WINDOW_DAYS) -> dict[str, dict]:
    """Per-day commit features aggregated across ALL given repos:
    commit_count, late_night_count (hour 0-5), first_hour, last_hour."""
    cutoff = date.today() - timedelta(days=window_days)
    by_day: dict[str, list[int]] = defaultdict(list)
    for repo in repo_paths:
        for ts in _commit_timestamps(repo):
            if ts.date() < cutoff:
                continue
            by_day[ts.date().isoformat()].append(ts.hour)

    features = {}
    for day, hours in by_day.items():
        late_night = sum(1 for h in hours if h in _LATE_NIGHT_HOURS)
        features[day] = {
            "commit_count": len(hours),
            "late_night_count": late_night,
            "late_night_share": late_night / len(hours) if hours else 0.0,
            "first_hour": min(hours),
            "last_hour": max(hours),
        }
    return features


def daily_usage_features(usage_history_path: str, window_days: int = DEFAULT_WINDOW_DAYS) -> dict[str, dict]:
    """Per-day PEAK usage percentages from ~/.claude/usage-history.jsonl
    (many snapshots per day at ~15-min cadence -- peak, not average, is
    what actually signals a heavy day)."""
    path = Path(usage_history_path)
    if not path.exists():
        return {}
    cutoff = date.today() - timedelta(days=window_days)
    by_day: dict[str, dict] = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts_raw = row.get("ts") or row.get("fetched_at")
            if not ts_raw:
                continue
            try:
                ts = datetime.fromisoformat(ts_raw)
            except ValueError:
                continue
            day = ts.date()
            if day < cutoff:
                continue
            day_str = day.isoformat()
            entry = by_day.setdefault(day_str, {"peak_5h_pct": 0, "peak_7d_pct": 0})
            entry["peak_5h_pct"] = max(entry["peak_5h_pct"], row.get("five_hour_pct") or 0)
            entry["peak_7d_pct"] = max(entry["peak_7d_pct"], row.get("seven_day_pct") or 0)
    return by_day


def daily_health_features(conn: sqlite3.Connection, window_days: int = DEFAULT_WINDOW_DAYS) -> dict[str, dict]:
    """Per-day recovery/HRV/RHR/sleep, WHOOP-sourced only -- matches
    baselines.py's precedent for keeping RMSSD-based measures statistically
    consistent rather than mixing in Apple Health's SDNN. Sleep is keyed
    by the date it ENDED (the morning), matching WHOOP's own convention
    that a recovery reading reflects the night that just ended -- so a
    sleep session and that same morning's recovery share one date key."""
    end = date.today()
    start = end - timedelta(days=window_days)
    query_end = (end + timedelta(days=1)).isoformat()  # see digest.py's docstring for why the +1 buffer

    features: dict[str, dict] = {}
    for r in store.get_recovery(conn, start.isoformat(), query_end, source="whoop"):
        d = r["date"]
        features.setdefault(d, {})
        features[d]["recovery_score"] = r["recovery_score_percent"]
        features[d]["hrv"] = r["hrv_rmssd_milli"]
        features[d]["rhr"] = r["resting_heart_rate"]

    for s in store.get_sleep(conn, start.isoformat(), query_end, source="whoop"):
        end_dt = datetime.fromisoformat(s["end_time"].replace("Z", "+00:00"))
        d = end_dt.date().isoformat()
        features.setdefault(d, {})
        features[d]["sleep_hours"] = (s["duration_seconds"] or 0) / 3600
        features[d]["sleep_efficiency"] = s["efficiency_percent"]

    return features


def _two_group_result(
    label: str, group_a_label: str, group_a: list[float], group_b_label: str, group_b: list[float], note: str
) -> CorrelationResult | None:
    if len(group_a) < MIN_N_PER_GROUP or len(group_b) < MIN_N_PER_GROUP:
        return None  # the honesty guardrail -- silence, not a shaky number
    mean_a = sum(group_a) / len(group_a)
    mean_b = sum(group_b) / len(group_b)
    delta = mean_a - mean_b
    delta_pct = (delta / mean_b * 100) if mean_b else None
    return CorrelationResult(
        label=label,
        group_a_label=group_a_label, group_a_mean=mean_a, group_a_n=len(group_a),
        group_b_label=group_b_label, group_b_mean=mean_b, group_b_n=len(group_b),
        delta=delta, delta_percent=delta_pct, note=note,
    )


def late_night_cost(conn: sqlite3.Connection, repo_paths: list[str], window_days: int = DEFAULT_WINDOW_DAYS) -> CorrelationResult | None:
    """Recovery score on days with a late-night commit (00:00-05:59) vs
    days without one. SAME-DATE join, deliberately: a 2am commit and that
    calendar date's WHOOP recovery reading are temporally consistent --
    the reading reflects the night that JUST ended, which is the same
    night the 2am commit interrupted."""
    commits = daily_commit_features(repo_paths, window_days)
    health = daily_health_features(conn, window_days)

    # Iterate over HEALTH days (the outcome variable), defaulting missing
    # commit data to zero -- a day with no commits at all must count as
    # "no late-night commit," not be silently excluded from the
    # comparison. Iterating over commits.items() instead would only ever
    # see days that had SOME commit, which quietly breaks the "days
    # without a late-night commit" group.
    late_group, normal_group = [], []
    for day, h in health.items():
        score = h.get("recovery_score")
        if score is None:
            continue
        late_night_count = commits.get(day, {}).get("late_night_count", 0)
        (late_group if late_night_count > 0 else normal_group).append(score)

    return _two_group_result(
        "Late-night coding vs. recovery score",
        "days with a commit between 00:00-05:59", late_group,
        "days without a late-night commit", normal_group,
        "Observational correlation on your own data, not a causal claim. "
        "Same-calendar-date join: a 2am commit and that morning's WHOOP "
        "recovery reading share a date in this data model.",
    )


def sleep_to_output(conn: sqlite3.Connection, repo_paths: list[str], window_days: int = DEFAULT_WINDOW_DAYS) -> CorrelationResult | None:
    """Commit count on days following short sleep (<6h that morning) vs
    days following normal sleep. SAME-DATE join: sleep ending the morning
    of date D affects energy/focus during date D's waking hours, so it's
    compared against date D's own commit count (made after waking)."""
    commits = daily_commit_features(repo_paths, window_days)
    health = daily_health_features(conn, window_days)

    short_group, normal_group = [], []
    for day, h in health.items():
        hours = h.get("sleep_hours")
        if hours is None:
            continue
        count = commits.get(day, {}).get("commit_count", 0)
        (short_group if hours < _SHORT_SLEEP_HOURS else normal_group).append(count)

    return _two_group_result(
        "Short sleep vs. next commit count",
        f"days after < {_SHORT_SLEEP_HOURS:.0f}h sleep", short_group,
        f"days after >= {_SHORT_SLEEP_HOURS:.0f}h sleep", normal_group,
        "Observational correlation on your own data, not a causal claim. "
        "Same-calendar-date join: sleep ending date D's morning is compared "
        "against date D's own commit activity (made during D's waking hours).",
    )


def usage_strain_coupling(conn: sqlite3.Connection, usage_history_path: str, window_days: int = DEFAULT_WINDOW_DAYS) -> CorrelationResult | None:
    """Recovery score the NEXT morning after a heavy Claude-usage day vs.
    after a normal-usage day. NEXT-DAY join, deliberately different from
    the other two comparisons: a day's usage happens throughout that day,
    largely AFTER that same morning's recovery reading was already taken
    -- so the reading its cognitive/physical load could plausibly affect
    is the following morning's, not the same day's."""
    usage = daily_usage_features(usage_history_path, window_days)
    health = daily_health_features(conn, window_days)

    high_group, normal_group = [], []
    for day_str, u in usage.items():
        next_day = (date.fromisoformat(day_str) + timedelta(days=1)).isoformat()
        score = health.get(next_day, {}).get("recovery_score")
        if score is None:
            continue
        peak = u.get("peak_5h_pct", 0)
        (high_group if peak >= _HIGH_USAGE_PCT else normal_group).append(score)

    return _two_group_result(
        "Heavy Claude usage vs. next-morning recovery",
        f"next morning after a day peaking >= {_HIGH_USAGE_PCT}% usage", high_group,
        f"next morning after a day peaking < {_HIGH_USAGE_PCT}% usage", normal_group,
        "Observational correlation on your own data, not a causal claim. "
        "Next-day join: a day's usage happens mostly after that morning's "
        "own recovery reading, so it's compared against the FOLLOWING "
        "morning's reading instead.",
    )


def format_correlation(r: CorrelationResult) -> str:
    direction = "higher" if r.delta > 0 else "lower"
    pct = f" ({abs(r.delta_percent):.0f}%)" if r.delta_percent is not None else ""
    return (
        f"{r.label}: {r.group_a_label} averaged {r.group_a_mean:.1f} (n={r.group_a_n}), "
        f"{direction} than {r.group_b_label} at {r.group_b_mean:.1f} (n={r.group_b_n}){pct}. {r.note}"
    )
