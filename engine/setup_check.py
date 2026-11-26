"""First-run checks for the "Bắt đầu" (getting started) screen.

Reports which tools are installed, which agent CLIs Orca can launch, and whether
the person has added agents and a project yet. Every check is a quick subprocess
call with a timeout; results are cached briefly so the screen can poll.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from engine.config_loader import AgentSwarmConfig, ConfigError

CACHE_SECONDS = 20.0
_cache: dict[str, Any] = {"at": 0.0, "tools": None}
_lock = threading.Lock()

TOOLS: list[dict[str, Any]] = [
    {"id": "git", "label": "Git", "cmd": ["git", "--version"], "url": "https://git-scm.com/download/win"},
    {"id": "git_lfs", "label": "Git LFS", "cmd": ["git", "lfs", "version"], "url": "https://git-lfs.com"},
    {"id": "glab", "label": "GitLab CLI (glab)", "cmd": ["glab", "--version"], "url": "https://gitlab.com/gitlab-org/cli#installation"},
    {"id": "orca", "label": "Orca", "cmd": None, "url": "https://onorca.dev"},
]

# Agent CLIs Agent Swarm knows how to drive, by Orca agent id.
KNOWN_AGENTS: dict[str, dict[str, str]] = {
    "claude": {"label": "Claude Code", "vendor": "anthropic", "url": "https://docs.anthropic.com/en/docs/claude-code"},
    "codex": {"label": "Codex", "vendor": "openai", "url": "https://github.com/openai/codex"},
    "antigravity": {"label": "Antigravity", "vendor": "google", "url": "https://antigravity.google"},
    "gemini": {"label": "Gemini CLI", "vendor": "google", "url": "https://github.com/google-gemini/gemini-cli"},
    "copilot": {"label": "GitHub Copilot CLI", "vendor": "github", "url": "https://github.com/github/copilot-cli"},
}


def _run_full(cmd: list[str], timeout: float = 10.0) -> tuple[bool, str]:
    exe = shutil.which(cmd[0])
    if not exe:
        return False, ""
    try:
        proc = subprocess.run(
            [exe, *cmd[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    return proc.returncode == 0, ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()


def _run(cmd: list[str], timeout: float = 10.0) -> tuple[bool, str]:
    ok, out = _run_full(cmd, timeout)
    lines = out.splitlines()
    return ok, (lines[0].strip() if lines else "")


def _glab_hosts() -> list[str]:
    """GitLab hosts glab is logged in to. `glab auth status` fails when any one host
    (often gitlab.com) is not, so read its "Logged in to <host>" lines instead."""
    _, out = _run_full(["glab", "auth", "status"], timeout=20.0)
    return re.findall(r"Logged in to (\S+)", out)


def _check_tools(orca: Any) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for spec in TOOLS:
        if spec["id"] == "orca":
            try:
                status = orca.check_status()
                runtime = status.get("runtime") or {}
                ok = bool(runtime.get("reachable"))
                detail = str(runtime.get("appVersion") or "") if ok else "Orca chưa chạy"
            except Exception:  # noqa: BLE001 - any failure means Orca is not usable
                ok, detail = False, ""
        else:
            ok, detail = _run(spec["cmd"])
        tools.append({"id": spec["id"], "label": spec["label"], "ok": ok, "detail": detail, "url": spec["url"]})

    glab = next(t for t in tools if t["id"] == "glab")
    if glab["ok"]:
        hosts = _glab_hosts()
        tools.append({
            "id": "glab_auth",
            "label": "Đăng nhập GitLab (glab auth login)",
            "ok": bool(hosts),
            "detail": ", ".join(hosts) if hosts else "Chạy: glab auth login --hostname <GitLab của bạn>",
            "url": "https://gitlab.com/gitlab-org/cli/-/blob/main/docs/source/auth/login.md",
        })
    return tools


def _installed_agents(orca: Any) -> list[str]:
    try:
        return [str(a.get("id")) for a in orca.list_installed_agents() if a.get("id")]
    except Exception:  # noqa: BLE001
        return [aid for aid in KNOWN_AGENTS if shutil.which(aid)]


def save_studio_preset(config_dir: Path, content: str) -> None:
    """Check and save a studio preset file the person picked (studio.yaml)."""
    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        raise ConfigError(f"studio.yaml is not valid YAML: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("studio"), dict):
        raise ConfigError("studio.yaml must have a top-level `studio:` section")
    target = Path(config_dir) / "studio.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def setup_status(cfg: AgentSwarmConfig, orca: Any, *, refresh: bool = False) -> dict[str, Any]:
    with _lock:
        fresh = _cache["tools"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS
        if refresh or not fresh:
            _cache["tools"] = _check_tools(orca)
            _cache["agents"] = _installed_agents(orca)
            _cache["at"] = time.monotonic()
        tools, installed = _cache["tools"], _cache["agents"]

    added_by_agent = {str(p.get("orca_agent") or pid): pid for pid, p in cfg.providers.items()}
    agents = []
    for aid in dict.fromkeys([*installed, *KNOWN_AGENTS]):
        info = KNOWN_AGENTS.get(aid, {"label": aid, "vendor": aid, "url": ""})
        agents.append({
            "id": aid,
            "label": info["label"],
            "vendor": info["vendor"],
            "url": info["url"],
            "installed": aid in installed,
            "provider_id": added_by_agent.get(aid),
        })

    vendors = {str(p.get("vendor") or pid) for pid, p in cfg.providers.items()}
    tools_ok = all(t["ok"] for t in tools)
    return {
        "ok": True,
        "tools": tools,
        "tools_ok": tools_ok,
        "agents": agents,
        "provider_count": len(cfg.providers),
        "vendor_count": len(vendors),
        "cross_vendor_ready": len(vendors) >= 2,
        "project_count": len(cfg.projects),
        "studio_name": (cfg.studio or {}).get("name") or None,
        "complete": tools_ok and bool(cfg.providers) and bool(cfg.projects),
    }
