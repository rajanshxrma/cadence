"""Real tests for auth.py's Keychain calls -- a stand-in `security`
executable on PATH (a real subprocess, no mocks), so the suite never reads
or writes the user's actual login keychain or raises a Keychain dialog."""

import stat
import time

import pytest

from cadence import auth


def _fake_security(tmp_path, monkeypatch, body):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "security"
    script.write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path}/argv.log"\n{body}\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    return tmp_path / "argv.log"


def test_sec_set_never_changes_the_access_list(tmp_path, monkeypatch):
    # `-A` / `-T` with `-U` make `security` rewrite an existing item's
    # access list, which is what raised the login-keychain password dialog.
    argv_log = _fake_security(tmp_path, monkeypatch, "exit 0")
    auth._sec_set("tokens", "secret-value")
    args = argv_log.read_text().split()
    assert args[0] == "add-generic-password"
    assert "-U" in args
    assert "-A" not in args and "-T" not in args


def test_sec_call_that_hangs_fails_fast(tmp_path, monkeypatch):
    # A hang is macOS waiting on a Keychain dialog; the call must give up
    # with a clear error instead of blocking an unattended sync.
    _fake_security(tmp_path, monkeypatch, "sleep 30")
    monkeypatch.setattr(auth, "_SEC_TIMEOUT_SECONDS", 1)
    started = time.monotonic()
    with pytest.raises(auth.AuthError, match="gave no answer"):
        auth._sec_get("tokens")
    assert time.monotonic() - started < 5
