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
    def __init__(self, cfg=None):
        self._cfg = cfg or {}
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


def netease_client(songs):
    def h(req):
        assert req.url.host == "music.163.com"
        return httpx.Response(200, json={"result": {"songs": songs}})
    return httpx.Client(transport=httpx.MockTransport(h))


def test_netease_play():
    api = FakeApi({"cooldown_s": 0})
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


def test_status_rows_report_connection_and_client(monkeypatch):
    api = FakeApi({})
    s = sr.SongRequest(api, netease_client([]))
    monkeypatch.setattr(sr_netease, "client_installed", lambda: False)
    rows = {r["name"]: r for r in s.status()}
    assert rows["网易云搜索"]["state"] == "ok" and "ms" in rows["网易云搜索"]["text"]
    assert rows["网易云客户端"]["state"] == "warn"
    monkeypatch.setattr(sr_netease, "client_installed", lambda: True)
    assert {r["name"]: r for r in s.status()}["网易云客户端"]["state"] == "ok"

    def boom(req):
        raise httpx.ConnectError("down")
    bad = sr.SongRequest(FakeApi({}), httpx.Client(transport=httpx.MockTransport(boom)))
    assert {r["name"]: r for r in bad.status()}["网易云搜索"]["state"] == "bad"
    sp = sr.SongRequest(FakeApi({"provider": "spotify"}), netease_client([]))
    assert sp.status()[0]["state"] == "bad"                # 没填 Client ID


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
