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
import sr_lyrics as lyrics
import sr_ncm as ncm
import sr_netease as netease
import sr_queue as squeue
import sr_spotify as spotify
import sr_websearch as websearch
from sr_parse import DEFAULT_PREFIXES, parse_request

DEFAULTS = {
    "provider": "netease",
    "prefixes": DEFAULT_PREFIXES,
    "listen": "both",             # both | mic | speaker：听谁说的
    "skip_vip": True,             # 网易云：避开会员专享、要单买的版本（客户端放不出来）
    "show_tips": True,            # 点歌成功时在软件里提示一句（出错的提示一直会有）
    "fallback_page": True,        # 网易云没搜到可播的：打开网页搜索页让你自己挑
    "lyric_offset_s": "0",        # 歌词提前（正）或延后（负）几秒：播放进度是估的，可以在这里校
    "cooldown_s": 15,
    "mic_priority_s": "2",        # 嘈杂时扬声器里别人的声音可能也像点歌：麦克风的优先，扬声器的等这么久（0=不等）
    "spotify_queue": False,
    "netease_open": "client",
    "spotify_client_id": "",
    "spotify_refresh_token": "",
    "queue_mode": True,           # 网易云：已经有歌在放时，新点的排队，放完再放；关了就立刻换
    "pause_words": ["暂停", "暂停播放", "先停一下"],
    "resume_words": ["继续播放", "继续放", "恢复播放"],
    "next_words": ["下一首", "下一曲", "切歌", "换一首"],
    "prev_words": ["上一首", "上一曲"],
    "clear_words": ["清空队列", "清空点歌"],
    "search_urls": {},            # 覆盖搜索页地址：{"qishui": "https://…{q}…"}
}

#: 各平台的客户端在系统媒体控件里的程序名片段
PLAYERS = {"netease": ("cloudmusic",), "spotify": ("spotify",), "qqmusic": ("qqmusic",),
           "qishui": ("soda",)}
#: 选了「用浏览器打开网易云」时，歌是在浏览器里放的
BROWSERS = ("chrome", "msedge", "firefox")


