import json
import logging
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main as sr  # noqa: E402
import sr_netease  # noqa: E402
import sr_spotify  # noqa: E402
from sr_parse import parse_request  # noqa: E402


@pytest.mark.parametrize("text,want", [
    ("点歌 晴天", "晴天"),
    ("点歌，晴天。", "晴天"),
    ("点一首 夜曲 周杰伦", "夜曲 周杰伦"),
    ("来首Lemon", "Lemon"),
    ("play Shape of You", "Shape of You"),
    ("啊 点歌 稻香", "稻香"),
    ("点歌 晴天吧", "晴天"),
    ("我昨天点歌了", ""),       # 不在句首不触发
    ("点歌", ""),
    ("点歌 " + "啊" * 50, ""),   # 太长
    ("", ""),
])
def test_parse(text, want):
    assert parse_request(text) == want


class FakeApi:
    def __init__(self, cfg=None, tmp=None, playing=None):
        self._cfg = cfg or {}
        self.data_dir = tmp or Path(__import__("tempfile").mkdtemp())
        self.playing = playing or {}
        self.controls = []
        self.notes, self.opened = [], []
        self.log = logging.getLogger("test.songrequest")
        self.saved = 0

    def config(self):
        return self._cfg

    def save_config(self):
        self.saved += 1

    def notify(self, m):
        self.notes.append(m)

    def open_uri(self, u):
        self.opened.append(u)
        return True

    def now_playing(self):
        return dict(self.playing)

    def media_control(self, action):
        self.controls.append(action)
        return True


def netease_client(songs):
    def h(req):
        assert req.url.host == "music.163.com"
        return httpx.Response(200, json={"result": {"songs": songs}})
    return httpx.Client(transport=httpx.MockTransport(h))


def test_netease_play():
    api = FakeApi({"cooldown_s": 0, "mic_priority_s": "0"})
    c = netease_client([{"id": 186016, "name": "晴天", "artists": [{"name": "周杰伦"}]}])
    s = sr.SongRequest(api, c)
    s.on_text("点歌 晴天", "speaker")
    assert api.opened and api.opened[0].startswith("orpheus://")
    assert "晴天 - 周杰伦" in api.notes[-1]


def test_settings_page_save_does_not_lose_defaults():
    """设置页保存后宿主让配置对象重读磁盘：只剩用户改过的几项，默认值要自己补回来。"""
    api = FakeApi({"cooldown_s": 0})
    c = netease_client([{"id": 1, "name": "晴天", "artists": [{"name": "周杰伦"}]}])
    s = sr.SongRequest(api, c)
    api._cfg.clear()
    api._cfg["spotify_queue"] = True                      # 磁盘上只有用户填过的项
    s.on_text("点歌 晴天", "mic")
    assert api.opened and "晴天" in api.notes[-1]


def test_netease_skips_vip_only_and_prefers_exact_title():
    """排第一的是会员专享的钢琴版（客户端放不出来，会接着放上一首）：要选能放的、歌名一致的。"""
    songs = [
        {"id": 1, "name": "稻香 (钢琴版)", "ar": [{"name": "甲"}], "fee": 1, "pop": 100},
        {"id": 2, "name": "稻香(治愈版)", "ar": [{"name": "乙"}], "fee": 8, "pop": 90},
        {"id": 3, "name": "稻香", "ar": [{"name": "丙"}], "fee": 8, "pop": 85},
        {"id": 4, "name": "稻香", "ar": [{"name": "丁"}], "fee": 1, "pop": 100},
    ]
    got = sr_netease.search(netease_client(songs), "稻香")
    assert (got.id, got.artist) == ("3", "丙")
    only_vip = [{"id": 9, "name": "稻香", "ar": [{"name": "戊"}], "fee": 1, "pop": 50}]
    assert sr_netease.search(netease_client(only_vip), "稻香").id == "9"   # 只有它就还是给它


def test_listen_tips_and_fallback_page_options():
    song = [{"id": 5, "name": "晴天", "ar": [{"name": "甲"}], "fee": 0}]
    api = FakeApi({"cooldown_s": 0, "listen": "mic", "show_tips": False})
    s = sr.SongRequest(api, netease_client(song))
    s.on_text("点歌 晴天", "speaker")                      # 只听我自己：别人说的不理
    assert not api.opened
    s.on_text("点歌 晴天", "mic")
    assert api.opened and not api.notes                    # 成功的提示关掉了
    api2 = FakeApi({"cooldown_s": 0})
    sr.SongRequest(api2, netease_client([])).on_text("点歌 xx", "mic")
    assert "music.163.com/#/search" in api2.opened[-1] and "搜索页" in api2.notes[-1]
    api3 = FakeApi({"cooldown_s": 0, "fallback_page": False})
    sr.SongRequest(api3, netease_client([])).on_text("点歌 xx", "mic")
    assert not api3.opened and "没搜到" in api3.notes[-1]


