"""Project icons: the game's own app icon by default, or one the person chose.

Order: an uploaded image (data/project_icons/<slug>.custom.png) > an emoji set in
projects.yaml (`icon: {emoji, color}`) > the app icon found in the repo > a letter.
Found icons are cached as 128 px PNGs in data/project_icons/<slug>.auto.png.
"""
from __future__ import annotations

import base64
import io
import re
import subprocess
from pathlib import Path
from typing import Any

ICON_SIZE = 128
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
_GUID_RE = re.compile(r"\{fileID: 2800000, guid: ([0-9a-f]{32})")
_ICON_RE = re.compile(r"m_Icon: \{fileID: 2800000, guid: ([0-9a-f]{32})")
_WEB_ICON_NAMES = ("apple-touch-icon", "icon-512", "icon-192", "icon", "logo", "favicon")
_WEB_ICON_DIRS = ("public", "web/public", "static", "app", "src/app", "assets", "")
_SKIP_DIRS = {"node_modules", ".git", "Library", "dist", "build"}


def icon_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "project_icons"


def _git(repo: Path, *args: str) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout if res.returncode == 0 else ""


def _is_lfs_pointer(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(40).startswith(b"version https://git-lfs")
    except OSError:
        return True


def find_unity_icon(project: dict[str, Any]) -> Path | None:
    """The default app icon set in the Unity Player Settings."""
    repo = Path(str(project.get("local_path") or ""))
    root = str(project.get("unity_root") or "").strip("/\\")
    settings = repo / root / "ProjectSettings" / "ProjectSettings.asset"
    try:
        text = settings.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    guids = _ICON_RE.findall(text)
    start = text.find("m_BuildTargetPlatformIcons")
    if start >= 0:
        guids += _GUID_RE.findall(text[start:start + 40000])
    assets = f"{root}/Assets/*.meta" if root else "Assets/*.meta"
    for guid in dict.fromkeys(guids):
        found = _git(repo, "grep", "-l", "-F", f"guid: {guid}", "--", assets).splitlines()
        for meta in found:
            asset = repo / meta[: -len(".meta")]
            if asset.suffix.lower() in (".png", ".jpg", ".jpeg") and asset.is_file() and not _is_lfs_pointer(asset):
                return asset
    return None


def find_web_icon(project: dict[str, Any]) -> Path | None:
    repo = Path(str(project.get("local_path") or ""))
    for folder in _WEB_ICON_DIRS:
        base = repo / folder
        if not base.is_dir() or base.name in _SKIP_DIRS:
            continue
        for name in _WEB_ICON_NAMES:
            for ext in (".png", ".jpg"):
                candidate = base / f"{name}{ext}"
                if candidate.is_file() and not _is_lfs_pointer(candidate):
                    return candidate
    return None


def _to_png(data: bytes) -> bytes | None:
    try:
        from PIL import Image  # optional dependency
    except ImportError:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        img = img.convert("RGBA")
        img.thumbnail((ICON_SIZE, ICON_SIZE))
        out = io.BytesIO()
        img.save(out, format="PNG", optimize=True)
        return out.getvalue()
    except Exception:
        return None


def _auto_icon(slug: str, project: dict[str, Any], data_dir: Path) -> Path | None:
    cached = icon_dir(data_dir) / f"{slug}.auto.png"
    marker = icon_dir(data_dir) / f"{slug}.auto.src"
    is_unity = str(project.get("project_type") or "").lower() == "unity" or bool(project.get("unity_root"))
    source = find_unity_icon(project) if is_unity else find_web_icon(project)
    if source is None:
        return None
    if source.suffix.lower() == ".svg":
        return None
    try:
        stamp = f"{source}|{source.stat().st_mtime_ns}"
    except OSError:
        return None
    if cached.is_file() and marker.is_file() and marker.read_text(encoding="utf-8") == stamp:
        return cached
    png = _to_png(source.read_bytes())
    if png is None:
        return None
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(png)
    marker.write_text(stamp, encoding="utf-8")
    return cached


def custom_icon_path(slug: str, data_dir: Path) -> Path:
    return icon_dir(data_dir) / f"{slug}.custom.png"


def icon_file(slug: str, project: dict[str, Any], data_dir: Path) -> Path | None:
    """The image to serve for a project, or None (the web then shows emoji or a letter)."""
    custom = custom_icon_path(slug, data_dir)
    if custom.is_file():
        return custom
    if (project.get("icon") or {}).get("emoji"):
        return None
    return _auto_icon(slug, project, data_dir)


def icon_info(slug: str, project: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    """What the web shows: an image URL with a cache-busting version, or emoji/color."""
    pref = project.get("icon") or {}
    custom = custom_icon_path(slug, data_dir)
    color = pref.get("color") or None
    if custom.is_file():
        return {"kind": "image", "source": "custom", "url": f"/api/projects/{slug}/icon?v={custom.stat().st_mtime_ns}", "color": color}
    if pref.get("emoji"):
        return {"kind": "emoji", "source": "emoji", "emoji": str(pref["emoji"]), "color": color}
    cached = icon_dir(data_dir) / f"{slug}.auto.png"
    if cached.is_file():
        return {"kind": "image", "source": "auto", "url": f"/api/projects/{slug}/icon?v={cached.stat().st_mtime_ns}", "color": color}
    return {"kind": "letter", "source": "none", "color": color}


def refresh_auto_icons(projects: dict[str, dict[str, Any]], data_dir: Path) -> None:
    """Find every project's app icon once (called in the background at server start)."""
    for slug, project in projects.items():
        try:
            _auto_icon(slug, project, data_dir)
        except Exception:
            continue


def save_custom_icon(slug: str, data_url: str, data_dir: Path) -> None:
    """Store an uploaded image (a data: URL from the browser) as the project's icon."""
    match = re.fullmatch(r"data:image/[\w.+-]+;base64,(.+)", data_url.strip(), re.S)
    if not match:
        raise ValueError("Ảnh phải là data URL base64.")
    raw = base64.b64decode(match.group(1), validate=False)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("Ảnh quá lớn (tối đa 5 MB).")
    png = _to_png(raw)
    if png is None:
        raise ValueError("Không đọc được ảnh này (cần PNG, JPG hoặc WEBP).")
    path = custom_icon_path(slug, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def clear_custom_icon(slug: str, data_dir: Path) -> None:
    try:
        custom_icon_path(slug, data_dir).unlink()
    except FileNotFoundError:
        pass
