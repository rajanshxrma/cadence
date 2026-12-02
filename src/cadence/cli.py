"""CLI entrypoint: `cadence auth`, `cadence sync`, `cadence import-apple-health <path>`,
`cadence brief`, `cadence baseline`, `cadence hook`, `cadence digest`, `cadence mirror`,
`cadence config`, `cadence mcp`."""

import argparse
import json
import subprocess
import sys
import time

import httpx

from cadence import auth, baselines, brief, config as config_module, correlate, digest, store, whoop
from cadence import apple_health as apple_health_module

# The 08:00/20:00 launchd sync fires on a wall-clock timer, which sometimes
# lands right at wake-from-sleep -- before the network interface has DNS,
# `cadence.whoop.TOKEN_URL`'s refresh-token exchange fails with a bare
# httpx.ConnectError ("nodename nor servname provided, or not known"; see
# ~/.cadence/sync.err.log 2026-08-03/04). That's a transient network flap,
# not an auth problem, so it shouldn't need `cadence auth` -- retry a few
# times with a real gap before giving up.
_SYNC_RETRY_ATTEMPTS = 3
_SYNC_RETRY_DELAY_SECONDS = 60


def _notify(title: str, message: str) -> None:
    """macOS notification -- same osascript pattern as the existing
    usage-watch launchd job. Used only from unattended (--quiet) contexts
    where there is no terminal for anyone to read."""
    script = f'display notification "{message}" with title "{title}" sound name "Glass"'
    subprocess.run(["osascript", "-e", script], capture_output=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="cadence")
    subparsers = parser.add_subparsers(dest="command", required=True)

    auth_parser = subparsers.add_parser("auth", help="One-time WHOOP OAuth authorization")
    auth_parser.add_argument(
        "--store-client", action="store_true",
        help="Persist CADENCE_WHOOP_CLIENT_ID/SECRET from the environment into Keychain (for unattended sync), then exit",
    )

    sync_parser = subparsers.add_parser("sync", help="Pull recent WHOOP data into the local store")
    sync_parser.add_argument("--days", type=int, default=30, help="How many days back to sync (default 30)")
    sync_parser.add_argument(
        "--quiet", action="store_true",
        help="Unattended mode (launchd): print nothing on success, macOS-notify on auth failure",
    )

    import_parser = subparsers.add_parser(
        "import-apple-health", help="Import an Apple Health export.zip (or export.xml) into the local store"
    )
    import_parser.add_argument("path", help="Path to export.zip or export.xml")

    subparsers.add_parser("brief", help="Print a natural-language health summary")

    subparsers.add_parser(
        "baseline", help="Print personal 30-day baselines and any current anomalies"
    )

    subparsers.add_parser(
        "hook", help="Print the SessionStart hook JSON (first session of the day; silent otherwise)"
    )

    digest_parser = subparsers.add_parser(
        "digest", help="Write a weekly health digest to ~/ai-brain/digests/cadence/ (commits + pushes by default)"
    )
    digest_parser.add_argument(
        "--no-commit", action="store_true", help="Write the digest file only -- skip the ai-brain git commit/push"
    )
    digest_parser.add_argument(
        "--narrate", action="store_true",
        help="Attempt on-device narration (requires `pip install cadence[narrate]`); falls back to the plain digest if unavailable",
    )

    mirror_parser = subparsers.add_parser(
        "mirror", help="Correlate git commit activity, Claude usage, and health -- point it at your own repos via `cadence config`"
    )
    mirror_parser.add_argument("--window-days", type=int, default=correlate.DEFAULT_WINDOW_DAYS)

    config_parser = subparsers.add_parser("config", help="Manage personal config for `cadence mirror` (~/.cadence/config.json)")
    config_subparsers = config_parser.add_subparsers(dest="config_command", required=True)
    config_subparsers.add_parser("list", help="Print the current config")
    add_repo_parser = config_subparsers.add_parser("add-repo", help="Add a git repo path for `cadence mirror` to analyze")
    add_repo_parser.add_argument("path")
    remove_repo_parser = config_subparsers.add_parser("remove-repo", help="Remove a git repo path")
    remove_repo_parser.add_argument("path")

    subparsers.add_parser("mcp", help="Run the MCP server (stdio)")

    args = parser.parse_args()

    if args.command == "auth":
        if args.store_client:
            auth.store_client_credentials()
        else:
            auth.authorize()

    elif args.command == "sync":
        conn = store.connect()
        try:
            counts = None
            for attempt in range(1, _SYNC_RETRY_ATTEMPTS + 1):
                try:
                    counts = whoop.sync(conn, days=args.days)
                    break
                except httpx.ConnectError:
                    if attempt == _SYNC_RETRY_ATTEMPTS:
                        raise
                    time.sleep(_SYNC_RETRY_DELAY_SECONDS)
            if not args.quiet:
                print(
                    f"Synced {counts['recovery']} recovery, {counts['sleep']} sleep, "
                    f"{counts['workout']} workout record(s) from the last {args.days} days."
                )
            if args.quiet:
                # A serious deviation (|z| >= SERIOUS_Z) is the one thing
                # worth interrupting an otherwise-silent unattended sync
                # for -- everything else waits for the next session brief.
                serious = [a for a in baselines.detect_anomalies(conn) if a["serious"]]
                for a in serious:
                    _notify("cadence", baselines.format_anomaly(a))
        except auth.AuthError as e:
            if args.quiet:
                # Unattended failure must surface somewhere a human will
                # see it -- never die silently in a log nobody reads.
                print(f"cadence sync failed: {e}", file=sys.stderr)
                _notify("cadence", "WHOOP re-auth needed -- run `cadence auth` in a terminal.")
                sys.exit(1)
            raise SystemExit(f"cadence sync failed: {e}")
        except httpx.ConnectError as e:
            # All retries exhausted -- still a transient network issue, not
            # an auth problem, so the message should say so rather than
            # sending Rajan to re-authorize for no reason.
            if args.quiet:
                _notify("cadence", "sync failed -- network unreachable after retries, will catch up next run.")
                sys.exit(1)
            raise SystemExit(f"cadence sync failed after {_SYNC_RETRY_ATTEMPTS} attempts (network unreachable): {e}")
        finally:
            conn.close()

    elif args.command == "import-apple-health":
        conn = store.connect()
        try:
            result = apple_health_module.import_export(args.path, conn)
            print(
                f"Imported {result['sleep_sessions']} sleep session(s), {result['workouts']} workout(s), "
                f"{result['daily_metric_points']} daily metric point(s) from {args.path}."
            )
        finally:
            conn.close()

    elif args.command == "brief":
        conn = store.connect()
        try:
            print(brief.health_context(conn))
        finally:
            conn.close()

    elif args.command == "baseline":
        conn = store.connect()
        try:
            current = baselines.get_baselines(conn)
            if not current:
                print(f"Not enough history yet -- need {baselines.MIN_BASELINE_DAYS}+ days per metric.")
            else:
                for spec_name, b in current.items():
                    print(f"{b['display_name']}: {b['mean']:.1f} ± {b['std']:.1f}{b['unit']} (n={b['n']})")
            anomalies = baselines.detect_anomalies(conn)
            if anomalies:
                print("\nToday's deviations:")
                for a in anomalies:
                    tag = " [SERIOUS]" if a["serious"] else ""
                    print(f"  {baselines.format_anomaly(a)}{tag}")
        finally:
            conn.close()

    elif args.command == "hook":
        from cadence import hook as hook_module

        hook_module.print_hook_json(hook_module.hook_payload())

    elif args.command == "digest":
        conn = store.connect()
        try:
            path = digest.write_digest(conn, narrate=args.narrate)
            print(f"Wrote {path}")
            if not args.no_commit:
                digest.commit_and_push_digest(path)
                print("Committed and pushed to ai-brain.")
        finally:
            conn.close()

    elif args.command == "mirror":
        cfg = config_module.load_config()
        repo_paths = cfg.get("repo_paths", [])
        usage_path = cfg.get("usage_history_path", str(config_module.DEFAULT_USAGE_HISTORY_PATH))
        if not repo_paths:
            print("No repos configured -- run `cadence config add-repo <path>` first.")
        else:
            print(f"Analyzing {len(repo_paths)} repo(s) over the last {args.window_days} days...\n")
            histogram = correlate.commit_hour_histogram(repo_paths, args.window_days)
            if histogram:
                total = sum(histogram.values())
                late_night = sum(c for h, c in histogram.items() if h < 6)
                print(f"Commit rhythm: {total} commits, {late_night} ({late_night / total * 100:.0f}%) between 00:00-05:59.")
            else:
                print("No commits found in the configured repos within this window.")

            conn = store.connect()
            try:
                for result in (
                    correlate.late_night_cost(conn, repo_paths, args.window_days),
                    correlate.sleep_to_output(conn, repo_paths, args.window_days),
                    correlate.usage_strain_coupling(conn, usage_path, args.window_days),
                ):
                    if result is not None:
                        print("\n" + correlate.format_correlation(result))
            finally:
                conn.close()

    elif args.command == "config":
        if args.config_command == "list":
            cfg = config_module.load_config()
            print(json.dumps(cfg, indent=2))
        elif args.config_command == "add-repo":
            cfg = config_module.add_repo(args.path)
            print(f"Repos configured: {cfg['repo_paths']}")
        elif args.config_command == "remove-repo":
            cfg = config_module.remove_repo(args.path)
            print(f"Repos configured: {cfg['repo_paths']}")

    elif args.command == "mcp":
        from cadence.server import main as run_server

        run_server()


if __name__ == "__main__":
    main()
