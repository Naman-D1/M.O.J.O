"""
Spotify for Mojo: finds a track and really starts it playing (Spotify Web API, sign-in with PKCE, no client secret).

One-time setup (needs Spotify Premium: Spotify only allows playback control for Premium accounts):
  1. Go to https://developer.spotify.com/dashboard  ->  Create app.
       Redirect URI:  http://127.0.0.1:8888/callback      (must be exactly this; "localhost" is rejected)
       APIs used:     Web API
  2. Copy the app's Client ID, then in PowerShell (use the same venv as Mojo):
       setx JARVIS_SPOTIFY_CLIENT_ID "your-client-id"      (then open a NEW PowerShell window)
       python spotify.py login                             (a browser opens; click Agree)
  3. Check it:  python spotify.py play "blinding lights"

Spotify has to be open on some device (this PC, your phone...). If it isn't, Mojo starts the desktop app first.
The sign-in is stored in .spotify_token.json next to this file (it is git-ignored; never share it).

Optional: JARVIS_SPOTIFY_PORT (default 8888; the redirect URI in the dashboard must use the same port).
"""

import base64
import hashlib
import http.server
import json
import os
import platform
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(HERE, ".spotify_token.json")
CLIENT_ID = os.environ.get("JARVIS_SPOTIFY_CLIENT_ID", "").strip()
PORT = int(os.environ.get("JARVIS_SPOTIFY_PORT", "8888"))
REDIRECT = f"http://127.0.0.1:{PORT}/callback"
SCOPES = "user-modify-playback-state user-read-playback-state"
AUTH_URL, TOKEN_URL, API = "https://accounts.spotify.com/authorize", "https://accounts.spotify.com/api/token", "https://api.spotify.com/v1"


class SpotifyError(Exception):
    pass


def configured() -> bool:
    return bool(CLIENT_ID)


def linked() -> bool:
    return configured() and os.path.exists(TOKEN_FILE)


# ---------------------------------------------------------------- sign-in
def _save(tok: dict, old_refresh: str = ""):
    data = {"access_token": tok["access_token"], "refresh_token": tok.get("refresh_token") or old_refresh,
            "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60}
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data


def login(timeout: int = 180) -> str:
    """Open the browser once, catch the redirect on 127.0.0.1, and store the tokens."""
    if not configured():
        raise SpotifyError("JARVIS_SPOTIFY_CLIENT_ID isn't set. See the instructions at the top of spotify.py.")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(12)
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if urllib.parse.urlparse(self.path).path != "/callback":
                self.send_response(404); self.end_headers(); return
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
            self.wfile.write(b"<html><body style='font-family:sans-serif;background:#0b0d12;color:#eee;text-align:center;padding-top:20vh'>"
                             b"<h2>Mojo is linked to Spotify.</h2><p>You can close this tab.</p></body></html>")

        def log_message(self, *a):
            pass

    try:
        server = http.server.HTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        raise SpotifyError(f"Port {PORT} is busy ({e}). Set JARVIS_SPOTIFY_PORT and use the same port in the redirect URI.")
    server.timeout = 1
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": CLIENT_ID, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES,
        "state": state, "code_challenge_method": "S256", "code_challenge": challenge})
    webbrowser.open(url)
    end = time.time() + timeout
    while not result and time.time() < end:
        server.handle_request()
    server.server_close()
    if result.get("state") != state or "code" not in result:
        raise SpotifyError("Sign-in didn't finish: " + result.get("error", "no response from Spotify"))
    r = requests.post(TOKEN_URL, data={"grant_type": "authorization_code", "code": result["code"], "redirect_uri": REDIRECT,
                                       "client_id": CLIENT_ID, "code_verifier": verifier}, timeout=15)
    if r.status_code != 200:
        raise SpotifyError(f"Spotify refused the sign-in ({r.status_code}): {r.text[:200]}")
    _save(r.json())
    return "Linked."


