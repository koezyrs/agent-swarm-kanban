"""Desktop app helpers that need no window: one instance per home, ports, autostart command."""

from __future__ import annotations

import socket
from pathlib import Path

from engine import desktop, paths
from engine.server import start_server
from tests.conftest import write_sample_config
from tests.test_server_api import _req


def _server(tmp_path: Path, port: int):
    return start_server(
        port=port,
        db_path=tmp_path / "data" / paths.DB_NAME,
        config_dir=write_sample_config(tmp_path / "config"),
        web_dist=tmp_path / "dist",
        enable_poller=False,
        background=True,
    )


def test_pick_port_skips_busy(monkeypatch):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        first = busy.getsockname()[1]
        assert desktop.pick_port(first) != first


def test_finds_server_for_same_home_only(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    port = desktop.pick_port(18787)
    running = _server(tmp_path, port)
    try:
        found = desktop.find_running(tmp_path, port)
        assert found is not None and found[0] == port and found[1]["desktop"] is False
        assert desktop.find_running(tmp_path / "other", port) is None
    finally:
        running.stop()


def test_show_hook_is_called(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    port = desktop.pick_port(18797)
    running = _server(tmp_path, port)
    shown: list[bool] = []
    running.ctx.desktop_show = lambda: shown.append(True)
    try:
        rc, health = _req(f"http://127.0.0.1:{port}", "GET", "/api/health")
        assert rc == 200 and health["desktop"] is True and health["app"] == "agent-swarm"
        desktop._ask_to_show(port)
        assert shown == [True]
    finally:
        running.stop()


def test_lock_is_cleared_only_by_its_owner(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    desktop._write_lock(1234)
    desktop._clear_lock()
    assert not desktop._lock_path().exists()
    desktop._lock_path().write_text('{"port": 1, "pid": -1}', encoding="utf-8")
    desktop._clear_lock()
    assert desktop._lock_path().exists()


def test_launch_command(monkeypatch):
    monkeypatch.delenv("AGENT_SWARM_LAUNCH_CMD", raising=False)
    assert desktop.launch_command().endswith("-m engine.desktop --minimized")
    monkeypatch.setenv("AGENT_SWARM_LAUNCH_CMD", '"C:/App/AgentSwarm.exe"')
    assert desktop.launch_command() == '"C:/App/AgentSwarm.exe" --minimized'


def test_installer_matches_desktop_app():
    """The installer and the app must agree on the mutex, the Run value and the taskbar id."""
    iss = (paths.APP_DIR / "installer" / "AgentSwarm.iss").read_text(encoding="utf-8-sig")
    assert f"AppMutex={desktop.MUTEX_NAME}" in iss
    assert f'ValueName: "{desktop.AUTOSTART_VALUE}"' in iss
    assert f"'{desktop.AUTOSTART_VALUE}'" in iss  # removed again on uninstall
    assert f'AppUserModelID: "{desktop.APP_USER_MODEL_ID}"' in iss
    assert (paths.APP_DIR / desktop.WINDOW_ICON).exists()
