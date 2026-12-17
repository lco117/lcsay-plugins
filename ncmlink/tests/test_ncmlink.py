import hashlib
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as nl  # noqa: E402


def test_pins_are_sha256_hex():
    for pin in (nl.BETTERNCM_SHA, nl.INFLINK_SHA):
        assert len(pin) == 64 and int(pin, 16) >= 0
    assert nl.BETTERNCM_URL.startswith("https://github.com/")
    assert nl.INFLINK_URL.startswith("https://github.com/")


@pytest.mark.parametrize("v,want", [("3.1.41.205564", True), ("3.1.20.1", True),
                                    ("3.1.45.205680", False), ("2.10.13.1", False), ("", False)])
def test_tested_version(v, want):
    assert nl.tested_version(v) is want


def _client(body: bytes) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)))


def test_download_checks_hash(tmp_path):
    body = b"hello"
    good = hashlib.sha256(body).hexdigest()
    nl.download("https://x/y", good, tmp_path / "a", _client(body))
    assert (tmp_path / "a").read_bytes() == body
    with pytest.raises(ValueError):
        nl.download("https://x/y", "0" * 64, tmp_path / "b", _client(body))
    assert not (tmp_path / "b").exists()
    with pytest.raises(ValueError):
        nl.download("http://x/y", good, tmp_path / "c", _client(body))


def test_download_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(nl, "MAX_BYTES", 4)
    with pytest.raises(ValueError):
        nl.download("https://x/y", "0" * 64, tmp_path / "a", _client(b"123456789"))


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
    link = nl.NcmLink(Api())
    monkeypatch.setattr(nl, "find_dir", lambda: tmp_path)
    monkeypatch.setattr(nl, "running_exe", lambda: tmp_path / "cloudmusic.exe")
    assert "还开着" in link.run("install", "manual")
