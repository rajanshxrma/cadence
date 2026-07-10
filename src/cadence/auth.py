"""WHOOP OAuth 2.0 authorization-code flow with a local callback server.

cadence's first-ever OAuth/credential code (no other repo in this
portfolio talks to a networked, authenticated API) -- so this module also
establishes the convention: real secrets (client id/secret, access token,
refresh token) live ONLY in macOS Keychain via `keyring`, never on disk in
plaintext, never in the repo, never logged.

Client id/secret come from the `CADENCE_WHOOP_CLIENT_ID` /
`CADENCE_WHOOP_CLIENT_SECRET` environment variables -- set these after
registering a personal app at https://developer.whoop.com (one-time setup,
see README). The registered redirect URI must exactly match
`http://localhost:{_CALLBACK_PORT}/callback`.

WHOOP rotates refresh tokens: every refresh-token exchange returns a NEW
refresh token that immediately invalidates the old one (WHOOP's own docs
are explicit about this). `refresh_access_token()` persists the new
refresh token before returning -- if a future edit removes that persist
step, the very next refresh after the edit will fail with an invalidated
refresh token, so don't drop it "to simplify" the flow.
"""

from __future__ import annotations

import http.server
import json
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser

import httpx
import keyring

AUTH_URL = "https://api.prod.whoop.com/oauth/oauth2/auth"
TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
SCOPES = "offline read:recovery read:sleep read:workout read:cycles read:profile read:body_measurement"

_CALLBACK_PORT = 8721
_REDIRECT_URI = f"http://localhost:{_CALLBACK_PORT}/callback"
_KEYRING_SERVICE = "cadence-whoop"
_KEYRING_USER = "tokens"


class AuthError(RuntimeError):
    """Raised on any OAuth failure -- missing client credentials, a state
    mismatch (possible CSRF), a token exchange/refresh failure, or no
    stored tokens when one is required."""


def _client_credentials() -> tuple[str, str]:
    client_id = os.environ.get("CADENCE_WHOOP_CLIENT_ID")
    client_secret = os.environ.get("CADENCE_WHOOP_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise AuthError(
            "CADENCE_WHOOP_CLIENT_ID / CADENCE_WHOOP_CLIENT_SECRET are not set. "
            "Register a personal app at https://developer.whoop.com/ (redirect URI "
            f"must be exactly {_REDIRECT_URI}), then export both env vars before "
            "running `cadence auth`. See README's Setup section."
        )
    return client_id, client_secret


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    """Handles exactly one GET to /callback, captures the auth code (or
    error), then lets the server shut down. Not a general-purpose server --
    it exists for the ~1 request this flow ever receives."""

    result: dict = {}
    expected_state: str = ""

    def do_GET(self) -> None:  # noqa: N802 (stdlib method name)
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        params = urllib.parse.parse_qs(parsed.query)
        code = params.get("code", [None])[0]
        state = params.get("state", [None])[0]
        error = params.get("error", [None])[0]

        if error:
            _CallbackHandler.result = {"error": error}
        elif state != _CallbackHandler.expected_state:
            _CallbackHandler.result = {"error": "state_mismatch"}
        elif code:
            _CallbackHandler.result = {"code": code}
        else:
            _CallbackHandler.result = {"error": "no_code"}

        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        ok = "error" not in _CallbackHandler.result
        message = "Connected to cadence -- you can close this tab." if ok else "Authorization failed -- you can close this tab and check the terminal."
        self.wfile.write(f"<html><body><p>{message}</p></body></html>".encode())

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass  # silence the default stderr request logging


def _run_callback_server(expected_state: str, timeout: float = 180.0) -> dict:
    _CallbackHandler.result = {}
    _CallbackHandler.expected_state = expected_state
    server = http.server.HTTPServer(("localhost", _CALLBACK_PORT), _CallbackHandler)
    server.timeout = timeout

    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.1)
    server.server_close()

    if not _CallbackHandler.result:
        raise AuthError("Timed out waiting for the WHOOP authorization callback.")
    return _CallbackHandler.result


def _save_tokens(access_token: str, refresh_token: str, expires_in: int) -> None:
    payload = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": time.time() + expires_in,
    }
    keyring.set_password(_KEYRING_SERVICE, _KEYRING_USER, json.dumps(payload))


def _load_tokens() -> dict | None:
    raw = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USER)
    return json.loads(raw) if raw else None


def authorize() -> None:
    """Runs the full one-time OAuth flow: opens the browser, waits for the
    localhost callback, exchanges the code for tokens, stores them in
    Keychain. Call once (`cadence auth`); after that, `get_access_token()`
    handles refresh automatically."""
    client_id, client_secret = _client_credentials()
    state = secrets.token_urlsafe(24)

    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": _REDIRECT_URI,
            "scope": SCOPES,
            "state": state,
        }
    )
    auth_url = f"{AUTH_URL}?{query}"
    print(f"Opening browser to authorize cadence with WHOOP:\n  {auth_url}\n")
    webbrowser.open(auth_url)

    result = _run_callback_server(expected_state=state)
    if "error" in result:
        raise AuthError(f"WHOOP authorization failed: {result['error']}")

    response = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": result["code"],
            "redirect_uri": _REDIRECT_URI,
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
