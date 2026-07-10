"""CLI entrypoint: `cadence auth`, `cadence sync`, `cadence import-apple-health <path>`,
`cadence brief`, `cadence hook`, `cadence mcp`."""

import argparse
import subprocess
import sys

from cadence import auth, brief, store, whoop
from cadence import apple_health as apple_health_module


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
        "hook", help="Print the SessionStart hook JSON (first session of the day; silent otherwise)"
    )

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
            counts = whoop.sync(conn, days=args.days)
            if not args.quiet:
                print(
                    f"Synced {counts['recovery']} recovery, {counts['sleep']} sleep, "
                    f"{counts['workout']} workout record(s) from the last {args.days} days."
                )
        except auth.AuthError as e:
            if args.quiet:
                # Unattended failure must surface somewhere a human will
                # see it -- never die silently in a log nobody reads.
                _notify("cadence", "WHOOP re-auth needed -- run `cadence auth` in a terminal.")
                sys.exit(1)
            raise SystemExit(f"cadence sync failed: {e}")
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

    elif args.command == "hook":
        from cadence import hook as hook_module

        hook_module.print_hook_json(hook_module.hook_payload())

    elif args.command == "mcp":
        from cadence.server import main as run_server

        run_server()


if __name__ == "__main__":
    main()
