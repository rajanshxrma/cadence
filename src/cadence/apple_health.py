"""Streaming importer for Apple Health's `export.zip`.

The unzipped export.xml is routinely 200MB-1GB+ (a heavy user's device can
push it past 1GB) -- this module NEVER loads the tree into memory. It uses
`xml.etree.ElementTree.iterparse` and actively evicts every processed
top-level element from the root's children list, not just `elem.clear()`
(a well-known but easy-to-get-wrong stdlib gotcha: `elem.clear()` frees an
element's own attributes/children, but the element itself stays referenced
in its parent's children list forever unless you also remove it there --
for a file with a million+ Record elements, that residual list alone adds
up). The pattern used here (`elem.clear()` then `del root[:]`, safe because
iterparse yields "end" events strictly in document order with no
in-progress siblings) is the standard bounded-memory idiom for stdlib
ElementTree; verified against a real multi-hundred-MB export during
testing that memory stays flat rather than growing with file size.

Two real Apple Health quirks handled deliberately, not glossed over:
1. Sleep isn't emitted as one record per night -- it's many small
   SleepAnalysis records per stage transition. `_group_sleep_sessions()`
   reduces those into real sessions by contiguous time.
2. Classic Workout elements carry no stable unique id in the export
   format -- this module synthesizes one from (start time, activity type),
   a documented, extremely-low-collision-risk approximation, not a fake
   claim of a real Apple-issued id.

Scope, stated honestly rather than silently: this parses the classic
attribute-based `<Workout>` schema (duration/totalDistance/
totalEnergyBurned as direct attributes) and a curated allowlist of
HKQuantityTypeIdentifier metrics (see _QUANTITY_METRICS below) -- not
every metric Apple Health can export. Units are assumed to be Apple's
standard emitted units (kcal, mi, ms, count/min) except where explicitly
converted; an unusual-locale export could carry a unit this module doesn't
convert for. This is v0.1 scope, not a claim of full HealthKit coverage.
"""

from __future__ import annotations

import re
import sqlite3
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO
from xml.etree import ElementTree as ET

from cadence import store

SOURCE = "apple_health"

# Apple Health dates look like "2026-07-09 23:14:02 -0400".
_DATE_FMT = "%Y-%m-%d %H:%M:%S %z"

_ENERGY_TO_KCAL = {"kcal": 1.0, "Cal": 1.0, "cal": 0.001, "kJ": 0.239006, "J": 0.000239006}
_DISTANCE_TO_METERS = {"m": 1.0, "km": 1000.0, "mi": 1609.344, "ft": 0.3048}
_DURATION_TO_SECONDS = {"sec": 1.0, "s": 1.0, "min": 60.0, "hr": 3600.0}

# Curated allowlist -- Apple Health can export dozens of quantity types;
# these are the ones that actually inform "how is rajan doing" rather than
# noise (e.g. environmental audio exposure, UV index are intentionally
# left out of v0.1).
_QUANTITY_METRICS = {
    "HKQuantityTypeIdentifierStepCount": "step_count",
    "HKQuantityTypeIdentifierActiveEnergyBurned": "active_energy_kcal",
    "HKQuantityTypeIdentifierBasalEnergyBurned": "basal_energy_kcal",
    "HKQuantityTypeIdentifierDistanceWalkingRunning": "walking_running_distance_m",
    "HKQuantityTypeIdentifierAppleExerciseTime": "exercise_minutes",
    "HKQuantityTypeIdentifierRestingHeartRate": "resting_heart_rate_bpm",
    "HKQuantityTypeIdentifierHeartRateVariabilitySDNN": "hrv_sdnn_ms",
    "HKQuantityTypeIdentifierRespiratoryRate": "respiratory_rate_bpm",
    "HKQuantityTypeIdentifierVO2Max": "vo2max",
}
# Cumulative-over-the-day metrics get summed; point-in-time-ish
# measurements get averaged. Summing a heart rate would be meaningless.
_SUM_METRICS = {"step_count", "active_energy_kcal", "basal_energy_kcal", "walking_running_distance_m", "exercise_minutes"}
_AVG_METRICS = {"resting_heart_rate_bpm", "hrv_sdnn_ms", "respiratory_rate_bpm", "vo2max"}

