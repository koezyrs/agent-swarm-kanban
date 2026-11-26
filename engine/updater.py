"""Check GitHub Releases for a newer Agent Swarm and install it.

Only an installed copy updates itself (a git checkout is updated with git). The
desktop app checks a few seconds after start and then every few hours. Installing
downloads the release's setup .exe, checks its size and SHA-256 when GitHub gives
one, then starts a hidden helper that waits for this process to exit, runs the
setup silently into the same folder, and lets it open the app again.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from engine import __version__, paths

REPO = "koezyrs/agent-swarm-kanban"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
# Tests and private mirrors can point the check at another releases/latest JSON.
LATEST_URL_ENV = "AGENT_SWARM_RELEASES_API"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
ASSET_RE = re.compile(r"^AgentSwarm-Setup-.+\.exe$")
CHECK_EVERY_SECONDS = 6 * 3600
FIRST_CHECK_DELAY_SECONDS = 15
USER_AGENT = "agent-swarm-updater"


class UpdateError(RuntimeError):
    """An update cannot be checked or installed right now."""


def parse_version(text: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", (text or "").split("-")[0].split("+")[0])
    return tuple(int(n) for n in nums[:3]) or (0,)


def is_newer(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


def can_self_update() -> bool:
    """Only an installed copy on Windows replaces itself."""
    return sys.platform == "win32" and not paths.is_dev_checkout()


def _get_json(url: str, timeout: float = 15.0) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_latest(get_json: Callable[[str], Any] = _get_json) -> dict[str, Any] | None:
    """The latest release with a setup asset, or None when there is none yet."""
    try:
        data = get_json(os.environ.get(LATEST_URL_ENV) or LATEST_URL)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    asset = next((a for a in data.get("assets") or [] if ASSET_RE.match(str(a.get("name") or ""))), None)
    if not asset:
        return None
    digest = str(asset.get("digest") or "")
    return {
        "version": str(data.get("tag_name") or "").lstrip("v"),
        "url": str(asset.get("browser_download_url") or ""),
        "name": str(asset["name"]),
        "size": int(asset.get("size") or 0),
        "sha256": digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else "",
        "notes_url": str(data.get("html_url") or RELEASES_PAGE),
        "published_at": str(data.get("published_at") or ""),
    }


class Updater:
    """Update state for one running app; safe to call from server threads."""

    def __init__(self, get_json: Callable[[str], Any] = _get_json):
        self._get_json = get_json
        self._lock = threading.Lock()
        self.latest: dict[str, Any] | None = None
        self.checked_at: float | None = None
        self.state = "idle"  # idle | checking | downloading | installing | error
        self.progress = 0.0
        self.error = ""
        self.on_found: Callable[[dict[str, Any]], None] | None = None
        self._notified = ""

    def status(self) -> dict[str, Any]:
        with self._lock:
            latest = dict(self.latest) if self.latest else None
            available = bool(latest and is_newer(latest["version"], __version__))
            return {
                "current": __version__,
                "latest": latest["version"] if latest else None,
                "available": available,
                "can_install": available and can_self_update(),
                "notes_url": latest["notes_url"] if latest else RELEASES_PAGE,
                "state": self.state,
                "progress": round(self.progress, 3),
                "error": self.error,
                "checked_at": self.checked_at,
            }

    def check(self) -> dict[str, Any]:
        with self._lock:
            busy = self.state in ("downloading", "installing")
            if not busy:
                self.state = "checking"
        if busy:
            return self.status()
        try:
            latest = fetch_latest(self._get_json)
            with self._lock:
                self.latest, self.error, self.state = latest, "", "idle"
                self.checked_at = time.time()
        except Exception as exc:  # noqa: BLE001 - offline or rate limited: try again later
            with self._lock:
                self.state, self.error = "idle", f"Không kiểm tra được bản mới: {exc}"
                self.checked_at = time.time()
        status = self.status()
        if status["available"] and self.on_found and self._notified != status["latest"]:
            self._notified = status["latest"]
            try:
                self.on_found(status)
            except Exception:  # noqa: BLE001
                pass
        return status

    def start_background_checks(self, stop: threading.Event) -> threading.Thread:
        def loop() -> None:
            if stop.wait(FIRST_CHECK_DELAY_SECONDS):
                return
            while True:
                self.check()
                if stop.wait(CHECK_EVERY_SECONDS):
                    return

        thread = threading.Thread(target=loop, name="AgentSwarm-UpdateCheck", daemon=True)
        thread.start()
        return thread

    # ------------------------------------------------------------------ install

    def download(self, dest_dir: Path, opener: Callable[..., Any] = urllib.request.urlopen) -> Path:
        latest = self.latest
        if not latest or not is_newer(latest["version"], __version__):
            raise UpdateError("Không có bản mới để cài.")
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / latest["name"]
        part = target.with_suffix(".part")
        with self._lock:
            self.state, self.progress, self.error = "downloading", 0.0, ""
        try:
            sha = hashlib.sha256()
            done = 0
            req = urllib.request.Request(latest["url"], headers={"User-Agent": USER_AGENT})
            with opener(req, timeout=60) as resp, open(part, "wb") as fh:
                while True:
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    fh.write(chunk)
                    sha.update(chunk)
                    done += len(chunk)
                    if latest["size"]:
                        with self._lock:
                            self.progress = min(1.0, done / latest["size"])
            if latest["size"] and done != latest["size"]:
                raise UpdateError(f"Tải về thiếu dữ liệu ({done}/{latest['size']} byte).")
            if latest["sha256"] and sha.hexdigest() != latest["sha256"]:
                raise UpdateError("File tải về không khớp checksum SHA-256, đã hủy.")
            os.replace(part, target)
            with self._lock:
                self.progress = 1.0
            return target
        except Exception as exc:
            part.unlink(missing_ok=True)
            with self._lock:
                self.state, self.error = "error", str(exc)
            raise

    def install(self, setup: Path, *, quit_app: Callable[[], None]) -> None:
        """Run `setup` silently once this process has exited, then reopen the app."""
        if not can_self_update():
            raise UpdateError("Bản chạy từ mã nguồn (git) không tự cập nhật: dùng git pull.")
        install_dir = paths.APP_DIR.parent
        log = setup.with_suffix(".log")
        args = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
                f'/DIR="{install_dir}"', f'/LOG="{log}"', "/RELAUNCH=1"]
        # Setup reopens the app through Explorer, which drops this process's environment.
        home_override = os.environ.get(paths.HOME_ENV, "").strip()
        if home_override:
            args.append(f'/RELAUNCHHOME="{home_override}"')
        # A script file avoids quoting a command line through two parsers.
        script = setup.with_name("install-update.ps1")

        def ps_quote(value: str) -> str:
            return "'" + value.replace("'", "''") + "'"

        arg_list = ", ".join(ps_quote(a) for a in args)
        lines = [
            f"Wait-Process -Id {os.getpid()} -Timeout 120 -ErrorAction SilentlyContinue",
            f"Start-Process -FilePath {ps_quote(str(setup))} -ArgumentList @({arg_list})",
        ]
        script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8-sig", newline="")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script)],
            creationflags=flags,
            close_fds=True,
        )
        with self._lock:
            self.state = "installing"
        quit_app()


def updates_dir() -> Path:
    return paths.data_dir() / "updates"
