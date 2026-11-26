"""Agent Swarm desktop app: a window and a tray icon around the local server.

`python -m engine.desktop` (or the installed shortcut) starts the server in the
background, opens the web app in its own window (pywebview, Edge WebView2) and
puts an icon in the Windows tray. Closing the window only hides it: agents keep
running until "Thoát" in the tray menu. A second launch shows the open window
instead of starting another server.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from engine import paths

APP_NAME = "Agent Swarm"
FIRST_PORT = 8787
PORT_TRIES = 10
LOCK_FILE = "desktop.json"
AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE = "AgentSwarm"
ICON_FILES = ("web/dist/icon-192.png", "web/public/icon-192.png")
WINDOW_ICON = "assets/agent-swarm.ico"
# The installer checks this mutex to ask the person to quit the app before an update.
MUTEX_NAME = "AgentSwarmDesktop"
APP_USER_MODEL_ID = "AgentSwarm.Desktop"


# ---------------------------------------------------------------- one instance


def _lock_path() -> Path:
    return paths.data_dir() / LOCK_FILE


def _health(port: int, timeout: float = 1.5) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _same_home(health: dict[str, Any] | None, home: Path) -> bool:
    if not health or health.get("app") != "agent-swarm" or not health.get("home"):
        return False
    try:
        return Path(str(health["home"])).resolve() == home.resolve()
    except OSError:
        return False


def find_running(home: Path, first_port: int = FIRST_PORT) -> tuple[int, dict[str, Any]] | None:
    """An Agent Swarm already serving this home dir (desktop app or `serve`): (port, health).

    Two servers on one database would both dispatch tasks, so the desktop app must
    never start a second one."""
    ports: list[int] = []
    try:
        ports.append(int(json.loads(_lock_path().read_text(encoding="utf-8"))["port"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    ports.extend(p for p in range(first_port, first_port + PORT_TRIES) if p not in ports)
    for port in ports:
        if _port_free(port):
            continue
        health = _health(port)
        if _same_home(health, home):
            return port, health or {}
    return None


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def pick_port(first: int = FIRST_PORT) -> int:
    for port in range(first, first + PORT_TRIES):
        if _port_free(port):
            return port
    raise RuntimeError(f"No free port between {first} and {first + PORT_TRIES - 1}")


def _write_lock(port: int) -> None:
    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")


def _clear_lock() -> None:
    try:
        data = json.loads(_lock_path().read_text(encoding="utf-8"))
        if data.get("pid") == os.getpid():
            _lock_path().unlink()
    except (OSError, ValueError):
        pass


def _ask_to_show(port: int) -> None:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/desktop/show", data=b"{}", method="POST")
    try:
        urllib.request.urlopen(req, timeout=3).close()
    except OSError:
        webbrowser.open(f"http://127.0.0.1:{port}/")


# ------------------------------------------------------------ start with Windows


def launch_command() -> str:
    """The command that starts the desktop app hidden (for the Windows Run key)."""
    override = os.environ.get("AGENT_SWARM_LAUNCH_CMD", "").strip()
    if override:
        return f"{override} --minimized"
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    runner = pythonw if pythonw.exists() else exe
    return f'"{runner}" -m engine.desktop --minimized'


def autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
            winreg.QueryValueEx(key, AUTOSTART_VALUE)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    if sys.platform != "win32":
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, AUTOSTART_VALUE, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE)
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------------- the app


def _icon_image() -> Any:
    from PIL import Image

    for rel in (*ICON_FILES, WINDOW_ICON):
        path = paths.APP_DIR / rel
        if path.exists():
            return Image.open(path)
    return Image.new("RGBA", (64, 64), (79, 70, 229, 255))


def _windows_identity() -> Any:
    """Own taskbar identity (not python's) and the installer's mutex. Returns the mutex handle."""
    if sys.platform != "win32":
        return None
    import ctypes

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass
    try:
        return ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
    except (AttributeError, OSError):
        return None


def _set_window_icon(title: str) -> None:
    """pywebview's WinForms window uses pythonw's icon; swap in the app icon."""
    if sys.platform != "win32":
        return
    import ctypes

    icon_path = paths.APP_DIR / WINDOW_ICON
    if not icon_path.exists():
        return
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return
    lr_loadfromfile, image_icon, wm_seticon = 0x10, 1, 0x80
    for kind, size in ((0, 16), (1, 32)):  # ICON_SMALL, ICON_BIG
        handle = user32.LoadImageW(None, str(icon_path), image_icon, size, size, lr_loadfromfile)
        if handle:
            user32.SendMessageW(hwnd, wm_seticon, kind, handle)


def _log_to_file() -> None:
    """pythonw has no console: keep server output in data/logs/desktop.log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = paths.data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stream = open(log_dir / "desktop.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives for the app
    sys.stdout = sys.stdout or stream
    sys.stderr = sys.stderr or stream


class DesktopApp:
    def __init__(self, *, minimized: bool, first_port: int):
        self.minimized = minimized
        self.first_port = first_port
        self.quitting = threading.Event()
        self.hidden_once = False
        self.window: Any = None
        self.tray: Any = None
        self.running: Any = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.running.port}/"

    # Window
    def show(self) -> None:
        if self.window is None:
            return
        self.window.show()
        self.window.restore()

    def _on_closing(self) -> bool:
        if self.quitting.is_set():
            return True
        self.window.hide()
        if not self.hidden_once:
            self.hidden_once = True
            self._notify("Agent Swarm vẫn chạy nền. Mở lại hoặc thoát từ biểu tượng ở khay.")
        return False

    # Tray
    def _toggle_pause(self, *_: Any) -> None:
        db = self.running.ctx.db
        db.set_setting("paused", "false" if db.is_paused() else "true")
        self.running.ctx.wake.set()

    def _toggle_autostart(self, *_: Any) -> None:
        set_autostart(not autostart_enabled())

    # Updates
    def _update_ready(self) -> bool:
        status = self.running.ctx.updater.status()
        return bool(status["can_install"]) and status["state"] not in ("downloading", "installing")

    def _update_label(self, _item: Any = None) -> str:
        return f"Cập nhật lên bản {self.running.ctx.updater.status()['latest']}"

    def _install_update(self, *_: Any) -> None:
        from engine.server import begin_update

        try:
            begin_update(self.running.ctx)
            self._notify("Đang tải bản cập nhật. Agent Swarm sẽ tự mở lại sau khi cài xong.")
        except ValueError as exc:
            self._notify(str(exc))

    def _on_update_found(self, status: dict[str, Any]) -> None:
        if self.tray is not None:
            self.tray.update_menu()
        self._notify(f"Có bản mới {status['latest']}. Mở menu ở khay để cập nhật.")

    def _notify(self, text: str) -> None:
        if self.tray is None:
            return
        try:
            self.tray.notify(text, APP_NAME)
        except Exception:  # noqa: BLE001 - a missing notification is harmless
            pass

    def quit(self, *_: Any) -> None:
        self.quitting.set()
        if self.tray is not None:
            self.tray.stop()
        if self.window is not None:
            self.window.destroy()

    def _build_tray(self) -> Any:
        import pystray

        menu = pystray.Menu(
            pystray.MenuItem("Mở Agent Swarm", lambda *_: self.show(), default=True),
            pystray.MenuItem("Mở trong trình duyệt", lambda *_: webbrowser.open(self.url)),
            pystray.MenuItem(self._update_label, self._install_update, visible=lambda _item: self._update_ready()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Tạm dừng agent", self._toggle_pause, checked=lambda _item: self.running.ctx.db.is_paused()
            ),
            pystray.MenuItem(
                "Khởi động cùng Windows", self._toggle_autostart, checked=lambda _item: autostart_enabled()
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Thoát", self.quit),
        )
        return pystray.Icon("agent-swarm", _icon_image(), APP_NAME, menu)

    def run(self) -> int:
        import webview

        from engine.server import start_server

        port = pick_port(self.first_port)
        self.running = start_server(port=port, background=True)
        _write_lock(port)
        try:
            self.window = webview.create_window(
                APP_NAME, self.url, width=1280, height=860, min_size=(420, 600), hidden=self.minimized
            )
            self.window.events.closing += self._on_closing
            self.window.events.shown += lambda: _set_window_icon(APP_NAME)
            self.running.ctx.desktop_show = self.show
            self.running.ctx.desktop_quit = self.quit
            self.running.ctx.updater.on_found = self._on_update_found
            self.tray = self._build_tray()
            self.tray.run_detached()
            storage = paths.data_dir() / "webview"
            webview.start(private_mode=False, storage_path=str(storage))
        finally:
            self.quitting.set()
            if self.tray is not None:
                try:
                    self.tray.stop()
                except Exception:  # noqa: BLE001
                    pass
            self.running.stop()
            _clear_lock()
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-swarm-desktop", description="Agent Swarm desktop app")
    parser.add_argument("--minimized", action="store_true", help="Start in the tray without opening the window")
    parser.add_argument("--port", type=int, default=FIRST_PORT, help="First port to try (default 8787)")
    parser.add_argument("--home", default="", help=f"Home folder for config and data (sets {paths.HOME_ENV})")
    args = parser.parse_args(argv)
    if args.home:
        os.environ[paths.HOME_ENV] = args.home

    _log_to_file()
    _mutex = _windows_identity()  # noqa: F841 - held until the process ends
    home = paths.home_dir()
    existing = find_running(home, args.port)
    if existing is not None:
        port, health = existing
        if not args.minimized:
            if health.get("desktop"):
                _ask_to_show(port)
            else:
                # A server started another way (scripts/start-server.ps1) already runs here.
                webbrowser.open(f"http://127.0.0.1:{port}/")
        return 0
    try:
        import pystray  # noqa: F401
        import webview  # noqa: F401
    except ImportError as exc:
        print(f"The desktop app needs extra packages: pip install -e .[desktop] ({exc})", file=sys.stderr)
        return 1
    return DesktopApp(minimized=args.minimized, first_port=args.port).run()


if __name__ == "__main__":
    sys.exit(main())
