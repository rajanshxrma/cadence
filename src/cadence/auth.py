"""WHOOP OAuth 2.0 authorization-code flow -- manual-paste variant.

cadence's first-ever OAuth/credential code (no other repo in this
portfolio talks to a networked, authenticated API) -- so this module also
establishes the convention: real secrets (client id/secret, access token,
refresh token) live ONLY in macOS Keychain, never on disk in plaintext,
never in the repo, never logged.

Keychain access goes through the `security` CLI (see `_sec_get`/`_sec_set`
below) rather than the `keyring` PyPI package. `keyring`'s macOS backend
calls `SecItemCopyMatching` directly via ctypes from this process -- and an
ad-hoc-signed Homebrew Python binary gets a hard authorization denial on
that path (`-128 errSecAuthFailed`) with NO way to grant standing trust:
`security set-generic-password-partition-list` and even
`add-generic-password -A` (wildcard, no code-signature check) were both
verified to leave it denied. `/usr/bin/security` itself, being an
Apple-signed system tool, does not hit this wall and reads/writes the exact
same items instantly -- confirmed directly (0.02s, clean success) against
the real `cadence-whoop` items on 2026-08-01. Don't "simplify" this back to
`keyring` -- that's reintroducing the exact bug this fixed.

WHOOP's own app-registration form only accepts a redirect URL of the form
`https://...` or a custom URL scheme (`whoop://...`) -- confirmed directly
against the real registration dashboard, not assumed. A plain
`http://localhost:PORT/...` (what an earlier version of this module used,
via a local callback server) is rejected there. So this flow uses the
standard fallback CLI tools use in that situation (the same pattern `gh
auth login` uses when a provider won't accept a loopback redirect): the
registered redirect URI is REDIRECT_URI below, a real page the author
actually owns and that's always live. WHOOP redirects the browser there
after authorization with `?code=...&state=...` appended; the target page
ignores the unknown query params and renders normally either way, and the
user copies the resulting URL from their address bar and pastes it back
into the terminal. `authorize()` extracts the code from the pasted URL.

Client id/secret come from the `CADENCE_WHOOP_CLIENT_ID` /
`CADENCE_WHOOP_CLIENT_SECRET` environment variables -- set these after
registering a personal app at https://developer.whoop.com (one-time setup,
see README's Setup section). The registered redirect URL must exactly
match REDIRECT_URI below.

WHOOP rotates refresh tokens: every refresh-token exchange returns a NEW
refresh token that immediately invalidates the old one (WHOOP's own docs
are explicit about this). `refresh_access_token()` persists the new
refresh token before returning -- if a future edit removes that persist
step, the very next refresh after the edit will fail with an invalidated
refresh token, so don't drop it "to simplify" the flow.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import time
import urllib.parse
import webbrowser

import httpx

AUTH_URL = "https://api.prod.whoop.com/oauth/oauth2/auth"
TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
SCOPES = "offline read:recovery read:sleep read:workout read:cycles read:profile read:body_measurement"

# Must exactly match the redirect URL registered in the WHOOP developer
# dashboard for this app.
REDIRECT_URI = "https://github.com/rajanshxrma/cadence"

_KEYRING_SERVICE = "cadence-whoop"
_KEYRING_USER = "tokens"
_KEYRING_CLIENT_USER = "client"

# A `security` call that needs a Keychain dialog would block until a human
# answers it (the 8am launchd sync once sat 25 minutes on one). Every call
# is capped so an unattended run fails fast with a log line instead.
_SEC_TIMEOUT_SECONDS = 10


class AuthError(RuntimeError):
    """Raised on any OAuth failure -- missing client credentials, a state
    mismatch (possible CSRF or a stale/reused pasted URL), a token
    exchange/refresh failure, or no stored tokens when one is required."""


def _sec_run(args: list[str], account: str) -> subprocess.CompletedProcess:
    """Runs one `security` command, failing fast if it hangs (a hang means
    macOS is waiting on a Keychain dialog nobody may be there to answer)."""
    try:
        return subprocess.run(["security", *args], capture_output=True, text=True, timeout=_SEC_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise AuthError(
            f"Keychain call for {_KEYRING_SERVICE}/{account} gave no answer in "
            f"{_SEC_TIMEOUT_SECONDS}s (macOS was likely waiting on a Keychain dialog) -- gave up."
        ) from None


def _sec_get(account: str) -> str | None:
    """Reads a Keychain item via the `security` CLI. Returns None if the
    item doesn't exist; raises AuthError on any other failure (e.g. the
    keychain itself is locked)."""
    result = _sec_run(["find-generic-password", "-s", _KEYRING_SERVICE, "-a", account, "-w"], account)
    if result.returncode == 44:  # errSecItemNotFound
        return None
    if result.returncode != 0:
        raise AuthError(f"Keychain denied access to cadence-whoop/{account}: {result.stderr.strip()}.")
    return result.stdout.rstrip("\n")


def _sec_set(account: str, value: str) -> None:
    """Writes a Keychain item via the `security` CLI, creating or
    replacing it. A new item trusts only /usr/bin/security, which is the
    only reader (`_sec_get`). Never add `-A` or `-T` here: with `-U` on an
    existing item they make `security` rewrite the item's access list
    (SecKeychainItemSetAccess), and macOS asks for the login keychain
    password every time -- that dialog blocked the unattended sync. `-U`
    alone only replaces the secret and leaves the access list as it is."""
    result = _sec_run(["add-generic-password", "-s", _KEYRING_SERVICE, "-a", account, "-w", value, "-U"], account)
    if result.returncode != 0:
        raise AuthError(f"Failed to store credential in Keychain (cadence-whoop/{account}): {result.stderr.strip()}")


def _client_credentials() -> tuple[str, str]:
    """Keychain first, environment variables second. The Keychain copy
    exists so unattended contexts (the launchd auto-sync job) can refresh
    tokens without secrets ever sitting in a plaintext plist or shell
    profile -- run `cadence auth --store-client` once (with the env vars
    set) to persist them; see store_client_credentials()."""
    raw = _sec_get(_KEYRING_CLIENT_USER)
    if raw:
        stored = json.loads(raw)
        return stored["client_id"], stored["client_secret"]

    client_id = os.environ.get("CADENCE_WHOOP_CLIENT_ID")
    client_secret = os.environ.get("CADENCE_WHOOP_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise AuthError(
            "No WHOOP client credentials found in Keychain or environment. "
            "Register a personal app at https://developer.whoop.com/ (redirect URL "
            f"must be exactly {REDIRECT_URI}), export CADENCE_WHOOP_CLIENT_ID and "
            "CADENCE_WHOOP_CLIENT_SECRET, then run `cadence auth --store-client` "
            "once to persist them to Keychain. See README's Setup section."
        )
    return client_id, client_secret


def store_client_credentials() -> None:
    """Reads the client id/secret from the environment and persists them to
    Keychain so future runs (including unattended launchd syncs) never need
    the env vars again. Raises AuthError if the env vars aren't set."""
    client_id = os.environ.get("CADENCE_WHOOP_CLIENT_ID")
    client_secret = os.environ.get("CADENCE_WHOOP_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise AuthError(
            "CADENCE_WHOOP_CLIENT_ID / CADENCE_WHOOP_CLIENT_SECRET must be set in "
            "the environment to store them -- export both, then rerun "
            "`cadence auth --store-client`."
        )
    _sec_set(_KEYRING_CLIENT_USER, json.dumps({"client_id": client_id, "client_secret": client_secret}))
    print("Client credentials stored in macOS Keychain -- the env vars are no longer needed.")


