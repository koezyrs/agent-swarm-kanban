"""Update checks against GitHub Releases and the install guards."""

from __future__ import annotations

import hashlib
import io
import urllib.error

import pytest

from engine import __version__, updater
from engine.server import ServerContext, begin_update


def _release(version: str, payload: bytes = b"setup-bytes", digest: bool = True) -> dict:
    return {
        "tag_name": f"v{version}",
        "html_url": f"https://github.com/{updater.REPO}/releases/tag/v{version}",
        "assets": [
            {"name": "notes.txt", "browser_download_url": "x", "size": 1},
            {
                "name": f"AgentSwarm-Setup-{version}.exe",
                "browser_download_url": f"https://example.invalid/AgentSwarm-Setup-{version}.exe",
                "size": len(payload),
                "digest": f"sha256:{hashlib.sha256(payload).hexdigest()}" if digest else None,
            },
        ],
    }


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def test_versions():
    assert updater.is_newer("0.2.0", "0.1.9")
    assert updater.is_newer("1.0.0", "0.10.3")
    assert not updater.is_newer("0.1.0", "0.1.0")
    assert not updater.is_newer("0.1.0-beta", "0.1.0")


def test_fetch_latest_picks_setup_asset():
    latest = updater.fetch_latest(lambda _url: _release("9.9.9"))
    assert latest["version"] == "9.9.9" and latest["name"] == "AgentSwarm-Setup-9.9.9.exe"
    assert len(latest["sha256"]) == 64


def test_no_release_yet():
    def not_found(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    assert updater.fetch_latest(not_found) is None
    assert updater.fetch_latest(lambda _u: {**_release("9.9.9"), "assets": []}) is None


def test_status_and_install_only_for_installed_copy(monkeypatch):
    up = updater.Updater(lambda _u: _release("9.9.9"))
    monkeypatch.setattr(updater.paths, "is_dev_checkout", lambda: True)
    status = up.check()
    assert status["available"] and status["latest"] == "9.9.9" and not status["can_install"]
    monkeypatch.setattr(updater.paths, "is_dev_checkout", lambda: False)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    assert up.status()["can_install"]


def test_offline_check_keeps_running():
    def offline(_url):
        raise OSError("no network")

    status = updater.Updater(offline).check()
    assert not status["available"] and "Không kiểm tra được" in status["error"]


def test_found_callback_once():
    seen = []
    up = updater.Updater(lambda _u: _release("9.9.9"))
    up.on_found = lambda s: seen.append(s["latest"])
    up.check()
    up.check()
    assert seen == ["9.9.9"]


def test_download_checks_size_and_sha(tmp_path):
    payload = b"real installer"
    up = updater.Updater(lambda _u: _release("9.9.9", payload))
    up.check()
    path = up.download(tmp_path, opener=lambda req, timeout: _Resp(payload))
    assert path.read_bytes() == payload and up.status()["progress"] == 1.0

    with pytest.raises(updater.UpdateError):
        up.download(tmp_path / "bad", opener=lambda req, timeout: _Resp(b"tampered bytes"))
    assert up.status()["state"] == "error"
    assert not list((tmp_path / "bad").glob("*.part"))


def test_nothing_to_download(tmp_path):
    up = updater.Updater(lambda _u: _release(__version__))
    up.check()
    with pytest.raises(updater.UpdateError):
        up.download(tmp_path)


def test_begin_update_guards(monkeypatch, sample_config_dir, tmp_path):
    from engine.db import Database

    ctx = ServerContext(
        db=Database(tmp_path / "db.sqlite"),
        config_dir=sample_config_dir,
        root_dir=tmp_path,
        web_dist=tmp_path,
        gitlab=None,
        orca=None,
        tick_lock=None,
        tailscale_info={},
        tick_status={},
    )
    with pytest.raises(ValueError, match="Không có bản mới"):
        begin_update(ctx)

    ctx.updater = updater.Updater(lambda _u: _release("9.9.9"))
    ctx.updater.check()
    monkeypatch.setattr(updater, "can_self_update", lambda: True)
    with pytest.raises(ValueError, match="app desktop"):
        begin_update(ctx)

    ctx.desktop_quit = lambda: None
    ctx.db.create_build(build_id="B1", project_slug="demo-game")
    with pytest.raises(ValueError, match="build"):
        begin_update(ctx)