def test_skip_vip_can_be_turned_off():
    songs = [{"id": 1, "name": "稻香", "ar": [], "fee": 1, "pop": 100},
             {"id": 2, "name": "稻香 (Live)", "ar": [], "fee": 8, "pop": 10}]
    assert sr_netease.search(netease_client(songs), "稻香").id == "2"
    assert sr_netease.search(netease_client(songs), "稻香", skip_vip=False).id == "1"


def test_status_rows_are_short_and_gated_by_ncm_setup(monkeypatch):
    import sr_ncm
    api = FakeApi({})
    s = sr.SongRequest(api, netease_client([]))
    s.ncm.status_rows = lambda: [{"name": "播放同步", "state": "bad", "text": "未配置"}]
    monkeypatch.setattr(sr_ncm, "configured", lambda: False)
    rows = {r["name"]: r for r in s.status()}
    assert rows["网易云搜索"]["state"] == "ok" and rows["网易云搜索"]["text"].endswith("ms")
    assert rows["播放同步"]["state"] == "bad"
    assert all(len(r["text"]) <= 12 for r in rows.values())   # 状态条要放进一行

    def boom(req):
        raise httpx.ConnectError("down")
    bad = sr.SongRequest(FakeApi({}), httpx.Client(transport=httpx.MockTransport(boom)))
    bad.ncm.status_rows = lambda: []
    assert {r["name"]: r for r in bad.status()}["网易云搜索"]["state"] == "bad"
    sp = sr.SongRequest(FakeApi({"provider": "spotify"}), netease_client([]))
    assert sp.status()[0]["state"] == "bad"                # 没填 Client ID
    assert sp.ncm.ready() and not sp.ncm.actions()          # 选 Spotify：不需要播放同步，也没有那个按钮


def test_manifest_gates_settings_by_provider_and_ready():
    cfg = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
    by = {f["key"]: f for f in cfg["settings"]}
    assert "show_if" not in by["provider"] and by["provider"]["default"] == "netease"
    assert by["spotify_client_id"]["show_if"] == {"provider": "spotify"}
    assert by["skip_vip"]["show_if"] == {"provider": "netease", "@ready": True}
    assert by["prefixes"]["show_if"] == {"@ready": True}


def test_parse_lrc_and_pick_lines():
    import sr_lyrics
    lrc = ("[00:00.00] 作词 : 某人\n[00:00.50]作曲 : 某人\n[00:10.00]第一句\n"
           "[00:20.50]第二句\n[00:30.00][00:50.00]副歌\n[01:00.000]尾声\n")
    lines = sr_lyrics.parse_lrc(lrc)
    assert [w for _, w in lines] == ["第一句", "第二句", "副歌", "副歌", "尾声"]   # 署名行去掉，多时间戳展开
    assert sr_lyrics.pick_lines(lines, 5) == ("", "", "第一句")                  # 还没唱
    assert sr_lyrics.pick_lines(lines, 12) == ("", "第一句", "第二句")
    assert sr_lyrics.pick_lines(lines, 25) == ("第一句", "第二句", "副歌")
    assert sr_lyrics.pick_lines(lines, 999) == ("副歌", "尾声", "")
    assert sr_lyrics.pick_lines([], 3) == ("", "", "")


def lyric_client(has_lyric=True):
    def h(req):
        if "cloudsearch" in req.url.path:
            return httpx.Response(200, json={"result": {"songs": [
                {"id": 7, "name": "晴天", "ar": [{"name": "周杰伦"}], "pop": 90},
                {"id": 8, "name": "晴天", "ar": [{"name": "别人"}], "pop": 50}]}})
        assert req.url.params["id"] in ("7", "8")
        text = "[00:05.00]故事的小黄花\n[00:10.00]从出生那年就飘着" if has_lyric else ""
        return httpx.Response(200, json={"lrc": {"lyric": text}})
    return httpx.Client(transport=httpx.MockTransport(h))


def test_board_variables_follow_playback_and_fetch_in_background():
    import time
    api = FakeApi({"cooldown_s": 0})
    s = sr.SongRequest(api, lyric_client())
    ctx = {"song": "晴天", "artist": "周杰伦", "seconds": 7.0}
    first = s.board(ctx)                                   # 第一次：歌词还在后台取，先只有歌名歌手
    assert first["song"] == "晴天" and first["artist"] == "周杰伦" and first["lyric_now"] == ""
    for _ in range(100):
        if s.lyrics.ready("晴天", "周杰伦"):
            break
        time.sleep(0.02)
    got = s.board(ctx)
    assert (got["lyric_prev"], got["lyric_now"], got["lyric_next"]) == (
        "", "故事的小黄花", "从出生那年就飘着")
    api._cfg["lyric_offset_s"] = "4"                       # 提前 4 秒：7+4=11 秒该唱第二句
    assert s.board(ctx)["lyric_now"] == "从出生那年就飘着"
    assert s.board({"song": "", "artist": "", "seconds": None})["lyric_now"] == ""   # 没在放


