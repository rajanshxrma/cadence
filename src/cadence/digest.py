"""Weekly health digest -- a dated markdown summary written into
~/ai-brain/digests/cadence/, following the same folder convention as
every other digest routine in that repo (apple-scan, inbox-guardian,
github-triage, ...).

Email delivery is DELIBERATELY NOT wired up here, even though every
other digest folder in ai-brain has a matching `.github/workflows/
email-<routine>.yml`. A parallel session flagged (2026-07-10,
~/ai-brain/pending-tasks.md, "Consolidate the tailored digest emails")
that rajan is already accumulating too many separate digest emails across
six existing pipelines and explicitly wants a consolidation conversation
before anything new is added -- shipping a seventh email action right now
would be exactly the kind of silent drift into more of the same problem
this project argues against elsewhere. The digest still gets written and
committed to ai-brain (durable value on its own: a readable weekly
record, and every other automated routine here already treats "commit to
ai-brain" as the baseline delivery, with notification as an addition, not
a replacement) -- it just doesn't email itself until that conversation
happens and a real decision gets made.
"""

from __future__ import annotations

import sqlite3
import subprocess
from datetime import date, timedelta
from pathlib import Path

from cadence import baselines, brief, store

DEFAULT_AI_BRAIN_PATH = Path.home() / "ai-brain"


def generate_digest(conn: sqlite3.Connection) -> str:
    """Returns the digest as markdown text -- pure and testable, no I/O."""
    today = date.today()
    week_start = today - timedelta(days=7)
    # sleep/workouts store full ISO timestamps, not bare dates -- a bare
    # `today.isoformat()` upper bound would lexically exclude today's own
    # rows ("2026-07-10T03:00:00+00:00" > "2026-07-10"), the same bug
    # already found once in apple_health tests; +1 day matches brief.py's
    # established buffer for exactly this reason.
    query_end = (today + timedelta(days=1)).isoformat()
    # real em-dash (U+2014), not "--": render_digest_email.py's title regex
    # requires exactly one em-dash-or-hyphen separator before the date, and
    # "--" bakes a stray trailing hyphen into the parsed title (the same
    # convention bug documented in the youtube digests -- see
    # feedwatch-routine memory / claude-memory/youtube-digest-*).
    lines = [f"# cadence health digest — {today.isoformat()}", ""]

    sleep_rows = brief.dedupe_sleep_rows(
        [dict(r) for r in store.get_sleep(conn, week_start.isoformat(), query_end)]
    )
    if sleep_rows:
        durations = [r["duration_seconds"] / 3600 for r in sleep_rows if r["duration_seconds"]]
        avg = sum(durations) / len(durations) if durations else 0.0
        lines.append(f"**Sleep:** {len(sleep_rows)} night(s) logged, avg {avg:.1f}h.")
    else:
        lines.append("**Sleep:** no data this week.")

    recovery_rows = [
        dict(r) for r in store.get_recovery(conn, week_start.isoformat(), query_end, source="whoop")
    ]
    scores = [r["recovery_score_percent"] for r in recovery_rows if r["recovery_score_percent"] is not None]
    if scores:
        lines.append(f"**Recovery (WHOOP):** avg {sum(scores) / len(scores):.0f}%, range {min(scores):.0f}-{max(scores):.0f}%.")
    else:
        lines.append("**Recovery (WHOOP):** no data this week.")

    # Rajan wears WHOOP continuously -- "no data" for the whole week almost
    # always means the sync pipeline died (WHOOP token expiry, DNS at wake,
    # etc.), not that nothing happened. Surface that distinction loudly
    # instead of reporting a clean "no data this week" that reads as normal.
    latest_recovery = store.get_recovery(conn, "0000-01-01", query_end, source="whoop")
    latest_recovery = [dict(r) for r in latest_recovery]
    if latest_recovery:
        latest_date = max(r["date"] for r in latest_recovery if r.get("date"))
        stale_days = (today - date.fromisoformat(latest_date)).days
        if stale_days > 2:
            lines.append(
                f"**⚠ Sync stale:** newest WHOOP recovery row is from {latest_date} "
                f"({stale_days} days ago) -- the sync pipeline likely needs attention "
                f"(run `cadence auth` if it's a token expiry), this is not an actual "
                f"data gap."
            )
    else:
        lines.append(
            "**⚠ Sync stale:** no WHOOP recovery rows exist at all -- the sync "
            "pipeline has likely never completed successfully."
        )

    workouts = [dict(r) for r in store.get_workouts(conn, week_start.isoformat(), query_end)]
    if workouts:
        by_source = {"whoop": 0, "apple_health": 0}
        for w in workouts:
            by_source[w["source"]] = by_source.get(w["source"], 0) + 1
        lines.append(f"**Workouts:** {len(workouts)} logged (WHOOP: {by_source.get('whoop', 0)}, Apple Health: {by_source.get('apple_health', 0)}).")
    else:
        lines.append("**Workouts:** none logged this week.")

    trend = brief._trend(conn, "step_count")
    if trend and trend["delta_percent"] is not None:
        direction = "up" if trend["delta_percent"] > 0 else "down"
        lines.append(
            f"**Steps:** {trend['recent_avg']:.0f}/day this week, "
            f"{direction} {abs(trend['delta_percent']):.0f}% vs last week."
        )

    current_baselines = baselines.get_baselines(conn)
    lines.append("")
    lines.append("## Personal baselines (30-day)")
    if current_baselines:
        for b in current_baselines.values():
            lines.append(f"- {b['display_name']}: {b['mean']:.1f} ± {b['std']:.1f}{b['unit']} (n={b['n']})")
    else:
        lines.append(f"Not enough history yet (need {baselines.MIN_BASELINE_DAYS}+ days per metric).")

    anomalies_now = baselines.detect_anomalies(conn)
    if anomalies_now:
        lines.append("")
        lines.append("## Current deviations")
        for a in anomalies_now:
            tag = " **[SERIOUS]**" if a["serious"] else ""
            lines.append(f"- {baselines.format_anomaly(a)}{tag}")

    return "\n".join(lines)


