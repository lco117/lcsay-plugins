"""没有公开搜索接口的平台：直接在浏览器里打开它的搜索页，由人点一下播放。

QQ 音乐的搜索接口会拦脚本（返回空列表），汽水音乐没有公开接口，搜狗音乐已经不再运营；
这些平台做不到「听到就自动播」，所以只做「帮你把搜索页打开」。地址可以在配置里改。
"""

from __future__ import annotations

import urllib.parse

PROVIDERS = {
    "qqmusic": ("QQ 音乐", "https://y.qq.com/n/ryqq/search?w={q}&t=song"),
    "qishui": ("汽水音乐", "https://music.douyin.com/search?keyword={q}"),
    "sogou": ("搜狗", "https://www.sogou.com/web?query={q}%20%E8%AF%95%E5%90%AC"),
}


def search_url(provider: str, query: str, overrides: dict | None = None) -> str:
    template = (overrides or {}).get(provider) or PROVIDERS[provider][1]
    return template.replace("{q}", urllib.parse.quote(query))
