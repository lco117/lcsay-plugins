"""点歌队列与历史：纯数据，存在插件目录的 queue.json 里（重启还在）。"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

HISTORY_MAX = 200
QUEUE_MAX = 50


class SongQueue:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.queue: list[dict] = []        # 等着放的
        self.history: list[dict] = []      # 放过（或点过）的，新的在最后
        self.current: dict | None = None   # 我们放的、正在放的那首
        self.started = 0.0
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            self.queue = [x for x in data.get("queue", []) if isinstance(x, dict)][:QUEUE_MAX]
            self.history = [x for x in data.get("history", []) if isinstance(x, dict)][-HISTORY_MAX:]

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"queue": self.queue, "history": self.history},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def add(self, entry: dict) -> int:
        """排到队尾，返回它排第几（从 1 数）；队满返回 0。"""
        if len(self.queue) >= QUEUE_MAX:
            return 0
        entry.setdefault("id", uuid.uuid4().hex[:8])
        self.queue.append(entry)
        self.save()
        return len(self.queue)

    def take_next(self) -> dict | None:
        if not self.queue:
            return None
        entry = self.queue.pop(0)
        self.save()
        return entry

    def remove(self, index: int) -> dict | None:
        """删第 index 首（从 1 数）。"""
        if not 1 <= index <= len(self.queue):
            return None
        entry = self.queue.pop(index - 1)
        self.save()
        return entry

    def remove_id(self, row_id: str) -> bool:
        """按 id 删（插件页上点删除）；没有 id 的老数据用它的序号（从 0 数）。"""
        for index, entry in enumerate(self.queue):
            if str(entry.get("id") or index) == row_id:
                del self.queue[index]
                self.save()
                return True
        return False

    def clear(self) -> int:
        count = len(self.queue)
        self.queue = []
        self.save()
        return count

    def play(self, entry: dict) -> None:
        """记下这首开始放了。"""
        self.current, self.started = entry, time.monotonic()
        self.history = (self.history + [{**entry, "at": time.strftime("%m-%d %H:%M")}])[-HISTORY_MAX:]
        self.save()

    def finished(self, playing: dict, grace_s: float = 8.0) -> bool:
        """我们放的这首放完了吗：播放器报的剩余时间快没了，或者换成了别的歌。
        刚开始放的一小段不算（播放器标题还没跟上）。"""
        if self.current is None or time.monotonic() - self.started < grace_s:
            return False
        if playing.get("song_state") == "已暂停":
            return False                                # 暂停着不算放完，也不自动接下一首
        left = playing.get("song_seconds") is not None and playing.get("song_total")
        if left and _seconds(str(playing.get("song_left") or "")) <= 1.5:
            return True
        title = str(playing.get("song") or "").strip().lower()
        mine = str(self.current.get("title") or "").strip().lower()
        return bool(title) and bool(mine) and title != mine and mine not in title


def _seconds(text: str) -> float:
    try:
        parts = [int(x) for x in text.split(":")]
    except ValueError:
        return 1e9
    total = 0
    for part in parts:
        total = total * 60 + part
    return float(total)
