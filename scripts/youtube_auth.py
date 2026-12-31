#!/usr/bin/env python3
"""One-time helper: get a YouTube refresh token. Run it on YOUR OWN computer, not in GitHub.

    python scripts/youtube_auth.py

It opens Google's sign-in page in your browser, waits for you to approve on a local
address (http://127.0.0.1), then PRINTS the refresh token. Copy it into the GitHub
Secret YOUTUBE_REFRESH_TOKEN. The token is never written to any file.
Needs only Python 3 and the 'requests' package (pip install requests).
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import os
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
# upload: videos.insert. force-ssl: captions.insert, thumbnails.set and reading recent uploads
# (the duplicate-day guard).
SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.force-ssl"]


class _Handler(BaseHTTPRequestHandler):
    result: dict = {}

    def do_GET(self):  # noqa: N802
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if "code" in query or "error" in query:
            type(self).result = {k: v[0] for k, v in query.items()}
            body = "Done. You can close this tab and go back to the terminal."
        else:
            body = "Waiting for Google..."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())
        if type(self).result:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def log_message(self, *args):  # keep the code out of the terminal log
        pass


def main() -> int:
    client_id = os.environ.get("YOUTUBE_CLIENT_ID") or input("OAuth Client ID: ").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET") or getpass.getpass("OAuth Client secret (hidden): ").strip()
    if not client_id or not client_secret:
        print("Client ID and secret are required.")
        return 1

    # Desktop-app clients accept any port. For a "Web application" client run with: --port 8080
    # and register http://127.0.0.1:8080 as its Authorised redirect URI.
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 0
    server = HTTPServer(("127.0.0.1", port), _Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
    if "--account" in sys.argv:  # preselect the Google account that owns the channel
        url += "&" + urllib.parse.urlencode({"login_hint": sys.argv[sys.argv.index("--account") + 1]})
    print("Opening your browser. If nothing opens, copy this address into it:\n")
    print(url + "\n")
    webbrowser.open(url)
    server.serve_forever()
    server.server_close()

    res = _Handler.result
    if res.get("error") or res.get("state") != state or "code" not in res:
        print("Sign-in was not completed:", res.get("error", "unexpected reply"))
        return 1
    resp = requests.post(TOKEN_URL, timeout=30, data={
        "client_id": client_id, "client_secret": client_secret, "code": res["code"],
        "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect})
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    token = data.get("refresh_token")
    if resp.status_code != 200 or not token:
        print("Google did not return a refresh token:", data.get("error", resp.status_code),
              data.get("error_description", ""))
        print("Tip: remove this app at https://myaccount.google.com/permissions and run again.")
        return 1
    if "--save-env" in sys.argv:  # write to the git-ignored .env, never show the token
        env = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
        fd = os.open(env, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write("YOUTUBE_REFRESH_TOKEN=%s\n" % token)
        print("SUCCESS. Refresh token saved to .env (scopes: %s)" % data.get("scope", ""))
        return 0
    print("\nSUCCESS. Copy the line below into the GitHub Secret YOUTUBE_REFRESH_TOKEN")
    print("(Settings > Secrets and variables > Actions). Do not share it or save it in the repo.\n")
    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