def test_missing_lyrics_do_not_break_the_board():
    import time
    s = sr.SongRequest(FakeApi({}), lyric_client(has_lyric=False))
    ctx = {"song": "冷门歌", "artist": "无名", "seconds": 3.0}
    s.board(ctx)
    for _ in range(100):
        if s.lyrics.ready("冷门歌", "无名"):
            break
        time.sleep(0.02)
    out = s.board(ctx)
    assert out["song"] == "冷门歌" and out["lyric_now"] == ""


def test_netease_orpheus_payload():
    import base64
    uri = sr_netease.play_uri(sr_netease.Song("1", "a", "b"))
    data = json.loads(base64.b64decode(uri[len("orpheus://"):]))
    assert data == {"type": "song", "id": "1", "cmd": "play"}


def test_netease_no_result_and_channel_and_cooldown():
    api = FakeApi({"cooldown_s": 60, "channels": ["speaker"]})
    s = sr.SongRequest(api, netease_client([]))
    s.on_text("点歌 xx", "mic")            # 通道不在名单
    assert not api.notes
    s.on_text("点歌 xx", "speaker")
    assert "没搜到" in api.notes[-1]
    n = len(api.notes)
    s.on_text("点歌 yy", "speaker")        # 冷却中
    assert len(api.notes) == n


def test_netease_network_error_is_reported():
    def h(req):
        raise httpx.ConnectError("x")
    api = FakeApi({"cooldown_s": 0})
    sr.SongRequest(api, httpx.Client(transport=httpx.MockTransport(h))).on_text("点歌 a", "mic")
    assert "网络出错" in api.notes[-1]


def spotify_api(play_status=204, reason=""):
    calls = []

    def h(req):
        calls.append((req.method, req.url.path))
        if req.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "A", "expires_in": 3600})
        if req.url.path == "/v1/search":
            return httpx.Response(200, json={"tracks": {"items": [
                {"uri": "spotify:track:1", "name": "Lemon", "artists": [{"name": "米津玄師"}]}]}})
        if req.url.path in ("/v1/me/player/play", "/v1/me/player/queue"):
            if play_status == 204:
                return httpx.Response(204)
            return httpx.Response(play_status, json={"error": {"reason": reason}})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(h)), calls


def test_spotify_play_and_queue():
    api = FakeApi({"cooldown_s": 0, "provider": "spotify", "spotify_client_id": "cid",
                   "spotify_refresh_token": "R", "spotify_queue": True})
    c, calls = spotify_api()
    sr.SongRequest(api, c).on_text("点歌 Lemon", "mic")
    assert ("POST", "/v1/me/player/queue") in calls
    assert "Lemon" in api.notes[-1]


def test_spotify_premium_falls_back_to_desktop():
    api = FakeApi({"cooldown_s": 0, "provider": "spotify", "spotify_client_id": "cid",
                   "spotify_refresh_token": "R"})
    c, _ = spotify_api(403, "PREMIUM_REQUIRED")
    sr.SongRequest(api, c).on_text("点歌 Lemon", "mic")
    assert api.opened == ["spotify:track:1"]


def test_spotify_needs_client_id_and_login():
    api = FakeApi({"cooldown_s": 0, "provider": "spotify"})
    c, _ = spotify_api()
    s = sr.SongRequest(api, c)
    s.on_text("点歌 a", "mic")
    assert "Client ID" in api.notes[-1]


def test_pkce_challenge_matches_verifier():
    import base64
    import hashlib
    v, ch = sr_spotify.make_pkce()
    assert 43 <= len(v) <= 128
    assert ch == base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).decode().rstrip("=")


def test_refresh_token_saved():
    api = FakeApi({"provider": "spotify", "spotify_client_id": "c"})
    def h(req):
        return httpx.Response(200, json={"access_token": "A", "refresh_token": "NEW", "expires_in": 60})
    s = sr.SongRequest(api, httpx.Client(transport=httpx.MockTransport(h)))
    s.spotify.exchange_code("code", "ver")
    assert api.config()["spotify_refresh_token"] == "NEW" and api.saved == 1


