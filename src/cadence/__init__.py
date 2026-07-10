"""cadence -- a local-first health-context engine.

Pulls WHOOP (cloud, OAuth) and Apple Health (local export) into one unified
local store, and exposes it to Claude via an MCP server and a `brief`
command. See README.md for the honest privacy story: WHOOP data necessarily
travels over its own API, but once pulled, everything lives only on this
machine -- cadence never re-uploads or re-shares it."""

__version__ = "0.4.0"
