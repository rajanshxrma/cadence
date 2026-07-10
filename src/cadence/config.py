"""Local, personal configuration for `cadence mirror` -- lives at
~/.cadence/config.json, gitignored, never committed.

The correlation engine (correlate.py) needs to know WHICH git repos to
mine and WHERE the Claude usage-history log lives -- both are inherently
personal paths. Keeping them in a local config file (rather than
hardcoded, or as required CLI flags every time) is what makes
correlate.py a real, generic, reusable feature for anyone pointing
cadence at their own repos and their own Claude usage history, not
rajan-specific code with his paths baked in.
"""

from __future__ import annotations

import json
from pathlib import Path

DEFAULT_CONFIG_PATH = Path.home() / ".cadence" / "config.json"
DEFAULT_USAGE_HISTORY_PATH = Path.home() / ".claude" / "usage-history.jsonl"


def load_config(path: Path | None = None) -> dict:
    """Returns the config dict, or sensible defaults (empty repo list,
    the standard Claude Code usage-history location) if no config file
    exists yet -- `cadence mirror` with an empty repo list just reports
    "no repos configured" rather than crashing."""
    path = path or DEFAULT_CONFIG_PATH
    if not path.exists():
        return {"repo_paths": [], "usage_history_path": str(DEFAULT_USAGE_HISTORY_PATH)}
    return json.loads(path.read_text())


def save_config(config: dict, path: Path | None = None) -> None:
    path = path or DEFAULT_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2))


def add_repo(repo_path: str, path: Path | None = None) -> dict:
    """Adds a repo path to the config (no-ops if already present) and
    persists it. Returns the updated config."""
    config = load_config(path)
    resolved = str(Path(repo_path).expanduser().resolve())
    if resolved not in config["repo_paths"]:
        config["repo_paths"].append(resolved)
        save_config(config, path)
    return config


def remove_repo(repo_path: str, path: Path | None = None) -> dict:
    config = load_config(path)
    resolved = str(Path(repo_path).expanduser().resolve())
    config["repo_paths"] = [p for p in config["repo_paths"] if p != resolved]
    save_config(config, path)
    return config
