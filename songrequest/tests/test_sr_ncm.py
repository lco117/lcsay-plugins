import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sr_ncm as nl  # noqa: E402


def test_pins_are_sha256_hex():
    for item in (nl.BETTERNCM, nl.INFLINK):
        assert len(item["sha"]) == 64 and int(item["sha"], 16) >= 0
        assert item["url"].startswith("https://github.com/") and item["size"] > 0
    assert "inflink-rs" in nl.INFLINK["note"] and "GPL-3.0" in nl.INFLINK["note"]


@pytest.mark.parametrize("v,want", [("3.1.41.205564", True), ("3.1.20.1", True),
                                    ("3.1.45.205680", False), ("2.10.13.1", False), ("", False)])
def test_tested_version(v, want):
    assert nl.tested_version(v) is want


class FakeApi:
    def __init__(self, tmp_path, fail=False):
        self.data_dir = tmp_path
        self.said: list[str] = []
        self.got: list[dict] = []
        self.fail = fail

    def report(self, text):
        self.said.append(text)

    def download(self, url, dest, *, size, sha256, progress=None, cancel=None):
        if self.fail:
            raise OSError("线路都不通")
        self.got.append({"url": url, "size": size, "sha": sha256})
        progress(size // 2, size)
        return dest


def test_fetch_uses_host_download_and_shows_source(tmp_path):
    api = FakeApi(tmp_path)
    nl.fetch(api, nl.INFLINK, tmp_path / "x")
    assert api.got == [{"url": nl.INFLINK["url"], "size": nl.INFLINK["size"],
                        "sha": nl.INFLINK["sha"]}]
    assert any("50%" in s for s in api.said)
    assert all("github.com/apoint123/inflink-rs" in s for s in api.said)


def test_download_failure_is_reported_and_nothing_elevated(tmp_path, monkeypatch):
    api = FakeApi(tmp_path, fail=True)
    link = nl.NcmLink(api, lambda: {})
    monkeypatch.setattr(nl, "find_dir", lambda: tmp_path)
    monkeypatch.setattr(nl, "running_exe", lambda: None)
    monkeypatch.setattr(nl, "elevated", lambda *a: pytest.fail("不该弹管理员授权"))
    assert "下载失败" in link.run("install", "manual")


def test_dll_state(tmp_path):
    assert nl.dll_state(None) == "none"
    assert nl.dll_state(tmp_path) == "none"
    (tmp_path / "msimg32.dll").write_bytes(b"someone else")
    assert nl.dll_state(tmp_path) == "other"


def test_apply_script_only_touches_fixed_places():
    s = nl.APPLY_PS1
    assert "foreign msimg32.dll exists" in s
    assert s.count("Remove-Item") == 2 and "-Recurse" not in s


def test_manual_choice_refuses_while_running(tmp_path, monkeypatch):
    class Api:
        data_dir = tmp_path
    link = nl.NcmLink(Api(), lambda: {})
    monkeypatch.setattr(nl, "find_dir", lambda: tmp_path)
    monkeypatch.setattr(nl, "running_exe", lambda: tmp_path / "cloudmusic.exe")
    assert "还开着" in link.run("install", "manual")
