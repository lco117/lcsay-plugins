"""Spotify：官方 Web API + PKCE 授权（不需要 client secret，用户自己建一个应用填 Client ID）。

- 搜索任何账号都行；直接开播和插队需要 Premium（Spotify 的规定）。
- 没有活动设备或不是 Premium 时，退而用 `spotify:track:` 协议让桌面端自己放。
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable

import httpx

from sr_netease import Song

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
REDIRECT_PORT = 8898
REDIRECT_URI = f"http://127.0.0.1:{REDIRECT_PORT}/callback"
SCOPES = "user-modify-playback-state user-read-playback-state"


def make_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def authorize_url(client_id: str, challenge: str, state: str) -> str:
    q = {"client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT_URI,
         "scope": SCOPES, "code_challenge_method": "S256", "code_challenge": challenge,
         "state": state}
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


class SpotifyError(RuntimeError):
    def __init__(self, message: str, status: int = 0, reason: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


class Spotify:
    def __init__(self, client: httpx.Client, client_id: str, refresh_token: str = "",
                 on_refresh_token: Callable[[str], None] | None = None) -> None:
        self.http = client
        self.client_id = client_id
        self.refresh_token = refresh_token
        self._on_refresh = on_refresh_token
        self._access = ""
        self._expires = 0.0

    @property
    def signed_in(self) -> bool:
        return bool(self.refresh_token)

    # ---------- 授权 ----------
    def exchange_code(self, code: str, verifier: str) -> None:
        r = self.http.post(TOKEN_URL, data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
            "client_id": self.client_id, "code_verifier": verifier}, timeout=10.0)
        self._take_token(r)

    def _take_token(self, r: httpx.Response) -> None:
        if r.status_code != 200:
            raise SpotifyError(f"授权失败（{r.status_code}）", r.status_code)
        data = r.json()
        self._access = data["access_token"]
        self._expires = time.time() + float(data.get("expires_in", 3600)) - 30
        new_refresh = data.get("refresh_token")
        if new_refresh and new_refresh != self.refresh_token:
            self.refresh_token = new_refresh
            if self._on_refresh:
                self._on_refresh(new_refresh)

    def _token(self) -> str:
        if self._access and time.time() < self._expires:
            return self._access
        if not self.refresh_token:
            raise SpotifyError("还没登录 Spotify", 401)
        r = self.http.post(TOKEN_URL, data={
            "grant_type": "refresh_token", "refresh_token": self.refresh_token,
            "client_id": self.client_id}, timeout=10.0)
        self._take_token(r)
        return self._access

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._token()}"}
        return self.http.request(method, API + path, headers=headers, timeout=8.0, **kw)

    # ---------- 业务 ----------
    def search(self, query: str) -> Song | None:
        r = self._call("GET", "/search", params={"q": query, "type": "track", "limit": 1})
        if r.status_code != 200:
            raise SpotifyError(f"搜索失败（{r.status_code}）", r.status_code)
        items = ((r.json() or {}).get("tracks") or {}).get("items") or []
        if not items:
            return None
        t = items[0]
        artists = "/".join(a.get("name", "") for a in t.get("artists", []))
        return Song(str(t["uri"]), str(t.get("name", "")), artists, provider="spotify")

    def play(self, song: Song, queue: bool = False) -> bool:
        """成功返回 True；需要 Premium / 没有设备时抛 SpotifyError（reason 带原因）。"""
        if queue:
            r = self._call("POST", "/me/player/queue", params={"uri": song.id})
        else:
            r = self._call("PUT", "/me/player/play", json={"uris": [song.id]})
        if r.status_code in (200, 202, 204):
            return True
        reason = ""
        try:
            reason = str(((r.json() or {}).get("error") or {}).get("reason") or "")
        except ValueError:
            pass
        raise SpotifyError(f"播放失败（{r.status_code} {reason}）", r.status_code, reason)


def run_login(client_id: str, open_browser: Callable[[str], bool],
              timeout: float = 180.0) -> tuple[str, str] | None:
    """开浏览器让用户授权，在本机 8898 端口收一次回调。返回 (code, verifier)。"""
    verifier, challenge = make_pkce()
    state = secrets.token_urlsafe(16)
    box: dict = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state and q.get("code"):
                box["code"] = q["code"][0]
                body = "已授权，可以关掉这个页面了。"
            else:
                body = "授权没有完成。"
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            done.set()

        def log_message(self, *a):  # 不往控制台刷
            pass

    server = http.server.HTTPServer(("127.0.0.1", REDIRECT_PORT), Handler)
    server.timeout = 1.0
    try:
        if not open_browser(authorize_url(client_id, challenge, state)):
            return None
        end = time.time() + timeout
        while not done.is_set() and time.time() < end:
            server.handle_request()
    finally:
        server.server_close()
    return (box["code"], verifier) if "code" in box else None
