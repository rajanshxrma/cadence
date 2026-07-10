"""Personal rolling baselines + anomaly detection.

Every threshold in this module is PERSONAL, not a population norm -- a
resting heart rate of 60 might be perfectly ordinary for one person and a
real deviation for another, so "is this normal for RAJAN" is the only
question this module ever asks. Anomalies are z-score deviations against
a 30-day rolling mean/std of the user's OWN history.

Honesty guardrail (the discipline that's this project's whole point):
refuse to compute or flag anything with fewer than MIN_BASELINE_DAYS days
of history. A baseline built on 3 data points is statistical noise
dressed up as insight -- silence is the honest answer until there's
enough real history, never a confident-sounding guess.

WHOOP-only for v0.3.0, deliberately: WHOOP's HRV (RMSSD) and Apple
Health's HRV (SDNN) are different statistics (see store.py's module
docstring) and can't be pooled into one baseline without lying about what
was measured. Extending baselines to Apple-Health-sourced metrics for
days without WHOOP coverage is a real, separable future addition, not
this version's scope.

Both the baseline window and the "latest value" being evaluated are
built the same way brief.py's trend fix works: the baseline window ends
YESTERDAY (excludes today, a partial day, from the history), and the
value being compared is looked up separately so it can never contaminate
its own baseline.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from cadence import store

BASELINE_WINDOW_DAYS = 30
MIN_BASELINE_DAYS = 14
ANOMALY_Z = 1.5
SERIOUS_Z = 2.5


@dataclass(frozen=True)
class MetricSpec:
    name: str
    display_name: str
    unit: str
    table: str  # "recovery" | "sleep"
    column: str
    source: str = "whoop"
    transform: Callable[[float], float] | None = None
    # Some metrics (e.g. resting heart rate, sleep duration) are "lower is
    # better" or context-dependent in different directions -- deviation in
    # EITHER direction from personal baseline is worth flagging either way,
    # so this module doesn't special-case direction, only magnitude.


METRIC_SPECS: list[MetricSpec] = [
    MetricSpec("recovery_score", "Recovery score", "%", "recovery", "recovery_score_percent"),
    MetricSpec("hrv", "HRV (RMSSD)", "ms", "recovery", "hrv_rmssd_milli"),
    MetricSpec("resting_heart_rate", "Resting heart rate", "bpm", "recovery", "resting_heart_rate"),
    MetricSpec("respiratory_rate", "Respiratory rate", "breaths/min", "sleep", "respiratory_rate"),
    MetricSpec("sleep_duration", "Sleep duration", "h", "sleep", "duration_seconds", transform=lambda s: s / 3600),
    MetricSpec("sleep_efficiency", "Sleep efficiency", "%", "sleep", "efficiency_percent"),
]


def compute_baseline(values: list[float]) -> dict | None:
    """Returns {mean, std, n} for a real personal baseline, or None if
    there isn't enough history to trust one (see MIN_BASELINE_DAYS)."""
    n = len(values)
    if n < MIN_BASELINE_DAYS:
        return None
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / n
    return {"mean": mean, "std": variance**0.5, "n": n}


def zscore(value: float, baseline: dict) -> float | None:
    if baseline["std"] == 0:
        return None  # no variation to compare against -- a "deviation" would be meaningless, not just large
    return (value - baseline["mean"]) / baseline["std"]


def _window_values(conn: sqlite3.Connection, spec: MetricSpec, window_days: int) -> list[float]:
    end = date.today() - timedelta(days=1)  # excludes today -- see module docstring
    start = end - timedelta(days=window_days - 1)
    if spec.table == "recovery":
        rows = store.get_recovery(conn, start.isoformat(), end.isoformat(), source=spec.source)
    else:
        rows = store.get_sleep(conn, start.isoformat(), end.isoformat(), source=spec.source)
    values = [r[spec.column] for r in rows if r[spec.column] is not None]
    return [spec.transform(v) for v in values] if spec.transform else values


def _latest_value(conn: sqlite3.Connection, spec: MetricSpec, lookback_days: int = 2) -> float | None:
    start = (date.today() - timedelta(days=lookback_days)).isoformat()
    end = (date.today() + timedelta(days=1)).isoformat()
    if spec.table == "recovery":
        rows = store.get_recovery(conn, start, end, source=spec.source)
    else:
        rows = store.get_sleep(conn, start, end, source=spec.source)
    for row in rows:  # DESC order -- first non-null is the most recent
        value = row[spec.column]
        if value is not None:
            return spec.transform(value) if spec.transform else value
    return None


def get_baselines(conn: sqlite3.Connection, window_days: int = BASELINE_WINDOW_DAYS) -> dict[str, dict]:
    """Returns every trackable metric's current baseline (mean/std/n) --
    only metrics with enough history to trust are included; the rest are
    silently omitted rather than reported with a misleadingly small n."""
    out = {}
    for spec in METRIC_SPECS:
        baseline = compute_baseline(_window_values(conn, spec, window_days))
        if baseline is not None:
            out[spec.name] = {**baseline, "display_name": spec.display_name, "unit": spec.unit}
    return out


def detect_anomalies(conn: sqlite3.Connection, window_days: int = BASELINE_WINDOW_DAYS) -> list[dict]:
    """Compares each metric's most recent value against its personal
    baseline; returns deviations with |z| >= ANOMALY_Z. Empty list means
    either nothing deviates or there isn't enough history yet to say --
    both are honest, silent outcomes, not distinguished here (callers
    that care can check get_baselines() separately)."""
    anomalies = []
    for spec in METRIC_SPECS:
        baseline = compute_baseline(_window_values(conn, spec, window_days))
        if baseline is None:
            continue
        latest = _latest_value(conn, spec)
        if latest is None:
            continue
        z = zscore(latest, baseline)
        if z is None or abs(z) < ANOMALY_Z:
            continue
        anomalies.append(
            {
                "metric": spec.name,
                "display_name": spec.display_name,
                "unit": spec.unit,
                "value": latest,
                "baseline_mean": baseline["mean"],
                "baseline_std": baseline["std"],
                "n": baseline["n"],
                "z_score": z,
                "direction": "above" if z > 0 else "below",
                "serious": abs(z) >= SERIOUS_Z,
            }
        )
    return anomalies


def format_anomaly(a: dict) -> str:
    """One-line human-readable rendering, shared by brief/hook/digest so
    the wording stays consistent everywhere an anomaly gets surfaced."""
    return (
        f"{a['display_name']} {a['value']:.1f}{a['unit']} is {a['direction']} your "
        f"{a['n']}-day baseline ({a['baseline_mean']:.1f}{a['unit']} ± {a['baseline_std']:.1f}, "
        f"z={a['z_score']:.1f})"
    )
