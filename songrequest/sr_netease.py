"""网易云音乐：搜索走公开网页接口，播放交给本机的网易云客户端（或浏览器）。

没有用任何账号。搜索接口是网页版自己在用的那个；它不是官方承诺的 API，
可能变，所以失败时只给提示，不会影响别的功能。
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

import httpx

SEARCH_URL = "https://music.163.com/api/search/get"      # POST；/get/web 返回的是加密串
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": "https://music.163.com/",
}


@dataclass
class Song:
    id: str
    title: str
    artist: str
    provider: str = "netease"

    def label(self) -> str:
        return f"{self.title} - {self.artist}" if self.artist else self.title


def search(client: httpx.Client, query: str) -> Song | None:
    resp = client.post(SEARCH_URL, data={"s": query, "type": 1, "offset": 0, "limit": 5},
                       headers=_HEADERS, timeout=8.0)
    resp.raise_for_status()
    body = resp.json()
    result = body.get("result") if isinstance(body, dict) else None
    if isinstance(result, str):          # 接口改成了加密返回：当没搜到，别崩
        return None
    songs = (result or {}).get("songs") or []
    for item in songs:
        sid = item.get("id")
        if not sid:
            continue
        artists = item.get("artists") or item.get("ar") or []
        artist = "/".join(str(a.get("name", "")) for a in artists if a.get("name"))
        return Song(str(sid), str(item.get("name", "")), artist)
    return None


def play_uri(song: Song) -> str:
    """网易云桌面客户端的协议：orpheus:// 后面跟 base64 的 JSON，cmd=play 直接开播。"""
    payload = json.dumps({"type": "song", "id": song.id, "cmd": "play"},
                         separators=(",", ":"))
    return "orpheus://" + base64.b64encode(payload.encode()).decode()


def web_uri(song: Song) -> str:
    return f"https://music.163.com/#/song?id={song.id}"
