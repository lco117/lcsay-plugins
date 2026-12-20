"""网易云音乐：搜索走公开网页接口，播放交给本机的网易云客户端（或浏览器）。

没有用任何账号。搜索接口是网页版自己在用的那个；它不是官方承诺的 API，
可能变，所以失败时只给提示，不会影响别的功能。
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

import httpx

SEARCH_URL = "https://music.163.com/api/cloudsearch/pc"   # POST；比 /search/get 多带热度（pop）和版权（fee）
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


def _artist_of(item: dict) -> str:
    artists = item.get("ar") or item.get("artists") or []
    return "/".join(str(a.get("name", "")) for a in artists if a.get("name"))


def _score(item: dict, query: str, skip_vip: bool = True) -> float:
    """挑哪一首：网易云排第一的常常是翻唱，或者只有会员能放的版本（客户端放不出来，
    会接着放上一首——曾经点「稻香」放出了「红尘客栈」）。所以：
    会员专享（fee 1）、要买专辑（fee 4）的大幅降权；歌名和关键词一模一样的加分；
    带「(钢琴版)」「(Live)」这类括号后缀的略降；其余看热度。"""
    title = str(item.get("name", "")).strip()
    key = query.strip().lower()
    score = float(item.get("pop") or 0) / 10.0
    if title.lower() == key:
        score += 100
    elif key and key in title.lower():
        score += 20
    if any(m in title for m in ("(", "（", "《")) and title.lower() != key:
        score -= 10
    if skip_vip and item.get("fee") in (1, 4):
        score -= 200
    return score


def search(client: httpx.Client, query: str, skip_vip: bool = True) -> Song | None:
    resp = client.post(SEARCH_URL, data={"s": query, "type": 1, "offset": 0, "limit": 20},
                       headers=_HEADERS, timeout=8.0)
    resp.raise_for_status()
    body = resp.json()
    result = body.get("result") if isinstance(body, dict) else None
    if isinstance(result, str):          # 接口改成了加密返回：当没搜到，别崩
        return None
    songs = [x for x in ((result or {}).get("songs") or []) if isinstance(x, dict) and x.get("id")]
    if not songs:
        return None
    # sorted 是稳定排序：分数相同的保持网易云自己的先后
    best = sorted(songs, key=lambda item: -_score(item, query, skip_vip))[0]
    return Song(str(best["id"]), str(best.get("name", "")), _artist_of(best))


def search_page_uri(query: str) -> str:
    """网易云网页版的搜索页：搜不到可播的歌时，让用户自己挑。"""
    from urllib.parse import quote

    return f"https://music.163.com/#/search/m/?s={quote(query)}&type=1"


def ping(client: httpx.Client) -> tuple[bool, int, str]:
    """搜索接口连得上吗：(通不通, 耗时毫秒, 说明)。"""
    import time

    started = time.monotonic()
    try:
        resp = client.post(SEARCH_URL, data={"s": "a", "type": 1, "offset": 0, "limit": 1},
                           headers=_HEADERS, timeout=6.0)
        resp.raise_for_status()
        body = resp.json()
    except httpx.HTTPError as exc:
        return False, 0, f"连不上（{exc.__class__.__name__}）"
    except ValueError:
        return False, 0, "返回的不是 JSON（接口可能变了）"
    ms = round((time.monotonic() - started) * 1000)
    result = body.get("result") if isinstance(body, dict) else None
    if isinstance(result, str):
        return False, ms, "接口改成了加密返回，搜不了歌"
    return True, ms, f"连得上，{ms} ms"


def client_installed() -> bool:
    """本机有没有网易云客户端：它会注册 orpheus:// 协议。只在 Windows 上查得到。"""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "orpheus"):
            return True
    except (ImportError, OSError):
        return False


def client_running() -> bool:
    """网易云客户端现在是不是开着。用协议再开一次会多出第二个窗口，所以开着时不能再 open。"""
    import subprocess

    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq cloudmusic.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "cloudmusic.exe" in out.lower()


def play_uri(song: Song) -> str:
    """网易云桌面客户端的协议：orpheus:// 后面跟 base64 的 JSON，cmd=play 直接开播。"""
    payload = json.dumps({"type": "song", "id": song.id, "cmd": "play"},
                         separators=(",", ":"))
    return "orpheus://" + base64.b64encode(payload.encode()).decode()


def web_uri(song: Song) -> str:
    return f"https://music.163.com/#/song?id={song.id}"
