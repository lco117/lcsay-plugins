"""把 songrequest 等插件复制到 LCSAY 的数据目录。用法：python install.py <数据目录> [插件名...]

数据目录就是 LCSAY 里「通用与关于」页写的那个（含 config.json 的那个文件夹）。
装完在 LCSAY 的「插件」页打开开关即可。
"""
import shutil
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
if len(sys.argv) < 2:
    sys.exit(__doc__)
target = Path(sys.argv[1]) / "plugins"
names = sys.argv[2:] or [p.name for p in here.iterdir() if (p / "plugin.json").is_file()]
for name in names:
    src = here / name
    if not (src / "plugin.json").is_file():
        sys.exit(f"没有这个插件：{name}")
    dst = target / name
    keep = dst / "config.json"
    saved = keep.read_bytes() if keep.is_file() else None
    shutil.copytree(src, dst, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("tests", "__pycache__", "config.json"))
    if saved is not None:
        keep.write_bytes(saved)
    print("已安装", dst)