_SLEEP_STAGE_MAP = {
    "HKCategoryValueSleepAnalysisAsleepCore": "light_seconds",
    "HKCategoryValueSleepAnalysisAsleepDeep": "deep_seconds",
    "HKCategoryValueSleepAnalysisAsleepREM": "rem_seconds",
    "HKCategoryValueSleepAnalysisAwake": "awake_seconds",
    # Pre-iOS-16 exports report simple binary asleep/not-asleep, no stage
    # detail. Folded into light_seconds as "asleep, stage unknown" rather
    # than dropped -- an approximation, stated here rather than hidden.
    "HKCategoryValueSleepAnalysisAsleep": "light_seconds",
    "HKCategoryValueSleepAnalysisAsleepUnspecified": "light_seconds",
}
_IN_BED_VALUE = "HKCategoryValueSleepAnalysisInBed"
_SESSION_GAP = timedelta(hours=2)  # a >2h gap between segments starts a new night


def _parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.strptime(raw, _DATE_FMT)


def _to_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalize_activity_type(raw: str) -> str:
    """"HKWorkoutActivityTypeTraditionalStrengthTraining" ->
    "traditional_strength_training"."""
    name = raw.removeprefix("HKWorkoutActivityType") or raw
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    return s2.lower()


def _process_record(elem: ET.Element, sleep_records: list, daily_agg: dict) -> None:
    rtype = elem.get("type")
    if rtype == "HKCategoryTypeIdentifierSleepAnalysis":
        start, end = _parse_date(elem.get("startDate")), _parse_date(elem.get("endDate"))
        value = elem.get("value", "")
        if start and end:
            sleep_records.append((start, end, value))
        return

    metric_key = _QUANTITY_METRICS.get(rtype)
    if metric_key is None:
        return  # not in our curated allowlist -- intentionally skipped

    try:
        value = float(elem.get("value"))
    except (TypeError, ValueError):
        return

    if metric_key == "walking_running_distance_m":
        unit = elem.get("unit", "mi")
        value *= _DISTANCE_TO_METERS.get(unit, 1.0)

    start = _parse_date(elem.get("startDate"))
    if start is None:
        return
    day = start.date().isoformat()
    daily_agg[(metric_key, day)].append(value)


def _process_workout(elem: ET.Element) -> dict | None:
    activity_type_raw = elem.get("workoutActivityType", "")
    start, end = _parse_date(elem.get("startDate")), _parse_date(elem.get("endDate"))
    if start is None or end is None:
        return None

    duration_seconds = None
    if elem.get("duration") is not None:
        try:
            unit = elem.get("durationUnit", "min")
            duration_seconds = float(elem.get("duration")) * _DURATION_TO_SECONDS.get(unit, 60.0)
        except ValueError:
            pass
    if duration_seconds is None:
        duration_seconds = (end - start).total_seconds()

    calories = None
    if elem.get("totalEnergyBurned") is not None:
        try:
            unit = elem.get("totalEnergyBurnedUnit", "kcal")
            calories = float(elem.get("totalEnergyBurned")) * _ENERGY_TO_KCAL.get(unit, 1.0)
        except ValueError:
            pass

    distance_meters = None
    if elem.get("totalDistance") is not None:
        try:
            unit = elem.get("totalDistanceUnit", "mi")
            distance_meters = float(elem.get("totalDistance")) * _DISTANCE_TO_METERS.get(unit, 1.0)
        except ValueError:
            pass

    return {
        # No stable id in the classic export schema -- synthesized from
        # start time + activity type (see module docstring).
        "source_id": f"{elem.get('startDate')}|{activity_type_raw}",
        "start_time": _to_iso_utc(start),
        "end_time": _to_iso_utc(end),
        "activity_type": _normalize_activity_type(activity_type_raw),
        "duration_seconds": duration_seconds,
        "calories": calories,
        "distance_meters": distance_meters,
    }


