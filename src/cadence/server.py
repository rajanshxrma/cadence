"""cadence's MCP server -- exposes tools/REGISTRY over stdio via FastMCP.

Run with `cadence mcp` (or the `cadence-mcp` console script) and point a
Claude client at it. This is the first MCP server in this portfolio; see
tools/__init__.py's module docstring for why the tools themselves live
there rather than here -- this file is only the thin FastMCP wiring.

Tools are registered generically from REGISTRY rather than one `@mcp.tool`
decorator per function, so adding a new tool only requires adding it to
REGISTRY, not touching this file."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from cadence.tools import REGISTRY

mcp = FastMCP(
    name="cadence",
    instructions=(
        "cadence gives you real, current knowledge of Rajan's physiological state -- "
        "sleep, recovery, workouts, and activity trends -- pulled from WHOOP and Apple "
        "Health into a local store. Call health_context() first for a quick natural- "
        "language summary; use the other tools (get_sleep, get_recovery, get_workouts, "
        "get_daily_metric, get_trends) for more specific detail. All data returned is "
        "already local to this machine -- nothing here triggers a new network call."
    ),
)

for _name, _fn in REGISTRY.items():
    mcp.add_tool(_fn, name=_name, description=(_fn.__doc__ or "").strip())


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
