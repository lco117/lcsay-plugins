"""从一句话里认出点歌指令。纯函数，不碰网络。"""

from __future__ import annotations

import re

DEFAULT_PREFIXES = ["点歌", "点首歌", "点一首", "来一首", "来首", "play", "请播放"]
_STRIP = " \t\r\n，。,.！!？?、：:；;～~\"'“”‘’《》「」"
MAX_QUERY = 40


def parse_request(text: str, prefixes: list[str] | None = None) -> str:
    """是点歌就返回歌名/关键词，不是就返回空串。

    指令必须在句首（允许前面有一两个语气词），避免聊天里随口提到"点歌"就被触发。
    """
    t = (text or "").strip().lstrip(_STRIP)
    if not t:
        return ""
    for prefix in sorted(prefixes or DEFAULT_PREFIXES, key=len, reverse=True):
        p = prefix.strip()
        if not p:
            continue
        m = re.match(rf"^(?:[啊哦嗯呃诶欸哎]\s*)?{re.escape(p)}\s*", t, re.IGNORECASE)
        if not m:
            continue
        query = t[m.end():].strip(_STRIP)
        again = True
        while again and query:                   # “点歌，点首歌 晴天”：连着说了几个触发词，都去掉
            again = False
            for other in sorted(prefixes or DEFAULT_PREFIXES, key=len, reverse=True):
                o = other.strip()
                if o and query.lower().startswith(o.lower()):
                    rest = query[len(o):].strip(_STRIP)
                    if rest:
                        query, again = rest, True
                        break
        query = re.sub(r"^(?:一下|一个|一曲|一首|首|个)\s*", "", query).strip(_STRIP)
        query = re.sub(r"(?:吧|谢谢|谢了|好吗|可以吗)$", "", query).strip(_STRIP)
        if 1 <= len(query) <= MAX_QUERY:
            return query
        return ""
    return ""