def _token() -> str:
    if not linked():
        raise SpotifyError("Spotify isn't linked yet. Run:  python spotify.py login")
    with open(TOKEN_FILE, encoding="utf-8") as f:
        d = json.load(f)
    if time.time() >= d.get("expires_at", 0):
        r = requests.post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": d["refresh_token"], "client_id": CLIENT_ID}, timeout=15)
        if r.status_code != 200:
            raise SpotifyError("The Spotify sign-in expired. Run:  python spotify.py login")
        d = _save(r.json(), d["refresh_token"])
    return d["access_token"]


def _call(method, path, **kw):
    return requests.request(method, API + path, headers={"Authorization": "Bearer " + _token()}, timeout=15, **kw)


# ---------------------------------------------------------------- playback
def _devices():
    r = _call("GET", "/me/player/devices")
    return r.json().get("devices", []) if r.status_code == 200 else []


def _pick_device(wait_for_app: bool):
    devs = _devices()
    if not devs and wait_for_app:  # nothing running: open the desktop app and wait for it to appear
        try:
            if platform.system() == "Windows":
                os.startfile("spotify:")
        except Exception:
            pass
        for _ in range(12):
            time.sleep(1.0)
            devs = _devices()
            if devs:
                break
    if not devs:
        return None
    return next((d for d in devs if d.get("is_active")), devs[0])["id"]


def _error_text(r):
    try:
        msg = r.json().get("error", {}).get("message", "")
    except Exception:
        msg = r.text[:120]
    if r.status_code == 403 and "premium" in msg.lower():
        return "Spotify says playback control needs a Premium account."
    return f"Spotify error {r.status_code}: {msg}"


def search_track(query: str):
    r = _call("GET", "/search", params={"q": query, "type": "track", "limit": 5})
    if r.status_code != 200:
        raise SpotifyError(_error_text(r))
    items = r.json().get("tracks", {}).get("items", [])
    if not items:
        raise SpotifyError(f"I couldn't find '{query}' on Spotify.")
    t = items[0]
    return t["uri"], t["name"], ", ".join(a["name"] for a in t.get("artists", [])[:2])


def play(query: str) -> str:
    """Search for the best matching track and play it. Returns a sentence to say; raises SpotifyError if it can't."""
    uri, name, artist = search_track(query)
    for attempt in range(2):
        r = _call("PUT", "/me/player/play", json={"uris": [uri]})
        if r.status_code in (200, 202, 204):
            return f"Playing {name} by {artist} on Spotify."
        if r.status_code == 404 and attempt == 0:  # no active device: wake one up and aim at it
            dev = _pick_device(wait_for_app=True)
            if not dev:
                raise SpotifyError("Spotify isn't open on any device. Open it once and try again.")
            r = _call("PUT", "/me/player/play", params={"device_id": dev}, json={"uris": [uri]})
            if r.status_code in (200, 202, 204):
                return f"Playing {name} by {artist} on Spotify."
        raise SpotifyError(_error_text(r))
    raise SpotifyError("I couldn't start Spotify playback.")


def control(action: str) -> str:
    action = action.lower()
    routes = {"pause": ("PUT", "/me/player/pause", "Paused."), "resume": ("PUT", "/me/player/play", "Resuming."),
              "next": ("POST", "/me/player/next", "Skipping."), "previous": ("POST", "/me/player/previous", "Going back.")}
    if action not in routes:
        raise SpotifyError("I can pause, resume, skip or go back.")
    method, path, ok = routes[action]
    r = _call(method, path)
    if r.status_code in (200, 202, 204):
        return ok
    raise SpotifyError(_error_text(r))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    try:
        if cmd == "login":
            print(login())
        elif cmd == "play":
            print(play(" ".join(sys.argv[2:])))
        elif cmd in ("pause", "resume", "next", "previous"):
            print(control(cmd))
        else:
            print("usage: python spotify.py login | play <song> | pause | resume | next | previous")
    except SpotifyError as e:
        print(e)
        sys.exit(1)
