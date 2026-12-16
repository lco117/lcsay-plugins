"""歌词：按网易云里正在放的歌，取带时间的歌词，再按已播秒数找出上一句、当前句、下一句。

取歌词会联网，所以只在后台线程里做；`board()` 每秒被看板调用一次，只读缓存、马上返回。
"""

from __future__ import annotations

import bisect
import re
import threading

import httpx

LYRIC_URL = "https://music.163.com/api/song/lyric"
SEARCH_URL = "https://music.163.com/api/cloudsearch/pc"
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Referer": "https://music.163.com/"}
_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:\.\d{1,3})?)\]")
_CREDIT = re.compile(r"^\s*(作词|作曲|编曲|制作人?|监制|演唱|混音|母带|录音|策划|和声|吉他|贝斯|鼓|"
                     r"词|曲|lyrics?|music|composer|arranger|producer)\s*[:：]", re.I)
CACHE_MAX = 30
TRIES = 5                       # 同名的几个版本里最多试几个，找带歌词的


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """LRC → [(秒, 歌词)]，按时间排好。一行多个时间戳各算一句；作词作曲这类署名行去掉。"""
    out: list[tuple[float, str]] = []
    for raw in (text or "").splitlines():
        stamps = list(_STAMP.finditer(raw))
        if not stamps:
            continue
        words = raw[stamps[-1].end():].strip()
        if _CREDIT.match(words):
            continue
        for m in stamps:
            out.append((int(m[1]) * 60 + float(m[2]), words))
    out.sort(key=lambda x: x[0])
    return out


def pick_lines(lines: list[tuple[float, str]], seconds: float) -> tuple[str, str, str]:
    """已播 seconds 秒时的 (上一句, 当前句, 下一句)。还没唱到第一句时当前句是空的。"""
    if not lines:
        return "", "", ""
    index = bisect.bisect_right([t for t, _ in lines], seconds) - 1
    text = [w for _, w in lines]
    prev = text[index - 1] if index >= 1 else ""
    now = text[index] if index >= 0 else ""
    nxt = text[index + 1] if index + 1 < len(text) else ""
    return prev, now, nxt


def _artists(item: dict) -> str:
    return "/".join(str(a.get("name", "")) for a in (item.get("ar") or item.get("artists") or [])
                    if a.get("name"))


class Lyrics:
    def __init__(self, client: httpx.Client) -> None:
        self.http = client
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], list[tuple[float, str]] | None] = {}
        self._asking: set[tuple[str, str]] = set()

    def lines(self, song: str, artist: str) -> list[tuple[float, str]] | None:
        """缓存里的歌词；还没取到就先返回 None 并在后台去取。"""
        key = (song, artist)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            if key in self._asking:
                return None
            self._asking.add(key)
        threading.Thread(target=self._fetch, args=(key,), name="lyrics", daemon=True).start()
        return None

    def ready(self, song: str, artist: str) -> bool:
        with self._lock:
            return (song, artist) in self._cache

    def _fetch(self, key: tuple[str, str]) -> None:
        got: list[tuple[float, str]] = []
        try:
            got = self._find(*key)
        except (httpx.HTTPError, ValueError, RuntimeError):
            pass
        with self._lock:
            while len(self._cache) >= CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = got
            self._asking.discard(key)

    def _find(self, song: str, artist: str) -> list[tuple[float, str]]:
        resp = self.http.post(SEARCH_URL, data={"s": f"{song} {artist}".strip(), "type": 1,
                                                "offset": 0, "limit": 20},
                              headers=_HEADERS, timeout=8.0)
        resp.raise_for_status()
        songs = ((resp.json().get("result") or {}).get("songs") or [])
        want = song.strip().lower()
        who = artist.strip().lower()

        def score(item: dict) -> float:
            title = str(item.get("name", "")).strip().lower()
            value = 0.0
            if title == want:
                value += 100
            elif want and want in title:
                value += 30
            if who and who in _artists(item).lower():
                value += 50
            return value + float(item.get("pop") or 0) / 10

        ranked = sorted((x for x in songs if isinstance(x, dict) and x.get("id")),
                        key=lambda x: -score(x))
        for item in ranked[:TRIES]:
            got = self.http.get(LYRIC_URL, params={"id": item["id"], "lv": 1, "kv": 1, "tv": -1},
                                headers=_HEADERS, timeout=8.0)
            got.raise_for_status()
            lines = parse_lrc(((got.json().get("lrc") or {}).get("lyric")) or "")
            if lines:
                return lines
        return []
