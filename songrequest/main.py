"""点歌插件：听到"点歌 xxx"就去网易云音乐或 Spotify 播放。

配置在同目录 config.json（没有就用默认）：
{
  "provider": "netease",            // netease | spotify
  "prefixes": ["点歌", "来一首"],   // 句首触发词
  "channels": ["mic", "speaker"],   // 听谁的：mic=我自己，speaker=别人（扬声器通道）
  "cooldown_s": 15,                 // 两次点歌之间至少隔多少秒
  "spotify_queue": false,           // true=加到队列，false=立刻播
  "netease_open": "client",         // client=用网易云客户端，web=用浏览器
  "spotify_client_id": ""
}
"""

from __future__ import annotations

import threading
import time

import httpx
import sr_netease as netease
import sr_spotify as spotify
import sr_websearch as websearch
from sr_parse import DEFAULT_PREFIXES, parse_request

DEFAULTS = {
    "provider": "netease",
    "prefixes": DEFAULT_PREFIXES,
    "channels": ["mic", "speaker"],
    "cooldown_s": 15,
    "spotify_queue": False,
    "netease_open": "client",
    "spotify_client_id": "",
    "spotify_refresh_token": "",
    "search_urls": {},            # 覆盖搜索页地址：{"qishui": "https://…{q}…"}
}


class SongRequest:
    def __init__(self, api, client: httpx.Client | None = None) -> None:
        self.api = api
        self.http = client or httpx.Client()
        cfg = api.config()
        for k, v in DEFAULTS.items():
            cfg.setdefault(k, v)
        self._last = 0.0
        self._busy = threading.Lock()
        self._login_started = False
        self.spotify = spotify.Spotify(
            self.http, cfg.get("spotify_client_id", ""), cfg.get("spotify_refresh_token", ""),
            on_refresh_token=self._save_refresh)

    def cfg(self) -> dict:
        """当前配置，缺的项用默认值补上。每次都重新合并：设置页保存后宿主会让配置对象
        重读磁盘，启动时写进去的默认值就没了（曾因此点歌报 KeyError: 'channels'）。"""
        return {**DEFAULTS, **self.api.config()}

    def _save_refresh(self, token: str) -> None:
        self.api.config()["spotify_refresh_token"] = token
        self.api.save_config()

    # ---------- 入口 ----------
    def on_text(self, text: str, channel: str) -> None:
        cfg = self.cfg()
        if channel not in cfg["channels"]:
            return
        query = parse_request(text, cfg["prefixes"])
        if not query:
            return
        now = time.time()
        if now - self._last < float(cfg["cooldown_s"]):
            self.api.log.info("听到点歌「%s」，但还在冷却（%s 秒内只点一次），忽略", query,
                              cfg["cooldown_s"])
            return
        if not self._busy.acquire(blocking=False):
            self.api.log.info("听到点歌「%s」，但上一首还在处理，忽略", query)
            return
        try:
            self._last = now
            self.api.log.info("听到点歌：%s（%s，%s）", query, cfg["provider"], channel)
            self.handle(query)
        finally:
            self._busy.release()

    def handle(self, query: str) -> None:
        provider = self.cfg()["provider"]
        try:
            if provider == "spotify":
                self._spotify(query)
            elif provider in websearch.PROVIDERS:
                self._web(provider, query)
            else:
                self._netease(query)
        except httpx.HTTPError as exc:
            self.api.notify(f"点歌没成功：网络出错（{exc.__class__.__name__}）")
        except spotify.SpotifyError as exc:
            self.api.notify(f"点歌没成功：{exc}")

    # ---------- 各平台 ----------
    def _netease(self, query: str) -> None:
        song = netease.search(self.http, query)
        if song is None:
            self.api.notify(f"网易云没搜到「{query}」")
            return
        uri = (netease.web_uri(song) if self.cfg()["netease_open"] == "web"
               else netease.play_uri(song))
        if self.api.open_uri(uri):
            self.api.notify(f"点歌：{song.label()}")
        elif uri.startswith("orpheus://") and self.api.open_uri(netease.web_uri(song)):
            self.api.notify(f"点歌：{song.label()}（没装网易云客户端，用浏览器打开）")
        else:
            self.api.notify(f"找到了 {song.label()}，但打不开网易云")

    def _web(self, provider: str, query: str) -> None:
        name = websearch.PROVIDERS[provider][0]
        url = websearch.search_url(provider, query, self.cfg().get("search_urls"))
        if self.api.open_uri(url):
            self.api.notify(f"点歌：在{name}里搜「{query}」（打开了搜索页）")
        else:
            self.api.notify(f"{name}的搜索页打不开")

    def _spotify(self, query: str) -> None:
        cfg = self.cfg()
        if not cfg["spotify_client_id"]:
            self.api.notify("还没填 Spotify 的 Client ID（见插件配置）")
            return
        if not self.spotify.signed_in:
            self._login()
            return
        song = self.spotify.search(query)
        if song is None:
            self.api.notify(f"Spotify 没搜到「{query}」")
            return
        try:
            self.spotify.play(song, queue=bool(cfg["spotify_queue"]))
            self.api.notify(f"点歌：{song.label()}")
        except spotify.SpotifyError as exc:
            if exc.reason in ("PREMIUM_REQUIRED", "NO_ACTIVE_DEVICE") or exc.status == 404:
                # 不是 Premium 或没有活动设备：让桌面端自己打开这首
                if self.api.open_uri(song.id):
                    self.api.notify(f"点歌：{song.label()}（用 Spotify 客户端打开）")
                    return
            raise

    def _login(self) -> None:
        if self._login_started:
            return
        self._login_started = True
        self.api.notify("第一次用 Spotify：浏览器会打开授权页，授权后再点一次")

        def work() -> None:
            try:
                got = spotify.run_login(self.cfg()["spotify_client_id"],
                                        self.api.open_uri)
                if got:
                    self.spotify.exchange_code(*got)
                    self.api.notify("Spotify 已登录")
                else:
                    self.api.notify("Spotify 授权没有完成")
            except Exception as exc:  # noqa: BLE001
                self.api.notify(f"Spotify 登录失败：{exc}")
            finally:
                self._login_started = False

        threading.Thread(target=work, name="spotify-login", daemon=True).start()


_instance: SongRequest | None = None


def register(api) -> None:
    global _instance
    _instance = SongRequest(api)
    api.on_text(_instance.on_text)


def unregister() -> None:
    global _instance
    if _instance is not None:
        _instance.http.close()
    _instance = None
