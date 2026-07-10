"""SessionStart hook payload for health-aware Claude sessions.

This is the piece that makes cadence more than a data viewer: every first
Claude session of the day opens with the user's real physiological state
injected as context, plus a one-line adaptive hint when the numbers
warrant one -- so the assistant can actually calibrate to how the human
is doing (defer the marathon build on a 40% recovery day, flag the 5-hour
night) instead of working blind.

Injection cadence, per rajan's explicit choice: FIRST SESSION OF THE DAY
only, then silent -- mirroring the reminders-hook convention that a hook
which speaks every single session becomes noise nobody reads. ONE
exception: if a NEW serious baseline anomaly (|z| >= SERIOUS_Z) appears
after the day's first injection -- e.g. the 8pm auto-sync lands a real
deviation that wasn't there at 8am -- a focused alert fires even on a
later session, because a genuine new health signal outranks the
once-daily quota. Both the "injected today" flag and the set of serious
anomaly metrics already surfaced today live in ~/.cadence/hook-state.json,
so a metric already flagged once doesn't re-fire every session for the
rest of the day.

The hook must NEVER block or break a session: no network calls (reads the
local SQLite store only), and every failure path returns silence rather
than raising -- a health hook that crashes session startup would be worse
than no hook at all. The consuming script
(~/.claude/scripts/cadence-session-hook.py) stays a thin subprocess shim;
all logic lives here where it's testable.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from cadence import baselines, brief, store

HOOK_STATE_PATH = Path.home() / ".cadence" / "hook-state.json"

_STALE_AFTER_DAYS = 3
_LOW_RECOVERY_BELOW = 50
_HIGH_RECOVERY_FROM = 85
_SHORT_SLEEP_BELOW_HOURS = 6.0


def _load_state(state_path: Path) -> dict:
    try:
        return json.loads(state_path.read_text())
    except (OSError, ValueError):
        return {}


def _save_state(state_path: Path, state: dict) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state))


def _adaptive_hints(conn) -> list[str]:
    """Deterministic, honest, threshold-based hints -- observations with a
    suggestion, never medical claims. Phase B replaces the fixed
    thresholds with personal-baseline deviations."""
    hints: list[str] = []

    recovery = brief._latest_recovery(conn)
    if recovery and recovery.get("recovery_score_percent") is not None:
        score = recovery["recovery_score_percent"]
        if score < _LOW_RECOVERY_BELOW:
            hints.append(
                f"Low recovery today ({score:.0f}%) -- a good day to favor review, planning, "
                "and lighter work over marathon builds or high-stakes irreversible changes."
            )
        elif score >= _HIGH_RECOVERY_FROM:
            hints.append(f"High recovery today ({score:.0f}%) -- good day for the heavy build.")
        # Staleness: if the newest recovery is old, the brief is describing
        # the past -- say so rather than presenting stale data as current.
        rec_date = recovery.get("date")
        if rec_date:
            age_days = (date.today() - date.fromisoformat(rec_date)).days
            if age_days >= _STALE_AFTER_DAYS:
                hints.append(
                    f"Health data is {age_days} days stale (last synced recovery: {rec_date}) -- "
                    "run `cadence sync` to refresh."
                )

    sleep, _source = brief._latest_sleep(conn)
    if sleep and sleep.get("duration_seconds"):
        hours = sleep["duration_seconds"] / 3600
        # Only flag short sleep if the session is recent enough to be
        # "last night," not a stale row from an old import.
        end = datetime.fromisoformat(str(sleep["end_time"]).replace("Z", "+00:00"))
        if hours < _SHORT_SLEEP_BELOW_HOURS and datetime.now(timezone.utc) - end < timedelta(hours=20):
            hints.append(f"Short sleep last night ({hours:.1f}h) -- factor that into pacing today.")

    return hints


def _new_serious_anomaly_alert(conn, state: dict, state_path: Path, today: str) -> str | None:
    """Called on sessions AFTER the day's first injection already fired.
    Stays silent unless a serious baseline anomaly exists now that wasn't
    already surfaced today -- e.g. the 8pm sync landed a real deviation
    the 8am one didn't have. A metric already flagged today never re-fires
    (tracked via serious_anomaly_metrics in state), so this can't turn
    into per-session noise."""
    current = baselines.detect_anomalies(conn)
    current_serious = {a["metric"]: a for a in current if a["serious"]}
    previously_seen = set(state.get("serious_anomaly_metrics", []))
    new_metrics = set(current_serious) - previously_seen
    if not new_metrics:
        return None

    lines = [baselines.format_anomaly(current_serious[m]) for m in sorted(new_metrics)]
    state["serious_anomaly_metrics"] = sorted(set(current_serious))
    _save_state(state_path, state)
    return f"cadence -- new health signal today ({today}): " + "; ".join(lines)


def hook_payload(state_path: Path | None = None, db_path: Path | None = None) -> str | None:
    """Returns the additionalContext string to inject, or None for silence.
    Silent when: already injected today with no new serious anomaly since,
    the store doesn't exist yet, or anything at all goes wrong (never
    break session startup)."""
    if state_path is None:
        state_path = HOOK_STATE_PATH
    try:
        today = date.today().isoformat()
        state = _load_state(state_path)
        already_injected_today = state.get("last_injected_date") == today

        effective_db = db_path if db_path is not None else store.DEFAULT_DB_PATH
        if not Path(effective_db).exists():
            return None  # nothing ingested yet -- stay out of the way

        conn = store.connect(effective_db)
        try:
            if already_injected_today:
                return _new_serious_anomaly_alert(conn, state, state_path, today)

            context = brief.health_context(conn)
            if context.startswith("No recent sleep data") and "No recovery" in context:
                # All-placeholder brief. Two very different situations
                # render identically here, and they deserve different
                # behavior: a truly empty store (nothing ever ingested)
                # should stay silent -- but a store with real historical
                # rows that have simply gone stale should nudge for a
                # re-sync, otherwise the hook goes silent *forever* the
                # moment data ages past the brief's lookback window and
                # nobody ever finds out why.
                has_history = conn.execute(
                    "SELECT EXISTS(SELECT 1 FROM recovery) OR EXISTS(SELECT 1 FROM sleep)"
                ).fetchone()[0]
                if not has_history:
                    return None
                newest = conn.execute("SELECT MAX(date) FROM recovery").fetchone()[0]
                _save_state(state_path, {"last_injected_date": today, "serious_anomaly_metrics": []})
                detail = f" (newest recovery: {newest})" if newest else ""
                return (
                    f"Rajan's health context (cadence, {today}): no recent data -- the local "
                    f"store has gone stale{detail}. Run `cadence sync` (WHOOP) and/or "
                    "`cadence import-apple-health` to refresh."
                )
            hints = _adaptive_hints(conn)
            serious_now = sorted({a["metric"] for a in baselines.detect_anomalies(conn) if a["serious"]})
        finally:
            conn.close()

        lines = [f"Rajan's health context (cadence, first session today, {today}):", context]
        if hints:
            lines.append("Adaptive hints: " + " ".join(hints))

        # health_context() already renders any anomalies inline (see
        # brief.py), so this first injection covers them too -- seeding
        # serious_anomaly_metrics here is what lets _new_serious_anomaly_alert
        # correctly recognize them as "already seen" rather than re-firing
        # on the very next session.
        _save_state(state_path, {"last_injected_date": today, "serious_anomaly_metrics": serious_now})
        return "\n".join(lines)
    except Exception:
        return None  # a health hook must never break a session


def print_hook_json(payload: str | None) -> None:
    """Emits the SessionStart hookSpecificOutput JSON Claude Code expects
    (same shape as usage-session-hook.py); prints nothing when silent."""
    if not payload:
        return
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": payload,
                }
            }
        )
    )