def write_digest(conn: sqlite3.Connection, ai_brain_path: Path = DEFAULT_AI_BRAIN_PATH, narrate: bool = False) -> Path:
    """Writes today's digest to ai_brain_path/digests/cadence/<date>.md.
    Pure file write -- does not commit or push (see commit_and_push_digest).

    narrate=True attempts on-device narration (see narrate.py) and
    inserts it after the title if generation succeeds. If it's
    unavailable for any reason, the digest is written exactly as it
    always was -- narration is a bonus layer, not a dependency -- with a
    one-line, honest note that it was requested but unavailable this run
    (only shown when narrate=True was actually passed, so digests that
    never asked for narration stay clean)."""
    content = generate_digest(conn)
    if narrate:
        from cadence import narrate as narrate_module

        narration = narrate_module.narrate_digest(content)
        if narration:
            content = narrate_module.insert_narration(content, narration)
        else:
            content += "\n\n_(On-device narration was requested but unavailable this run.)_"

    out_dir = ai_brain_path / "digests" / "cadence"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{date.today().isoformat()}.md"
    out_path.write_text(content)
    return out_path


def commit_and_push_digest(digest_path: Path, ai_brain_path: Path = DEFAULT_AI_BRAIN_PATH) -> None:
    """ai-brain is private -- auto-commit/push with no confirmation, per
    rajan's standing rule (private repos push automatically; only public
    repos need a yes/no each time). Pulls first: ai-brain has several
    other automated routines (Sunday Service, apple-scan, ...) pushing to
    the same branch, and skipping the pull makes divergence silent until
    this push fails. Raises CalledProcessError on any failure rather than
    swallowing it -- a silently-failed digest commit is worse than a loud
    one, since nothing else would ever surface the gap."""
    subprocess.run(["git", "-C", str(ai_brain_path), "pull"], check=True)
    subprocess.run(["git", "-C", str(ai_brain_path), "add", str(digest_path)], check=True)
    subprocess.run(
        # no colon in the message -- rajan's commit-message hook rejects any
        # structural-prefix colon ("cadence: ..."), which silently failed
        # this exact commit on 2026-07-26 and 2026-08-02 (see
        # ~/.cadence/digest.err.log) and left the digest written but never
        # landed in git.
        ["git", "-C", str(ai_brain_path), "commit", "-m", f"added weekly health digest {date.today().isoformat()}"],
        check=True,
    )
    subprocess.run(["git", "-C", str(ai_brain_path), "push"], check=True)
