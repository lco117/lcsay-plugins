"""网易云播放同步：给网易云装上 BetterNCM + InfLink-rs，让它向 Windows 系统媒体控件报真实进度。

网易云桌面版自己不向系统报告播放状态与进度。社区的 InfLink-rs（GPL-3.0，BetterNCM 插件）
能补上这一块。本插件只负责「按官方发布页下载 → 校验固定的 sha256 → 复制到网易云目录」，
LCSAY 本体不带这些文件，也不依赖它们；不想用就不点按钮，或点「卸载」还原。

装的内容只有两处：网易云目录下的 msimg32.dll（BetterNCM，网易云启动时加载它）和
C:\\betterncm\\plugins\\InfLink-rs.plugin。写网易云目录要管理员权限，点按钮时会弹一次 UAC。
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import threading
from pathlib import Path

import httpx

BETTERNCM_URL = "https://github.com/std-microblock/BetterNCM/releases/download/1.3.4/BetterNCMII.dll"
BETTERNCM_SHA = "a7c77af418d7940e63faa58ea036fba1f4baad497947109ea52ed78c8e86608f"
INFLINK_URL = "https://github.com/apoint123/inflink-rs/releases/download/v3.4.0/InfLink-rs.plugin"
INFLINK_SHA = "7d0b7b863b072a99b88eb614c788099315e690920889aaca22685d3663661468"
TESTED = "3.1.20 ~ 3.1.41"                        # InfLink-rs 官方测过的网易云版本
DEFAULT_DIR = Path(r"C:\Program Files\NetEase\CloudMusic")
PLUGIN_DIR = Path(r"C:\betterncm\plugins")
MAX_BYTES = 8 * 1024 * 1024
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


def find_dir() -> Path | None:
    exe = running_exe()
    if exe and exe.is_file():
        return exe.parent
    return DEFAULT_DIR if (DEFAULT_DIR / "cloudmusic.exe").is_file() else None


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
    """none 没有 / ours 是本插件装的那个 / other 别人放的（不碰）。"""
    dll = folder / "msimg32.dll" if folder else None
    if dll is None or not dll.is_file():
        return "none"
    return "ours" if sha256(dll) == BETTERNCM_SHA else "other"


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


def download(url: str, want_sha: str, dest: Path, client: httpx.Client | None = None) -> None:
    """只收 https，限大小，校验固定的 sha256；不对就删掉并报错。"""
    if not url.startswith("https://"):
        raise ValueError("只能从 https 下载")
    own = client is None
    client = client or httpx.Client(follow_redirects=True, timeout=60)
    try:
        data = bytearray()
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_bytes():
                data += chunk
                if len(data) > MAX_BYTES:
                    raise ValueError("文件比预期大，已放弃")
    finally:
        if own:
            client.close()
    if hashlib.sha256(data).hexdigest() != want_sha:
        raise ValueError("下载的文件校验不通过（和官方发布的不一致），已放弃")
    dest.write_bytes(bytes(data))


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


class NcmLink:
    def __init__(self, api) -> None:
        self.api = api
        self._lock = threading.Lock()

    # ---- 检测 ----
    def status(self) -> list[dict]:
        if sys.platform != "win32":
            return [{"name": "系统", "state": "bad", "text": "只支持 Windows"}]
        folder = find_dir()
        if folder is None:
            return [{"name": "网易云", "state": "bad", "text": "没找到网易云音乐客户端"}]
        version = version_of(folder)
        rows = [{"name": "网易云", "state": "ok" if tested_version(version) else "warn",
                 "text": f"{version or '版本未知'}" + ("" if tested_version(version)
                                                 else f"（官方只测过 {TESTED}，更新的版本不保证）")}]
        dll = dll_state(folder)
        rows.append({"name": "BetterNCM", "state": {"ours": "ok", "none": "warn", "other": "bad"}[dll],
                     "text": {"ours": "已安装", "none": "未安装",
                              "other": "目录里已有别的 msimg32.dll，本插件不会覆盖"}[dll]})
        have = plugin_present()
        rows.append({"name": "InfLink-rs", "state": "ok" if have else "warn",
                     "text": "已安装" if have else "未安装"})
        live = has_media_session()
        rows.append({"name": "媒体会话", "state": "ok" if live else "warn",
                     "text": "网易云正在向系统报告播放信息" if live
                     else "系统里还没有网易云的会话（安装后重启网易云，放一首歌）"})
        return rows

    # ---- 操作按钮 ----
    def actions(self) -> list[dict]:
        folder = find_dir()
        if folder is None:
            return []
        done = dll_state(folder) == "ours" and plugin_present()
        out = []
        if not done:
            out.append({
                "id": "install", "label": "一键配置",
                "text": "从官方发布页下载 BetterNCM 与 InfLink-rs（固定版本、校验 sha256），"
                        "装进网易云。需要管理员授权，并重启网易云。",
                "confirm": "这会给网易云装两个第三方插件（BetterNCM 与 InfLink-rs），需要管理员授权，"
                          "并且要先关闭网易云、装完再打开。网易云升级后它们可能失效，"
                          "随时可以在这里卸载。\n\n怎么关闭网易云？",
                "choices": [["auto", "帮我关闭并重新打开"], ["manual", "我已经自己关了"]]})
        if dll_state(folder) == "ours" or plugin_present():
            out.append({
                "id": "uninstall", "label": "卸载",
                "text": "删掉上面装的两个文件，网易云恢复原样。",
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
                download(BETTERNCM_URL, BETTERNCM_SHA, src / "BetterNCMII.dll")
                download(INFLINK_URL, INFLINK_SHA, src / "InfLink-rs.plugin")
        except (httpx.HTTPError, ValueError, OSError) as exc:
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


_instance: NcmLink | None = None


def register(api) -> None:
    global _instance
    _instance = NcmLink(api)
    api.on_status(_instance.status)
    api.on_actions("一键配置", _instance.actions, _instance.run)


def unregister() -> None:
    global _instance
    _instance = None
