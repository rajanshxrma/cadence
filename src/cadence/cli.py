"""CLI entrypoint: `cadence auth`, `cadence sync`, `cadence import-apple-health <path>`,
`cadence brief`, `cadence mcp`."""

import argparse

from cadence import auth, brief, store, whoop
from cadence import apple_health as apple_health_module


def main() -> None:
    parser = argparse.ArgumentParser(prog="cadence")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("auth", help="One-time WHOOP OAuth authorization")

    sync_parser = subparsers.add_parser("sync", help="Pull recent WHOOP data into the local store")
    sync_parser.add_argument("--days", type=int, default=30, help="How many days back to sync (default 30)")

    import_parser = subparsers.add_parser(
        "import-apple-health", help="Import an Apple Health export.zip (or export.xml) into the local store"
    )
    import_parser.add_argument("path", help="Path to export.zip or export.xml")

    subparsers.add_parser("brief", help="Print a natural-language health summary")

    subparsers.add_parser("mcp", help="Run the MCP server (stdio)")

    args = parser.parse_args()

    if args.command == "auth":
        auth.authorize()

    elif args.command == "sync":
        conn = store.connect()
        try:
            counts = whoop.sync(conn, days=args.days)
            print(
                f"Synced {counts['recovery']} recovery, {counts['sleep']} sleep, "
                f"{counts['workout']} workout record(s) from the last {args.days} days."
            )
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

    elif args.command == "mcp":
        from cadence.server import main as run_server

        run_server()


if __name__ == "__main__":
    main()
