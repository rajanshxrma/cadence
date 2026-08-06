"""WHOOP v2 API client + normalization into cadence's unified store.

Endpoint paths and response field names below were verified 2026-07-10
against a real WHOOP account (rajan's own `cadence sync` run) -- the
endpoints, base URL, and `_normalize_*` field mappings are confirmed
correct as coded.

One real bug found and fixed during that live verification: WHOOP's
`start`/`end` query params require a FULL ISO8601 datetime
("2026-06-10T00:00:00.000Z"), not a bare date ("2026-06-10") -- passing a
bare date doesn't error clearly, it silently 404s (confirmed by direct
comparison: the identical request with a full datetime returns 200 with
real data). `_iso_datetime()` below is the fix; don't revert `sync()` back
to a bare `date.today().isoformat()` for the start/end params.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import httpx

from cadence import auth, store

BASE_URL = "https://api.prod.whoop.com/developer"
SOURCE = "whoop"

_ENDPOINTS = {
    "recovery": "/v2/recovery",
    "sleep": "/v2/activity/sleep",
    "workout": "/v2/activity/workout",
    "cycle": "/v2/cycle",
}


def _get_collection(endpoint_key: str, start: str | None = None, end: str | None = None) -> list[dict]:
    """Pages through a WHOOP v2 collection endpoint until nextToken is
    exhausted. Returns every record across all pages."""
    token = auth.get_access_token()
    headers = {"Authorization": f"Bearer {token}"}
    params: dict[str, str] = {}
    if start:
        params["start"] = start
    if end:
        params["end"] = end

    records: list[dict] = []
    next_token: str | None = None
    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=30.0) as client:
        while True:
            page_params = dict(params)
            if next_token:
                page_params["nextToken"] = next_token
            response = client.get(_ENDPOINTS[endpoint_key], params=page_params)
            if response.status_code == 401:
                # A 401 here means the stored access token is bad and the
                # refresh already happened upstream in get_access_token() --
                # i.e. the stored refresh token itself is dead (WHOOP
                # rotates it on every use; a run that refreshed but died
                # before persisting leaves it permanently stale). The fix
                # is always the same: re-run the interactive OAuth flow.
                raise auth.AuthError(
                    f"WHOOP {endpoint_key} request failed (401): {response.text} -- "
                    "the stored refresh token is likely dead. Run `cadence auth` to "
                    "re-authorize."
                )
            if response.status_code != 200:
                raise RuntimeError(f"WHOOP {endpoint_key} request failed ({response.status_code}): {response.text}")
            body = response.json()
            records.extend(body.get("records", []))
            next_token = body.get("next_token") or body.get("nextToken")
            if not next_token:
                break
    return records


def _normalize_recovery(rec: dict) -> dict | None:
    score = rec.get("score") or {}
    if rec.get("score_state") != "SCORED":
        return None  # PENDING_SCORE / UNSCORABLE -- no real numbers to store yet
    cycle_id = rec.get("cycle_id")
    created_at = rec.get("created_at", "")
    return {
        "source_id": str(cycle_id if cycle_id is not None else created_at),
        "date": created_at[:10] if created_at else None,
        "recovery_score_percent": score.get("recovery_score"),
        "hrv_rmssd_milli": score.get("hrv_rmssd_milli"),
        "resting_heart_rate": score.get("resting_heart_rate"),
        "spo2_percent": score.get("spo2_percentage"),
        "skin_temp_celsius": score.get("skin_temp_celsius"),
        "raw": rec,
    }


def _normalize_sleep(rec: dict) -> dict | None:
    if rec.get("score_state") != "SCORED":
        return None
    score = rec.get("score") or {}
    stages = score.get("stage_summary") or {}

    def _ms_to_s(key: str) -> float | None:
        val = stages.get(key)
        return val / 1000.0 if val is not None else None

    return {
        "source_id": str(rec.get("id")),
        "start_time": rec.get("start"),
        "end_time": rec.get("end"),
        "duration_seconds": _ms_to_s("total_in_bed_time_milli"),
        "performance_percent": score.get("sleep_performance_percentage"),
        "efficiency_percent": score.get("sleep_efficiency_percentage"),
        "light_seconds": _ms_to_s("total_light_sleep_time_milli"),
        "deep_seconds": _ms_to_s("total_slow_wave_sleep_time_milli"),
        "rem_seconds": _ms_to_s("total_rem_sleep_time_milli"),
        "awake_seconds": _ms_to_s("total_awake_time_milli"),
        "respiratory_rate": score.get("respiratory_rate"),
        "raw": rec,
    }


def _normalize_workout(rec: dict) -> dict | None:
    if rec.get("score_state") != "SCORED":
        return None
    score = rec.get("score") or {}
    kilojoule = score.get("kilojoule")
    # WHOOP's v2 response includes sport_name directly (e.g. "running") --
    # prefer it over the bare numeric sport_id, which isn't human-readable
    # on its own. Fall back to the id only if sport_name is ever missing,
    # rather than guessing at an unofficial id->name table.
    sport_name = rec.get("sport_name")
    if sport_name:
        activity_type = sport_name
    elif rec.get("sport_id") is not None:
        activity_type = f"whoop_sport_{rec.get('sport_id')}"
    else:
        activity_type = None
    return {
        "source_id": str(rec.get("id")),
        "start_time": rec.get("start"),
        "end_time": rec.get("end"),
        "activity_type": activity_type,
        "strain": score.get("strain"),
        "calories": (kilojoule * 0.239006) if kilojoule is not None else None,  # kJ -> kcal
        "avg_heart_rate": score.get("average_heart_rate"),
        "max_heart_rate": score.get("max_heart_rate"),
        "distance_meters": score.get("distance_meter"),
        "raw": rec,
    }


def _iso_datetime(d: date) -> str:
    """WHOOP's start/end query params require a full ISO8601 datetime, not
    a bare date -- see this module's docstring for the real bug this fixes."""
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def sync(conn: sqlite3.Connection, days: int = 30) -> dict:
    """Pulls the last `days` of recovery, sleep, and workout data and
    upserts it into the unified store. Safe to run repeatedly (idempotent
    upserts) -- this is the function `cadence sync` calls."""
    start = _iso_datetime(date.today() - timedelta(days=days))

    counts = {"recovery": 0, "sleep": 0, "workout": 0}

    for rec in _get_collection("recovery", start=start):
        normalized = _normalize_recovery(rec)
        if normalized:
            source_id = normalized.pop("source_id")
            store.upsert_recovery(conn, SOURCE, source_id, **normalized)
            counts["recovery"] += 1

    for rec in _get_collection("sleep", start=start):
        normalized = _normalize_sleep(rec)
        if normalized:
            source_id = normalized.pop("source_id")
            store.upsert_sleep(conn, SOURCE, source_id, **normalized)
            counts["sleep"] += 1

    for rec in _get_collection("workout", start=start):
        normalized = _normalize_workout(rec)
        if normalized:
            source_id = normalized.pop("source_id")
            store.upsert_workout(conn, SOURCE, source_id, **normalized)
            counts["workout"] += 1

    conn.commit()
    return counts
