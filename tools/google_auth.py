#!/usr/bin/env python3
"""Obtain a refresh token for one Google account. Run on your own computer, not in Docker.

Usage: python3 tools/google_auth.py client_secret.json

client_secret.json is the download of an OAuth client of type "Desktop app".
Only the standard library is needed.
"""

import base64
import hashlib
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/contacts.readonly"


class CallbackHandler(BaseHTTPRequestHandler):
    """Receives the redirect of the browser after the consent screen."""

    result = None

    def do_GET(self):  # noqa: N802 (name given by http.server)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        if "code" in query or "error" in query:
            CallbackHandler.result = query
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Done. You can close this window.\n")

    def log_message(self, *args):  # the URL contains the code, do not print it
        pass


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with open(sys.argv[1], encoding="utf-8") as stream:
        client = json.load(stream)["installed"]

    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    server = HTTPServer(("127.0.0.1", 0), CallbackHandler)
    redirect_uri = f"http://127.0.0.1:{server.server_port}"
    url = f"{AUTH_URL}?" + urllib.parse.urlencode(
        {
            "client_id": client["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
    )
    print(f"Open this URL if the browser does not start:\n\n{url}\n")
    webbrowser.open(url)
    while CallbackHandler.result is None:
        server.handle_request()
    server.server_close()

    result = CallbackHandler.result
    if result.get("state") != state or "code" not in result:
        sys.exit(f"Login failed: {result.get('error', 'unexpected answer')}")
    body = urllib.parse.urlencode(
        {
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "code": result["code"],
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode()
    try:
        with urllib.request.urlopen(TOKEN_URL, data=body, timeout=30) as response:
            token = json.load(response)
    except urllib.error.HTTPError as error:
        sys.exit(f"Token request failed with HTTP {error.code}")
    if "refresh_token" not in token:
        sys.exit("Google did not return a refresh token.")
    print(f"Refresh token (store it in your vault):\n\n{token['refresh_token']}")


if __name__ == "__main__":
    main()