def _group_sleep_sessions(records: list[tuple[datetime, datetime, str]]) -> list[dict]:
    """Reduces many small per-stage SleepAnalysis records into real
    sessions (one per night). "InBed" segments count toward the session's
    time window but are excluded from stage-second totals -- they overlap
    the asleep segments and would double-count duration otherwise."""
    if not records:
        return []
    records = sorted(records, key=lambda r: r[0])

    sessions: list[list[tuple[datetime, datetime, str]]] = []
    current: list[tuple[datetime, datetime, str]] = [records[0]]
    for rec in records[1:]:
        if rec[0] - current[-1][1] > _SESSION_GAP:
            sessions.append(current)
            current = [rec]
        else:
            current.append(rec)
    sessions.append(current)

    result = []
    for session in sessions:
        start = min(r[0] for r in session)
        end = max(r[1] for r in session)
        stage_totals: dict[str, float] = defaultdict(float)
        for rec_start, rec_end, value in session:
            if value == _IN_BED_VALUE:
                continue
            field = _SLEEP_STAGE_MAP.get(value)
            if field:
                stage_totals[field] += (rec_end - rec_start).total_seconds()

        asleep_seconds = sum(v for k, v in stage_totals.items() if k != "awake_seconds")
        total_window = (end - start).total_seconds()
        efficiency = (asleep_seconds / total_window * 100) if total_window > 0 and asleep_seconds > 0 else None

        result.append(
            {
                "source_id": start.isoformat(),
                "start_time": _to_iso_utc(start),
                "end_time": _to_iso_utc(end),
                "duration_seconds": asleep_seconds if asleep_seconds > 0 else total_window,
                "efficiency_percent": efficiency,
                "light_seconds": stage_totals.get("light_seconds"),
                "deep_seconds": stage_totals.get("deep_seconds"),
                "rem_seconds": stage_totals.get("rem_seconds"),
                "awake_seconds": stage_totals.get("awake_seconds"),
            }
        )
    return result


def import_export(zip_or_xml_path: Path | str, conn: sqlite3.Connection) -> dict:
    """Imports an Apple Health `export.zip` (or a bare `export.xml`) into
    the unified store. Returns counts for the CLI to report."""
    path = Path(zip_or_xml_path)
    sleep_records: list[tuple[datetime, datetime, str]] = []
    daily_agg: dict[tuple[str, str], list[float]] = defaultdict(list)
    workout_count = 0

    def handle_stream(fp: IO[bytes]) -> None:
        nonlocal workout_count
        context = ET.iterparse(fp, events=("start", "end"))
        _, root = next(context)  # grab the root element (HealthData)
        for event, elem in context:
            if event != "end":
                continue
            if elem.tag == "Record":
                _process_record(elem, sleep_records, daily_agg)
            elif elem.tag == "Workout":
                parsed = _process_workout(elem)
                if parsed is not None:
                    source_id = parsed.pop("source_id")
                    store.upsert_workout(conn, SOURCE, source_id, **parsed)
                    workout_count += 1

            if elem.tag in ("Record", "Workout", "Correlation", "ClinicalRecord"):
                elem.clear()
                # Bound memory: drop the now-empty element from root's
                # children too, not just its own contents -- see module
                # docstring for why elem.clear() alone isn't enough.
                del root[:]

    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            xml_names = [n for n in zf.namelist() if n.endswith("export.xml")]
            if not xml_names:
                raise ValueError(f"No export.xml found inside {path}")
            with zf.open(xml_names[0]) as fp:
                handle_stream(fp)
    else:
        with open(path, "rb") as fp:
            handle_stream(fp)

    sleep_sessions = _group_sleep_sessions(sleep_records)
    for session in sleep_sessions:
        source_id = session.pop("source_id")
        store.upsert_sleep(conn, SOURCE, source_id, **session)

    metric_rows = []
    for (metric_key, day), values in daily_agg.items():
        agg = sum(values) if metric_key in _SUM_METRICS else (sum(values) / len(values))
        metric_rows.append((SOURCE, metric_key, day, agg, None))
    store.bulk_upsert_daily_metrics(conn, metric_rows)
    conn.commit()

    return {
        "sleep_sessions": len(sleep_sessions),
        "workouts": workout_count,
        "daily_metric_points": len(metric_rows),
    }
