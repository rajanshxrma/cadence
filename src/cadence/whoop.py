"""WHOOP v2 API client + normalization into cadence's unified store.

Endpoint paths and field names below are built to WHOOP's published v2
docs (developer.whoop.com/api/, checked 2026-07-10) -- this repo has no
live WHOOP account to test against during development, so the exact
nested response field names (score.recovery_score, score.stage_summary...)
are best-documented-effort, not confirmed against a real payload. Treat
the first real `cadence sync` as the actual verification step (see
README's Setup section) -- if WHOOP's real response shape differs from
what's coded here, `_normalize_*` is the only place that should need
fixing; the pagination/HTTP plumbing below is unlikely to be the problem.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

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
    return {
        "source_id": str(rec.get("id")),
        "start_time": rec.get("start"),
        "end_time": rec.get("end"),
        "activity_type": f"whoop_sport_{rec.get('sport_id')}" if rec.get("sport_id") is not None else None,
        "strain": score.get("strain"),
        "calories": (kilojoule * 0.239006) if kilojoule is not None else None,  # kJ -> kcal
        "avg_heart_rate": score.get("average_heart_rate"),
        "max_heart_rate": score.get("max_heart_rate"),
        "distance_meters": score.get("distance_meter"),
        "raw": rec,
    }


def sync(conn: sqlite3.Connection, days: int = 30) -> dict:
    """Pulls the last `days` of recovery, sleep, and workout data and
    upserts it into the unified store. Safe to run repeatedly (idempotent
    upserts) -- this is the function `cadence sync` calls."""
    start = (date.today() - timedelta(days=days)).isoformat()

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