def _save_tokens(access_token: str, refresh_token: str, expires_in: int) -> None:
    payload = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": time.time() + expires_in,
    }
    _sec_set(_KEYRING_USER, json.dumps(payload))


def _load_tokens() -> dict | None:
    raw = _sec_get(_KEYRING_USER)
    return json.loads(raw) if raw else None


def authorize() -> None:
    """Runs the full one-time OAuth flow: opens the browser, prompts you to
    paste back the resulting URL, exchanges the code for tokens, stores
    them in Keychain. Call once (`cadence auth`); after that,
    `get_access_token()` handles refresh automatically."""
    client_id, client_secret = _client_credentials()
    state = secrets.token_urlsafe(24)

    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "scope": SCOPES,
            "state": state,
        }
    )
    auth_url = f"{AUTH_URL}?{query}"
    print(f"Opening browser to authorize cadence with WHOOP:\n  {auth_url}\n")
    webbrowser.open(auth_url)

    print(f"After you approve, your browser will land on {REDIRECT_URI}")
    print("with a code in the URL -- copy the FULL URL from your address bar")
    print("and paste it below.\n")
    pasted = input("Paste the redirected URL here: ").strip()

    parsed = urllib.parse.urlparse(pasted)
    params = urllib.parse.parse_qs(parsed.query)
    code = params.get("code", [None])[0]
    returned_state = params.get("state", [None])[0]
    error = params.get("error", [None])[0]

    if error:
        raise AuthError(f"WHOOP authorization failed: {error}")
    if not code:
        raise AuthError("No `code` parameter found in the pasted URL -- make sure you copied the full address bar contents.")
    if returned_state != state:
        raise AuthError(
            "State mismatch -- the pasted URL doesn't match this authorization "
            "attempt (possible CSRF, or a stale URL from an earlier run). Run `cadence auth` again."
        )

    response = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": client_id,
            "client_secret": client_secret,
        },
        timeout=30.0,
    )
    if response.status_code != 200:
        raise AuthError(f"Token exchange failed ({response.status_code}): {response.text}")
    body = response.json()
    _save_tokens(body["access_token"], body["refresh_token"], body.get("expires_in", 3600))
    print("Authorized. Tokens stored in macOS Keychain.")


def refresh_access_token(refresh_token: str) -> dict:
    client_id, client_secret = _client_credentials()
    response = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": SCOPES,
        },
        timeout=30.0,
    )
    if response.status_code != 200:
        raise AuthError(f"Token refresh failed ({response.status_code}): {response.text}")
    return response.json()


def get_access_token() -> str:
    """Returns a valid access token, transparently refreshing if the
    stored one is expired (or close to it). This is what whoop.py calls
    before every API request -- callers never touch tokens directly."""
    tokens = _load_tokens()
    if tokens is None:
        raise AuthError("Not authorized yet. Run `cadence auth` first.")

    if time.time() < tokens["expires_at"] - 60:
        return tokens["access_token"]

    # WHOOP rotates refresh tokens -- the response's refresh_token is a
    # NEW one that must be persisted immediately; the old one is already
    # invalidated by this call and cannot be reused.
    refreshed = refresh_access_token(tokens["refresh_token"])
    _save_tokens(refreshed["access_token"], refreshed["refresh_token"], refreshed.get("expires_in", 3600))
    return refreshed["access_token"]


def is_authorized() -> bool:
    return _load_tokens() is not None