class SongRequest:
    def __init__(self, api, client: httpx.Client | None = None) -> None:
        self.api = api
        self.http = client or httpx.Client()
        cfg = api.config()
        old = cfg.get("channels")                        # 0.1.1 及以前的写法：通道列表
        if "listen" not in cfg and isinstance(old, list) and len(old) == 1:
            cfg["listen"] = "speaker" if old == ["speaker"] else "mic"
        for k, v in DEFAULTS.items():
            cfg.setdefault(k, v)
        self._last = 0.0
        self._busy = threading.Lock()
        self._login_started = False
        self._mic_at = 0.0
        self._pending: list = []
        self._pending_lock = threading.Lock()
        self.songs = squeue.SongQueue(api.data_dir / "queue.json")
        self._stop = threading.Event()
        self._watcher = threading.Thread(target=self._watch, name="songrequest-queue",
                                         daemon=True)
        self._watcher.start()
        self.lyrics = lyrics.Lyrics(self.http)
        self.ncm = ncm.NcmLink(api, self.cfg)
        self.spotify = spotify.Spotify(
            self.http, cfg.get("spotify_client_id", ""), cfg.get("spotify_refresh_token", ""),
            on_refresh_token=self._save_refresh)

    def cfg(self) -> dict:
        """当前配置，缺的项用默认值补上。每次都重新合并：设置页保存后宿主会让配置对象
        重读磁盘，启动时写进去的默认值就没了（曾因此点歌报 KeyError: 'channels'）。"""
        return {**DEFAULTS, **self.api.config()}

    def follow_player(self, _changed: dict | None = None) -> None:
        """歌名、歌词、排队和语音控制只认选中的那个平台，看视频时不会当成在放歌。

        1.7.2 及以前的软件没有这个接口，还是系统当前显示谁就是谁。
        """
        if not hasattr(self.api, "use_player"):
            return
        cfg = self.cfg()
        names = PLAYERS.get(str(cfg["provider"]), ())
        if cfg["provider"] == "netease" and cfg["netease_open"] == "web":
            names += BROWSERS
        self.api.use_player(*names)

    def _save_refresh(self, token: str) -> None:
        self.api.config()["spotify_refresh_token"] = token
        self.api.save_config()

    # ---------- 入口 ----------
    def on_text(self, text: str, channel: str) -> None:
        cfg = self.cfg()
        heard = {"mic": ["mic"], "speaker": ["speaker"]}.get(str(cfg["listen"]),
                                                              ["mic", "speaker"])
        if channel not in heard:
            return
        if self._control(text, cfg):
            return
        query = parse_request(text, cfg["prefixes"])
        if not query:
            return
        try:
            hold = float(str(cfg["mic_priority_s"]).replace(",", ".") or 0)
        except ValueError:
            hold = 0.0
        now = time.time()
        if channel == "mic":
            self._mic_at = now                       # 自己说的：马上办，并撤掉还在等的扬声器那句
            with self._pending_lock:
                for timer in self._pending:
                    timer.cancel()
                self._pending = []
        elif hold > 0 and "mic" in heard:
            if now - self._mic_at < hold:
                self.api.log.info("扬声器里听到点歌「%s」，但你刚用麦克风点过，让麦克风的优先", query)
                return
            timer = threading.Timer(hold, self._accept, args=(query, channel, cfg))
            timer.daemon = True
            with self._pending_lock:
                self._pending.append(timer)
            timer.start()
            return
        self._accept(query, channel, cfg)

    def _accept(self, query: str, channel: str, cfg: dict) -> None:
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

    # ---------- 语音控制：暂停 / 继续 / 下一首 / 上一首 / 清空队列 ----------
    @staticmethod
    def _said(text: str, words: list) -> bool:
        t = (text or "").strip().strip(" \t，。,.！!？?、")
        return bool(t) and t.lower() in {str(w).strip().lower() for w in words if str(w).strip()}

    def _control(self, text: str, cfg: dict) -> bool:
        """整句话就是控制词才算（避免聊天里随口说到“下一首”）。"""
        for action, key in (("pause", "pause_words"), ("play", "resume_words"),
                            ("next", "next_words"), ("previous", "prev_words"),
                            ("clear", "clear_words")):
            if not self._said(text, cfg[key]):
                continue
            if action == "clear":
                count = self.songs.clear()
                self._tip(f"已清空点歌队列（{count} 首）")
            elif action == "next":
                self.skip()
            elif not self.api.media_control(action):
                self.api.notify("没找到正在运行的音乐软件（插件里的「音乐平台」选对了吗）")
            else:
                self._tip({"pause": "已暂停", "play": "继续播放", "previous": "上一首"}[action])
            return True
        return False

    def skip(self) -> None:
        """下一首：队里有就放队里的，没有就交给播放器自己切。"""
        entry = self.songs.take_next()
        if entry is not None:
            self._play_entry(entry)
        elif not self.api.media_control("next"):
            self.api.notify("没找到可控制的播放器")
        else:
            self._tip("下一首")

    def _play_entry(self, entry: dict) -> bool:
        uri = entry.get("web_uri") if self.cfg()["netease_open"] == "web" else entry.get("uri")
        if uri and self.api.open_uri(str(uri)):
            self.songs.play(entry)
            self._tip(f"播放：{entry.get('label', '')}")
            return True
        self.api.notify(f"打不开 {entry.get('label', '')}")
        return False

    def _watch(self) -> None:
        """后台每 2 秒看一眼：我们放的这首放完了就接着放队里的下一首。"""
        while not self._stop.wait(2.0):
            try:
                if not self.songs.queue or self.songs.current is None:
                    continue
                playing = self.api.now_playing()
                if playing and self.songs.finished(playing):
                    entry = self.songs.take_next()
                    if entry is not None:
                        self._play_entry(entry)
            except Exception:  # noqa: BLE001
                self.api.log.debug("队列检查出错", exc_info=True)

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
        cfg = self.cfg()
        song = netease.search(self.http, query, bool(cfg["skip_vip"]))
        if song is None:
            if cfg["fallback_page"] and self.api.open_uri(netease.search_page_uri(query)):
                self.api.notify(f"网易云没搜到「{query}」，打开了搜索页")
            else:
                self.api.notify(f"网易云没搜到「{query}」")
            return
        entry = {"label": song.label(), "title": song.title, "artist": song.artist,
                 "uri": netease.play_uri(song), "web_uri": netease.web_uri(song)}
        playing = self.api.now_playing()
        busy = bool(playing) and playing.get("song_state") != "已暂停"
        # 网易云开着时再用 orpheus:// 打开会多出第二个客户端：不管有没有开「排队模式」都先排队
        if busy and (cfg["queue_mode"] or (cfg["netease_open"] != "web" and netease.client_running())):
            place = self.songs.add(entry)
            if place:
                self.api.notify(f"已加入队列（第 {place} 首）：{song.label()}")
            else:
                self.api.notify("点歌队列满了")
            return
        uri = (netease.web_uri(song) if self.cfg()["netease_open"] == "web"
               else netease.play_uri(song))
        if self.api.open_uri(uri):
            self.songs.play(entry)
            self._tip(f"点歌：{song.label()}")
        elif uri.startswith("orpheus://") and self.api.open_uri(netease.web_uri(song)):
            self._tip(f"点歌：{song.label()}（没装网易云客户端，用浏览器打开）")
        else:
            self.api.notify(f"找到了 {song.label()}，但打不开网易云")

    def _tip(self, message: str) -> None:
        """成功的提示可以在设置里关掉；失败的提示不受影响。"""
        if self.cfg()["show_tips"]:
            self.api.notify(message)

    # ---------- 看板变量：歌名、歌手、上一句 / 当前 / 下一句歌词 ----------
    BOARD_ITEMS = [("song", "歌名"), ("artist", "歌手"), ("lyric_prev", "上一句歌词"),
                   ("lyric_now", "当前歌词"), ("lyric_next", "下一句歌词"),
                   ("next_song", "下一首歌名"), ("next_artist", "下一首歌手"),
                   ("next_label", "下一首（歌名 - 歌手）"), ("queue_count", "队列里还有几首"),
                   ("queue_list", "队列（前三首）"), ("last_request", "最近点的一首"),
                   ("request_count", "点过几首")]

    def board(self, ctx: dict) -> dict:
        """看板每秒来问一次：只读缓存，歌词在后台取。没在放（ctx 里没有歌名）就都是空。"""
        song = str(ctx.get("song") or "")
        artist = str(ctx.get("artist") or "")
        q = self.songs.queue
        nxt = q[0] if q else {}
        last = self.songs.history[-1] if self.songs.history else {}
        out = {"song": song, "artist": artist,
               "lyric_prev": "", "lyric_now": "", "lyric_next": "",
               "next_song": nxt.get("title", ""), "next_artist": nxt.get("artist", ""),
               "next_label": nxt.get("label", ""),
               "queue_count": str(len(q)) if q else "",
               "queue_list": " · ".join(f"{i}.{x.get('label', '')}"
                                        for i, x in enumerate(q[:3], 1)),
               "last_request": last.get("label", ""),
               "request_count": str(len(self.songs.history)) if self.songs.history else ""}
        seconds = ctx.get("seconds")
        if not song or seconds is None:
            return out
        lines = self.lyrics.lines(song, artist)
        if lines:
            try:
                shift = float(str(self.cfg()["lyric_offset_s"]).replace(",", ".") or 0)
            except ValueError:
                shift = 0.0
            out["lyric_prev"], out["lyric_now"], out["lyric_next"] = lyrics.pick_lines(
                lines, float(seconds) + shift)
        return out

    # ---------- 插件页上的队列列表（点一下删除） ----------
    def queue_rows(self) -> list[dict]:
        return [{"id": str(x.get("id") or i), "text": str(x.get("label", ""))}
                for i, x in enumerate(self.songs.queue)]

    def queue_remove(self, row_id: str) -> None:
        self.songs.remove_id(row_id)

    # ---------- 插件页上的「连接 / 检测」 ----------
    def status(self) -> list[dict]:
        """状态条要放进一行：每项名字和说明都很短。"""
        cfg = self.cfg()
        provider = cfg["provider"]
        rows: list[dict] = []
        if provider == "spotify":
            if not cfg["spotify_client_id"]:
                rows.append({"name": "Spotify", "state": "bad", "text": "没填 Client ID"})
            elif self.spotify.signed_in:
                rows.append({"name": "Spotify", "state": "ok", "text": "已登录"})
            else:
                rows.append({"name": "Spotify", "state": "warn", "text": "未授权"})
        elif provider in websearch.PROVIDERS:
            rows.append({"name": websearch.PROVIDERS[provider][0], "state": "ok",
                         "text": "打开搜索页"})
        else:
            ok, _ms, text = netease.ping(self.http)
            rows.append({"name": "网易云搜索", "state": "ok" if ok else "bad",
                         "text": f"{_ms} ms" if ok else text})
            rows.extend(self.ncm.status_rows())
        return rows

    def _web(self, provider: str, query: str) -> None:
        name = websearch.PROVIDERS[provider][0]
        url = websearch.search_url(provider, query, self.cfg().get("search_urls"))
        if self.api.open_uri(url):
            self._tip(f"点歌：在{name}里搜「{query}」（打开了搜索页）")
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
            self._tip(f"点歌：{song.label()}")
        except spotify.SpotifyError as exc:
            if exc.reason in ("PREMIUM_REQUIRED", "NO_ACTIVE_DEVICE") or exc.status == 404:
                # 不是 Premium 或没有活动设备：让桌面端自己打开这首
                if self.api.open_uri(song.id):
                    self._tip(f"点歌：{song.label()}（用 Spotify 客户端打开）")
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
    api.on_status(_instance.status)
    if hasattr(api, "on_actions"):                  # 老版本的软件没有，就没有一键配置按钮
        api.on_actions("网易云播放同步", _instance.ncm.actions, _instance.ncm.run)
    if hasattr(api, "on_flags"):
        api.on_flags(lambda: {"ready": _instance.ncm.ready() if _instance else True})
    if hasattr(api, "on_list"):                     # 老版本的软件没有这个接口，只是少一个删除列表
        api.on_list("点歌队列", _instance.queue_rows, _instance.queue_remove)
    _instance.follow_player()
    if hasattr(api, "use_player"):
        api.on("config", _instance.follow_player)
    api.board_variables("点歌", SongRequest.BOARD_ITEMS, _instance.board)


def unregister() -> None:
    global _instance
    if _instance is not None:
        _instance._stop.set()
        _instance.http.close()
    _instance = None
