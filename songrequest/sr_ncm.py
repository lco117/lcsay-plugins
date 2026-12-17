"""网易云播放同步：给网易云装上 BetterNCM + InfLink-rs，让它向 Windows 系统媒体控件报真实进度。

网易云桌面版自己不向系统报告播放状态与进度。社区的 InfLink-rs（GPL-3.0，BetterNCM 插件）
能补上这一块。这里只负责「下载（加速线路优先）→ 校验固定的 sha256 → 复制到网易云目录」，
LCSAY 本体不带这些文件；不想用就不点按钮，或点「卸载」还原。点歌选网易云时必须先配置好这一步。

装的内容只有两处：网易云目录下的 msimg32.dll（BetterNCM，网易云启动时加载它）和
C:\\betterncm\\plugins\\InfLink-rs.plugin。写网易云目录要管理员权限，点按钮时会弹一次 UAC。
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import threading
from pathlib import Path

BETTERNCM_SHA = "a7c77af418d7940e63faa58ea036fba1f4baad497947109ea52ed78c8e86608f"
# 下载项：地址、固定的大小与 sha256，以及下载时给用户看的来源说明（含源码仓库）。
BETTERNCM = {
    "name": "BetterNCM 1.3.4", "file": "BetterNCMII.dll", "sha": BETTERNCM_SHA, "size": 1204224,
    "url": "https://github.com/std-microblock/BetterNCM/releases/download/1.3.4/BetterNCMII.dll",
    "note": "来源：github.com/std-microblock/BetterNCM（BetterNCM 项目）",
}
INFLINK = {
    "name": "InfLink-rs 3.4.0", "file": "InfLink-rs.plugin", "size": 1637976,
    "sha": "7d0b7b863b072a99b88eb614c788099315e690920889aaca22685d3663661468",
    "url": "https://github.com/apoint123/inflink-rs/releases/download/v3.4.0/InfLink-rs.plugin",
    "note": "来源：github.com/apoint123/inflink-rs（GPL-3.0，源码在这个仓库）",
}
TESTED = "3.1.20 ~ 3.1.41"                        # InfLink-rs 官方测过的网易云版本
DEFAULT_DIR = Path(r"C:\Program Files\NetEase\CloudMusic")
PLUGIN_DIR = Path(r"C:\betterncm\plugins")
NO_WINDOW = 0x08000000

# 以管理员运行的脚本：只做复制 / 删除，且只动这三个固定位置；别人放的 msimg32.dll 不覆盖也不删。
APPLY_PS1 = r'''
param([string]$Action, [string]$Dir, [string]$Src, [string]$Sha, [string]$Log)
$ErrorActionPreference = 'Stop'
try {
  if (-not (Test-Path (Join-Path $Dir 'cloudmusic.exe'))) { throw 'not a CloudMusic folder' }
  $dll = Join-Path $Dir 'msimg32.dll'
  $mine = (Test-Path $dll) -and ((Get-FileHash $dll -Algorithm SHA256).Hash.ToLower() -eq $Sha)
  if ($Action -eq 'install') {
    if ((Test-Path $dll) -and -not $mine) { throw 'foreign msimg32.dll exists' }
    Copy-Item (Join-Path $Src 'BetterNCMII.dll') $dll -Force
    New-Item -ItemType Directory -Force 'C:\betterncm\plugins' | Out-Null
    Copy-Item (Join-Path $Src 'InfLink-rs.plugin') 'C:\betterncm\plugins\InfLink-rs.plugin' -Force
  } elseif ($Action -eq 'uninstall') {
    if ($mine) { Remove-Item $dll -Force }
    Remove-Item 'C:\betterncm\plugins\InfLink-rs.plugin' -Force -ErrorAction SilentlyContinue
  } else { throw 'bad action' }
  'OK' | Out-File $Log -Encoding ascii
} catch { ('FAIL ' + $_.Exception.Message) | Out-File $Log -Encoding ascii }
'''


def _run(cmd: list[str], timeout: float = 20) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout,
                             creationflags=NO_WINDOW if sys.platform == "win32" else 0)
        return out.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def running_exe() -> Path | None:
    """正在运行的网易云主程序路径；没开返回 None。"""
    text = _run(["powershell", "-NoProfile", "-Command",
                 "(Get-Process cloudmusic -ErrorAction SilentlyContinue | "
                 "Select-Object -First 1).Path"])
    return Path(text) if text else None


_known: dict = {}                                  # 上次查到的网易云目录
_state_cache: dict = {}                            # msimg32.dll 的哈希，按文件时间缓存


def find_dir() -> Path | None:
    """网易云装在哪。会起子进程（约 1 秒），只能在后台线程里用。"""
    exe = running_exe()
    if exe and exe.is_file():
        _known["dir"] = exe.parent
        return exe.parent
    return quick_dir()


def quick_dir() -> Path | None:
    """不起子进程的版本，界面线程里用：默认目录，或后台线程上次查到的目录。"""
    if (DEFAULT_DIR / "cloudmusic.exe").is_file():
        return DEFAULT_DIR
    known = _known.get("dir")
    return known if known and (known / "cloudmusic.exe").is_file() else None


def version_of(folder: Path) -> str:
    return _run(["powershell", "-NoProfile", "-Command",
                 f"(Get-Item -LiteralPath '{folder / 'cloudmusic.exe'}').VersionInfo.ProductVersion"])


def tested_version(version: str) -> bool:
    try:
        a, b, c = (int(x) for x in version.split(".")[:3])
    except ValueError:
        return False
    return a == 3 and b == 1 and 20 <= c <= 41


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dll_state(folder: Path | None) -> str:
    """none 没有 / ours 是本插件装的那个 / other 别人放的（不碰）。哈希按文件时间缓存。"""
    dll = folder / "msimg32.dll" if folder else None
    if dll is None or not dll.is_file():
        return "none"
    try:
        stat = dll.stat()
    except OSError:
        return "none"
    key = (str(dll), stat.st_mtime_ns, stat.st_size)
    if _state_cache.get("dll_key") != key:
        _state_cache["dll_key"] = key
        _state_cache["dll_ours"] = sha256(dll) == BETTERNCM_SHA
    return "ours" if _state_cache["dll_ours"] else "other"


def plugin_present() -> bool:
    return (PLUGIN_DIR / "InfLink-rs.plugin").is_file()


def has_media_session() -> bool:
    """系统媒体控件里现在有没有网易云的会话。"""
    try:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager,
        )
        sessions = Manager.request_async().get().get_sessions()
        return any("cloudmusic" in (s.source_app_user_model_id or "").lower() for s in sessions)
    except Exception:  # noqa: BLE001
        return False


def fetch(api, item: dict, dest: Path) -> None:
    """用主程序的下载接口（加速线路优先、官方直连垫底；大小和 sha256 对不上不落盘）。"""
    def progress(done: int, total: int) -> None:
        pct = int(done * 100 / total) if total else 0
        api.report(f"正在下载 {item['name']} {pct}%\n{item['note']}")

    api.report(f"正在下载 {item['name']}…\n{item['note']}")
    api.download(item["url"], dest, size=item["size"], sha256=item["sha"], progress=progress)


def elevated(action: str, folder: Path, src: Path, work: Path) -> str:
    """弹 UAC，以管理员运行 APPLY_PS1。返回空 = 成功，否则是失败原因。"""
    script, log = work / "_apply.ps1", work / "_apply.log"
    for p in (folder, src, work):
        if "'" in str(p) or '"' in str(p):
            return "路径里有引号，没法安全地传给管理员脚本"
    script.write_text(APPLY_PS1, encoding="utf-8")
    log.unlink(missing_ok=True)
    args = ",".join(f"'{a}'" for a in (
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", f'"{script}"',
        "-Action", action, "-Dir", f'"{folder}"', "-Src", f'"{src}"',
        "-Sha", BETTERNCM_SHA, "-Log", f'"{log}"'))
    _run(["powershell", "-NoProfile", "-Command",
          f"Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList {args}"],
         timeout=180)
    if not log.is_file():
        return "没有获得管理员授权（或被拦截），没有改动任何东西"
    text = log.read_text(encoding="ascii", errors="replace").strip()
    return "" if text == "OK" else text.removeprefix("FAIL ").strip() or "未知错误"


def configured() -> bool:
    """BetterNCM（本插件装的那个）和 InfLink-rs 都在。只看文件，不起子进程，界面线程里可以调。"""
    if not plugin_present():
        return False
    folder = quick_dir()
    return dll_state(folder) == "ours" if folder else False


class NcmLink:
    def __init__(self, api, cfg) -> None:
        self.api = api
        self.cfg = cfg                                # 插件当前的配置（字典）
        self._lock = threading.Lock()

    def active(self) -> bool:
        return str(self.cfg().get("provider") or "netease") == "netease"

    def ready(self) -> bool:
        """选网易云时：配置好了才算；选别的平台不需要这一步。"""
        return not self.active() or configured()

    # ---- 检测（给状态条用的短句，整条状态要放进一行）----
    def status_rows(self) -> list[dict]:
        if sys.platform != "win32":
            return [{"name": "系统", "state": "bad", "text": "只支持 Windows"}]
        folder = find_dir()
        if folder is None:
            return [{"name": "客户端", "state": "bad", "text": "没找到"}]
        version = version_of(folder)
        fine = tested_version(version)
        short = ".".join(version.split(".")[:3]) or "?"
        rows = [{"name": "客户端", "state": "ok" if fine else "warn",
                 "text": short + ("" if fine else "（未测）")}]
        dll, have = dll_state(folder), plugin_present()
        if dll == "other":
            rows.append({"name": "播放同步", "state": "bad", "text": "有别的 msimg32.dll"})
        else:
            done = dll == "ours" and have
            rows.append({"name": "播放同步", "state": "ok" if done else "bad",
                         "text": "已配置" if done else "未配置"})
        live = has_media_session()
        rows.append({"name": "媒体会话", "state": "ok" if live else "warn",
                     "text": "正常" if live else "没有"})
        return rows

    # ---- 操作按钮 ----
    def actions(self) -> list[dict]:
        if not self.active():
            return []
        folder = quick_dir()                          # 界面线程调用：别起子进程
        if folder is None:
            return []
        done = dll_state(folder) == "ours" and plugin_present()
        out = []
        if not done:
            out.append({
                "id": "install", "label": "一键配置",
                "text": "选网易云点歌，要先配置“播放同步”：网易云自己不向系统报告歌名和进度，"
                        "需要装两个第三方小插件（BetterNCM 与 InfLink-rs）。固定版本、校验 sha256，"
                        "需要管理员授权，并要重启网易云。配好后才有下面的点歌设置。",
                "confirm": "这会给网易云装两个第三方插件（BetterNCM 与 InfLink-rs），需要管理员授权，"
                          "并且要先关闭网易云、装完再打开。网易云升级后它们可能失效，"
                          "随时可以在这里卸载。\n\n怎么关闭网易云？",
                "choices": [["auto", "帮我关闭并重新打开"], ["manual", "我已经自己关了"]]})
        if dll_state(folder) == "ours" or plugin_present():
            out.append({
                "id": "uninstall", "label": "卸载",
                "text": "播放同步已配置。要还原的话，删掉装的两个文件，网易云恢复原样。",
                "confirm": "卸载需要先关闭网易云，并要管理员授权。\n\n怎么关闭网易云？",
                "choices": [["auto", "帮我关闭并重新打开"], ["manual", "我已经自己关了"]]})
        return out
    def run(self, action: str, choice: str) -> str:
        if not self._lock.acquire(blocking=False):
            return "上一个操作还没完成"
        try:
            return self._run_locked(action, choice)
        finally:
            self._lock.release()

    def _run_locked(self, action: str, choice: str) -> str:
        if action not in ("install", "uninstall"):
            return ""
        folder = find_dir()
        if folder is None:
            return "没找到网易云音乐客户端"
        closed_by_us = False
        if running_exe() is not None:
            if choice != "auto":
                return "网易云还开着，请先关掉它（托盘里的也要退出），再点一次"
            subprocess.run(["taskkill", "/F", "/IM", "cloudmusic.exe"], capture_output=True,
                           creationflags=NO_WINDOW)
            closed_by_us = True
            for _ in range(10):
                if running_exe() is None:
                    break
                threading.Event().wait(0.5)
            else:
                return "没能关掉网易云，请自己关掉再试"
        src = Path(self.api.data_dir) / "_download"
        src.mkdir(parents=True, exist_ok=True)
        try:
            if action == "install":
                for item in (BETTERNCM, INFLINK):
                    fetch(self.api, item, src / item["file"])
        except Exception as exc:  # noqa: BLE001 — 下载、校验、取消都是同一种处理：报给用户
            self._reopen(folder, closed_by_us)
            return f"下载失败：{exc}"
        problem = elevated(action, folder, src, Path(self.api.data_dir))
        self._reopen(folder, closed_by_us)
        if problem:
            return f"没有完成：{problem}"
        tail = "网易云已重新打开。" if closed_by_us else "请重新打开网易云。"
        if action == "install":
            return f"已安装。{tail}放一首歌，看板的进度就是网易云自己报的了。"
        return f"已卸载。{tail}"

    @staticmethod
    def _reopen(folder: Path, closed_by_us: bool) -> None:
        if closed_by_us:
            try:
                subprocess.Popen([str(folder / "cloudmusic.exe")], cwd=str(folder))
            except OSError:
                pass

