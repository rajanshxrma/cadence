"""Generates health_context() -- the natural-language brief that's the
actual point of cadence: giving Claude real, current knowledge of how
rajan is doing (sleep, recovery, recent strain/workouts, notable trends)
instead of working blind.

Source precedence, stated explicitly rather than hidden in a merge
algorithm (see store.py's module docstring for why): WHOOP is the only
source for recovery/strain -- Apple Health has no directly comparable
computed score, so when WHOOP recovery isn't available this reports raw
Apple Health vitals (resting heart rate, HRV-SDNN) honestly labeled as
"not a recovery score," not silently mapped into WHOOP's fields. For
sleep, WHOOP wins when both sources cover roughly the same night (it's
purpose-built for sleep staging); Apple Health's own sleep detection is
used when it's the only source available, not discarded.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from cadence import baselines, store

_SLEEP_SAME_NIGHT_WINDOW = timedelta(hours=12)


def _parse_iso(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def _latest_sleep(conn: sqlite3.Connection, lookback_days: int = 3) -> tuple[dict | None, str | None]:
    start = (date.today() - timedelta(days=lookback_days)).isoformat()
    end = (date.today() + timedelta(days=1)).isoformat()
    whoop_rows = store.get_sleep(conn, start, end, source="whoop")
    ah_rows = store.get_sleep(conn, start, end, source="apple_health")
    whoop_latest = dict(whoop_rows[0]) if whoop_rows else None
    ah_latest = dict(ah_rows[0]) if ah_rows else None

    if whoop_latest and ah_latest:
        w_start, a_start = _parse_iso(whoop_latest["start_time"]), _parse_iso(ah_latest["start_time"])
        if abs(w_start - a_start) < _SLEEP_SAME_NIGHT_WINDOW or w_start >= a_start:
            return whoop_latest, "whoop"
        return ah_latest, "apple_health"
    if whoop_latest:
        return whoop_latest, "whoop"
    if ah_latest:
        return ah_latest, "apple_health"
    return None, None


def dedupe_sleep_rows(rows: list[dict]) -> list[dict]:
    """Drops Apple Health sleep rows that cover the same night as a WHOOP
    row (start times within _SLEEP_SAME_NIGHT_WINDOW of each other) --
    WHOOP wins per the precedence rule in this module's docstring. Without
    this, a consumer summing durations across the raw combined rows would
    double-count every night both sources recorded. Used by the MCP
    get_sleep tool; brief's own _latest_sleep applies the same rule for
    just the latest night."""
    whoop_starts = [_parse_iso(r["start_time"]) for r in rows if r["source"] == "whoop"]
    out = []
    for row in rows:
        if row["source"] == "apple_health":
            row_start = _parse_iso(row["start_time"])
            if any(abs(row_start - w) < _SLEEP_SAME_NIGHT_WINDOW for w in whoop_starts):
                continue
        out.append(row)
    return out


def _latest_recovery(conn: sqlite3.Connection, lookback_days: int = 3) -> dict | None:
    start = (date.today() - timedelta(days=lookback_days)).isoformat()
    end = (date.today() + timedelta(days=1)).isoformat()
    rows = store.get_recovery(conn, start, end, source="whoop")
    return dict(rows[0]) if rows else None


def _apple_health_vitals(conn: sqlite3.Connection, lookback_days: int = 3) -> dict:
    start = (date.today() - timedelta(days=lookback_days)).isoformat()
    end = (date.today() + timedelta(days=1)).isoformat()
    out = {}
    for metric in ("resting_heart_rate_bpm", "hrv_sdnn_ms"):
        rows = store.get_daily_metric(conn, metric, start, end)
        if rows:
            out[metric] = dict(rows[-1])  # ordered ASC -- last is most recent
    return out


def _recent_workouts(conn: sqlite3.Connection, lookback_days: int = 3) -> list[dict]:
    start = (date.today() - timedelta(days=lookback_days)).isoformat()
    end = (date.today() + timedelta(days=1)).isoformat()
    whoop = [dict(r) for r in store.get_workouts(conn, start, end, source="whoop")]
    ah = [dict(r) for r in store.get_workouts(conn, start, end, source="apple_health")]
    combined = whoop + ah
    combined.sort(key=lambda r: r["start_time"], reverse=True)
    return combined


def _trend(conn: sqlite3.Connection, metric_name: str, window_days: int = 7) -> dict | None:
    """Compares the average of `metric_name` over the last `window_days`
    against the `window_days` before that -- used for e.g. "steps up/down
    X% vs last week." Returns None if there's no recent data at all.

    Two real bugs have shipped in this function's window math -- both are
    documented here so neither regresses. (1) Boundary overlap: windows are
    inclusive-inclusive on both ends (get_daily_metric filters
    `date >= start AND date <= end`), so the two windows must span disjoint
    date sets -- naively using `today - window_days` as both the recent
    start and the prior end put that day in both windows. Caught by
    `tests/test_brief.py::test_trend_computes_delta_percent`. (2) Partial-
    day bias: the recent window originally included *today*, an incomplete
    day -- a brief run mid-morning counted a few hundred steps as a full
    day, dragging the weekly average down hard. Found against real data,
    not synthetic: the first live run on a real Apple Health import
    reported steps "down 56% vs the week before," partly an artifact of a
    3am run counting that morning as a whole day. Both windows now cover
    complete days only, ending at yesterday."""
    yesterday = date.today() - timedelta(days=1)
    recent_start = (yesterday - timedelta(days=window_days - 1)).isoformat()
    recent_end = yesterday.isoformat()
    prior_start = (yesterday - timedelta(days=window_days * 2 - 1)).isoformat()
    prior_end = (yesterday - timedelta(days=window_days)).isoformat()

    recent = [r["value"] for r in store.get_daily_metric(conn, metric_name, recent_start, recent_end)]
    prior = [r["value"] for r in store.get_daily_metric(conn, metric_name, prior_start, prior_end)]
    if not recent:
        return None
    recent_avg = sum(recent) / len(recent)
    prior_avg = (sum(prior) / len(prior)) if prior else None
    delta_percent = ((recent_avg - prior_avg) / prior_avg * 100) if prior_avg else None
    return {"recent_avg": recent_avg, "prior_avg": prior_avg, "delta_percent": delta_percent}


def health_context(conn: sqlite3.Connection) -> str:
    """The main entry point -- a natural-language summary of recent
    physiological state. Shared by the MCP `health_context` tool and the
    `cadence brief` CLI command, so both surfaces stay consistent."""
    lines: list[str] = []

    sleep, sleep_source = _latest_sleep(conn)
    if sleep:
        hours = (sleep["duration_seconds"] or 0) / 3600
        label = "WHOOP" if sleep_source == "whoop" else "Apple Health"
        parts = [f"Last sleep ({label}): {hours:.1f}h"]
        if sleep.get("performance_percent") is not None:
            parts.append(f"performance {sleep['performance_percent']:.0f}%")
        if sleep.get("efficiency_percent") is not None:
            parts.append(f"efficiency {sleep['efficiency_percent']:.0f}%")
        if sleep.get("rem_seconds"):
            parts.append(f"REM {(sleep['rem_seconds'] / 60):.0f}min")
        if sleep.get("deep_seconds"):
            parts.append(f"deep {(sleep['deep_seconds'] / 60):.0f}min")
        lines.append(", ".join(parts) + ".")
    else:
        lines.append("No recent sleep data (sync WHOOP or import Apple Health to populate).")

    recovery = _latest_recovery(conn)
    if recovery and recovery.get("recovery_score_percent") is not None:
        parts = [f"Recovery (WHOOP): {recovery['recovery_score_percent']:.0f}%"]
        if recovery.get("hrv_rmssd_milli") is not None:
            parts.append(f"HRV {recovery['hrv_rmssd_milli']:.0f}ms")
        if recovery.get("resting_heart_rate") is not None:
            parts.append(f"RHR {recovery['resting_heart_rate']:.0f}bpm")
        lines.append(", ".join(parts) + ".")
    else:
        vitals = _apple_health_vitals(conn)
        if vitals:
            # Honest framing: raw Apple Health vitals, NOT a computed
            # recovery score -- Apple Health has no equivalent to WHOOP's.
            parts = ["No WHOOP recovery score available; raw Apple Health vitals"]
            if "resting_heart_rate_bpm" in vitals:
                parts.append(f"RHR {vitals['resting_heart_rate_bpm']['value']:.0f}bpm")
            if "hrv_sdnn_ms" in vitals:
                parts.append(f"HRV(SDNN) {vitals['hrv_sdnn_ms']['value']:.0f}ms")
            lines.append(", ".join(parts) + ".")
        else:
            lines.append("No recovery or vitals data available.")

    workouts = _recent_workouts(conn)
    if workouts:
        w = workouts[0]
        label = "WHOOP" if w["source"] == "whoop" else "Apple Health"
        parts = [f"Most recent workout ({label}): {w['activity_type'] or 'unknown activity'}"]
        if w.get("strain") is not None:
            parts.append(f"strain {w['strain']:.1f}")
        if w.get("calories") is not None:
            parts.append(f"{w['calories']:.0f} kcal")
        if w.get("duration_seconds") is not None:
            parts.append(f"{(w['duration_seconds'] / 60):.0f}min")
        plural = "" if len(workouts) == 1 else "s"
        lines.append(", ".join(parts) + f" ({len(workouts)} workout{plural} in the last 3 days).")
    else:
        lines.append("No workouts logged in the last 3 days.")

    steps_trend = _trend(conn, "step_count")
    if steps_trend and steps_trend["delta_percent"] is not None:
        direction = "up" if steps_trend["delta_percent"] > 0 else "down"
        lines.append(
            f"Step count trend: {steps_trend['recent_avg']:.0f}/day this week, "
            f"{direction} {abs(steps_trend['delta_percent']):.0f}% vs the week before."
        )

    # Personal-baseline anomalies -- omitted entirely (not "none found")
    # when there isn't 14+ days of history yet, per baselines.py's honesty
    # guardrail; only appears here when there's something real to say.
    anomalies = baselines.detect_anomalies(conn)
    if anomalies:
        for a in anomalies:
            tag = " [SERIOUS]" if a["serious"] else ""
            lines.append(f"⚠ {baselines.format_anomaly(a)}{tag}")

    return "\n".join(lines)