@pytest.mark.parametrize("provider,host", [("qqmusic", "y.qq.com"), ("qishui", "douyin.com"),
                                            ("sogou", "sogou.com")])
def test_web_search_providers(provider, host):
    api = FakeApi({"cooldown_s": 0, "provider": provider})
    sr.SongRequest(api, netease_client([])).on_text("点歌 晴天 周杰伦", "mic")
    assert host in api.opened[0] and "%E6%99%B4%E5%A4%A9" in api.opened[0]


def _song(i, name):
    return {"id": i, "name": name, "artists": [{"name": "某人"}]}


def test_queue_when_playing_and_next_words(tmp_path):
    api = FakeApi({"cooldown_s": 0}, tmp_path, playing={"song": "旧歌"})
    s = sr.SongRequest(api, netease_client([_song(1, "晴天")]))
    s.on_text("点歌 晴天", "mic")
    assert not api.opened and "第 1 首" in api.notes[-1]
    assert s.board({})["next_song"] == "晴天" and s.board({})["queue_count"] == "1"
    s.on_text("下一首", "mic")                          # 队里有：放队里的
    assert api.opened[-1].startswith("orpheus://") and not s.songs.queue
    s.on_text("下一首", "mic")                          # 队里没有：交给播放器
    assert api.controls == ["next"]
    s.on_text("暂停", "mic")
    assert api.controls[-1] == "pause"
    s._stop.set()


def test_control_words_need_whole_sentence(tmp_path):
    api = FakeApi({"cooldown_s": 0}, tmp_path)
    s = sr.SongRequest(api, netease_client([]))
    s.on_text("我觉得下一首应该放别的", "mic")
    assert api.controls == []
    s._stop.set()


def test_queue_persists_and_finishes(tmp_path):
    import sr_queue
    q = sr_queue.SongQueue(tmp_path / "q.json")
    q.add({"label": "a - b", "title": "a", "artist": "b"})
    assert sr_queue.SongQueue(tmp_path / "q.json").queue[0]["title"] == "a"
    q.play({"label": "x - y", "title": "x", "artist": "y"})
    assert not q.finished({"song": "z"})                   # 刚开始：标题可能还没跟上
    q.started -= 20
    assert q.finished({"song": "z"}) and not q.finished({"song": "x"})
    assert q.finished({"song": "x", "song_seconds": 100, "song_total": "3:00", "song_left": "0:01"})


def test_repeated_prefix_dedup():
    assert parse_request("点歌，点首歌 晴天") == "晴天"
    assert parse_request("点歌 点歌") == "点歌"          # 只剩触发词本身就保留，不当成空


def test_mic_beats_speaker(tmp_path):
    import time
    api = FakeApi({"cooldown_s": 0, "mic_priority_s": "0.3"}, tmp_path)
    s = sr.SongRequest(api, netease_client([_song(1, "晴天")]))
    s.on_text("点歌 晴天", "speaker")
    s.on_text("点歌 晴天", "mic")                       # 麦克风的马上办，扬声器那句被撤掉
    time.sleep(0.6)
    assert len(api.opened) == 1
    s._stop.set()


def test_queue_rows_and_remove(tmp_path):
    api = FakeApi({"cooldown_s": 0, "mic_priority_s": "0"}, tmp_path, playing={"song": "旧歌"})
    s = sr.SongRequest(api, netease_client([_song(1, "晴天")]))
    s.on_text("点歌 晴天", "mic")
    rows = s.queue_rows()
    assert len(rows) == 1 and "晴天" in rows[0]["text"]
    s.queue_remove(rows[0]["id"])
    assert s.queue_rows() == []
    s._stop.set()


def test_paused_song_neither_ends_nor_blocks_new_request(tmp_path):
    import time

    import sr_queue
    q = sr_queue.SongQueue(tmp_path / "q.json")
    q.play({"label": "甲", "title": "甲", "artist": "", "uri": "x"})
    q.started = time.monotonic() - 60
    near_end = {"song": "甲", "song_seconds": 99.0, "song_total": "1:40", "song_left": "0:01"}
    assert q.finished(near_end) is True
    assert q.finished({**near_end, "song_state": "已暂停"}) is False


def test_only_the_chosen_platform_counts():
    api = FakeApi()
    used = []
    api.use_player = lambda *names: used.append(names)
    s = sr.SongRequest(api, netease_client([]))
    s.follow_player()
    api._cfg["netease_open"] = "web"
    s.follow_player({"netease_open": "web"})
    api._cfg["provider"] = "spotify"
    s.follow_player()
    assert used == [("cloudmusic",), ("cloudmusic", *sr.BROWSERS), ("spotify",)]


def test_old_app_without_use_player():
    sr.SongRequest(FakeApi(), netease_client([])).follow_player()
