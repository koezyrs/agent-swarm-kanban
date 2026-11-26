"""Zero-dependency HTTP REST API & PWA static file server for Agent Swarm."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

from engine import __version__, paths
from engine.agent_api import create_agent_api_server
from engine.agent_message import agent_message, session_run
from engine.machines import LOCAL, agent_api_settings, has_workers
from engine.circuit_breaker import run_time_limits, run_timed_out
from engine.config_loader import ConfigError, infer_project_type, load_config, load_studio, resolve_role
from engine.config_writer import (
    add_provider,
    delete_provider,
    delete_role,
    read_role_prompt,
    remove_project_key,
    update_provider,
    upsert_project,
    upsert_role,
    write_role_prompt,
)
from engine.db import Database, normalize_allowed_paths, utc_now_iso
from engine import delivery, machine_admin, project_icons, setup_check, updater
from engine.project_overview import project_overview
from engine.delivery import DeliveryError
from engine.dispatcher import Dispatcher, collect_backoff_active, load_collect_failures
from engine.gitlab_bridge import GitLabBridge
from engine.models import ALL_STATUSES, TaskStatus
from engine.review_brief import (
    IMAGE_SUFFIXES,
    build_attention,
    build_review_brief,
    collect_review_images,
    make_thumbnail,
)
from engine.task_actions import (
    ActionError,
    create_tasks,
    merge_task,
    move_task,
    resolve_task,
    stop_active_run,
)
from engine.orca_bridge import OrcaBridge, OrcaError
from engine.precheck import check_actionable
from engine.unity_meta_guard import run_unity_meta_guard

mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("image/svg+xml", ".svg")


@dataclass
class ServerContext:
    db: Database
    config_dir: Path
    root_dir: Path
    web_dist: Path
    gitlab: GitLabBridge
    orca: OrcaBridge
    tick_lock: threading.Lock
    tailscale_info: dict[str, Any]
    tick_status: dict[str, Any]
    # Set after a person creates or resolves a task so the poller runs a full
    # tick right away instead of waiting for the next interval.
    wake: threading.Event = field(default_factory=threading.Event)
    clone_jobs: machine_admin.CloneJobs = field(default_factory=lambda: machine_admin.CloneJobs())
    agent_api: ThreadingHTTPServer | None = None
    # Set by the desktop app: brings its window to the front (a second launch asks for this).
    desktop_show: Callable[[], None] | None = None
    # Set by the desktop app: quits it (an update installs once the app has exited).
    desktop_quit: Callable[[], None] | None = None
    updater: updater.Updater = field(default_factory=lambda: updater.Updater())


def _detect_tailscale_info() -> dict[str, Any]:
    if not shutil.which("tailscale"):
        return {"installed": False, "dns_name": None, "urls": []}
    dns_name: str | None = None
    urls: list[str] = []
    try:
        st = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
        if st.returncode == 0 and st.stdout.strip():
            raw = json.loads(st.stdout)
            dns_name = str((raw.get("Self") or {}).get("DNSName") or "").rstrip(".") or None
    except Exception:
        pass
    try:
        sv = subprocess.run(
            ["tailscale", "serve", "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
        if sv.returncode == 0:
            for line in sv.stdout.splitlines():
                line_s = line.strip()
                if line_s.startswith(("https://", "http://")):
                    urls.append(line_s.split()[0])
    except Exception:
        pass
    return {"installed": True, "dns_name": dns_name, "urls": urls}


_SKIP_UNITY_SCAN_DIRS = {
    "Library",
    "Temp",
    "Obj",
    "Builds",
    "Build",
    "Logs",
    "UserSettings",
    "node_modules",
}


def _read_unity_editor_version(version_file: Path) -> str:
    try:
        for line in version_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("m_EditorVersion:"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


def inspect_project_repo(local_path: str, branch_only_ci_markers: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    """Inspect a local project directory for Git branches, stack, CI mode, and Unity roots."""
    if not local_path:
        return {
            "exists": False,
            "branches": [],
            "current_branch": None,
            "recommended_base_branch": None,
            "unity_roots": [],
            "project_type": "general",
            "tech_stack": [],
            "recommended_ci_mode": "none",
        }

    root = Path(local_path)
    if not root.is_dir():
        return {
            "exists": False,
            "branches": [],
            "current_branch": None,
            "recommended_base_branch": None,
            "unity_roots": [],
            "project_type": "general",
            "tech_stack": [],
            "recommended_ci_mode": "none",
        }

    current_branch: str | None = None
    try:
        cur = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        if cur.returncode == 0:
            cur_val = cur.stdout.strip()
            if cur_val and cur_val != "HEAD":
                current_branch = cur_val
    except Exception:
        pass

    raw_branches: list[str] = []
    seen_branches: set[str] = set()
    try:
        refs = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "for-each-ref",
                "--sort=-committerdate",
                "--format=%(refname:short)",
                "refs/heads",
                "refs/remotes/origin",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
        )
        if refs.returncode == 0:
            for line in refs.stdout.splitlines():
                b = line.strip()
                if not b or b in ("origin", "origin/HEAD") or b.endswith("/HEAD"):
                    continue
                if b.startswith("origin/"):
                    b = b[len("origin/") :]
                if not b or b in seen_branches:
                    continue
                seen_branches.add(b)
                raw_branches.append(b)
    except Exception:
        pass

    priority_names: list[str] = []
    for candidate in ("develop", "main", "master", current_branch):
        if candidate and candidate in seen_branches and candidate not in priority_names:
            priority_names.append(candidate)

    branches = priority_names + [b for b in raw_branches if b not in priority_names]
    branches = branches[:80]

    recommended_base: str | None = None
    for candidate in ("develop", current_branch, "main", "master"):
        if candidate and candidate in seen_branches:
            recommended_base = candidate
            break
    if not recommended_base and branches:
        recommended_base = branches[0]

    unity_roots: list[dict[str, str]] = []
    root_pv = root / "ProjectSettings" / "ProjectVersion.txt"
    if root_pv.is_file():
        unity_roots.append({"path": "", "unity_version": _read_unity_editor_version(root_pv)})

    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
        for child in children:
            if (
                not child.is_dir()
                or child.name.startswith(".")
                or child.name in _SKIP_UNITY_SCAN_DIRS
            ):
                continue
            pv = child / "ProjectSettings" / "ProjectVersion.txt"
            if pv.is_file():
                unity_roots.append(
                    {"path": child.name, "unity_version": _read_unity_editor_version(pv)}
                )
    except OSError:
        pass

    has_web_marker = any(
        (root / rel).is_file()
        for rel in (
            "package.json",
            "frontend/package.json",
            "web/package.json",
            "backend/package.json",
            "go.mod",
            "backend/go.mod",
            "pyproject.toml",
            "backend/pyproject.toml",
            "Dockerfile",
            "backend/Dockerfile",
            "deploy/compose.prod.yml",
            "docker-compose.yml",
        )
    )
    if unity_roots:
        project_type = "unity"
    elif has_web_marker:
        project_type = "web"
    else:
        project_type = "general"

    tech_stack: list[str] = []
    if unity_roots:
        tech_stack.append("Unity")
    if (root / "go.mod").is_file() or (root / "backend" / "go.mod").is_file():
        tech_stack.append("Go")
    if any(
        (root / rel).is_file()
        for rel in ("tsconfig.json", "frontend/tsconfig.json", "web/tsconfig.json")
    ):
        tech_stack.append("TypeScript")
    if any(
        (root / rel).is_file()
        for rel in ("package.json", "frontend/package.json", "web/package.json", "backend/package.json")
    ):
        tech_stack.append("Node.js")
    if any(
        (root / rel).is_file()
        for rel in ("pyproject.toml", "backend/pyproject.toml", "requirements.txt", "backend/requirements.txt")
    ):
        tech_stack.append("Python")
    if any(
        (root / rel).is_file()
        for rel in (
            "Dockerfile",
            "backend/Dockerfile",
            "frontend/Dockerfile",
            "deploy/compose.prod.yml",
            "docker-compose.yml",
        )
    ):
        tech_stack.append("Docker")

    recommended_ci_mode = "none"
    gitlab_ci = root / ".gitlab-ci.yml"
    if gitlab_ci.is_file():
        try:
            ci_text = gitlab_ci.read_text(encoding="utf-8", errors="replace")
        except OSError:
            ci_text = ""
        if any(m and m in ci_text for m in branch_only_ci_markers) or (
            project_type == "unity" and "merge_request_event" not in ci_text
        ):
            recommended_ci_mode = "branch_only"
        else:
            recommended_ci_mode = "mr_pipeline"

    return {
        "exists": True,
        "branches": branches,
        "current_branch": current_branch,
        "recommended_base_branch": recommended_base,
        "unity_roots": unity_roots,
        "project_type": project_type,
        "tech_stack": tech_stack,
        "recommended_ci_mode": recommended_ci_mode,
    }


_DEFAULT_PROTECTED_BRANCHES = [
    "master",
    "main",
    "develop",
    "release/*",
    "build_android_test",
    "build_android_live",
    "build_ios",
]

_DEFAULT_GENERAL_PROTECTED_BRANCHES = [
    "master",
    "main",
    "develop",
    "release/*",
]

_DEFAULT_SENSITIVE_PATHS = [
    "*.keystore",
    "*keystore_info*",
    "*.jks",
    "*.p12",
    ".env",
    ".env.*",
]

_DEFAULT_GENERAL_SENSITIVE_PATHS = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.jks",
    "*.keystore",
    "*credentials*.json",
    "*secret*.json",
]

_DEFAULT_GENERAL_HIGH_RISK_PATTERNS = [
    ".gitlab-ci.yml",
    "Dockerfile*",
    "**/Dockerfile*",
    "*compose*.yml",
    "*compose*.yaml",
    "deploy/*",
    "**/migrations/*",
    "migrations/*",
    "**/go.mod",
    "go.mod",
    "**/package.json",
    "package.json",
    "pyproject.toml",
]

_VENDOR_DIR_NAMES = (
    "Plugins",
    "Libs",
    "Adjust",
    # A studio's own code folder under Assets/ is game code, not vendor code, so it is not protected.
    "GoogleMobileAds",
    "MaxSdk",
    "AppLovin",
)


def build_default_project_guardrails(
    local_path: str,
    project_type: str = "unity",
    unity_root: str = "",
    branches: list[str] | None = None,
) -> dict[str, Any]:
    """Generate stack-appropriate security, protected path, and CI guardrails for a repo."""
    root = Path(local_path)
    context_files = [fname for fname in ("AGENTS.md", "CONTEXT.md") if (root / fname).is_file()]

    if project_type != "unity":
        return {
            "protected_branches": list(_DEFAULT_GENERAL_PROTECTED_BRANCHES),
            "sensitive_paths": list(_DEFAULT_GENERAL_SENSITIVE_PATHS),
            "protected_paths": [],
            "high_risk_patterns": list(_DEFAULT_GENERAL_HIGH_RISK_PATTERNS),
            "context_files": context_files,
        }

    ur = (unity_root or "").strip().strip("/\\")
    prefix = f"{ur}/" if ur else ""
    assets_dir = (root / ur / "Assets") if ur else (root / "Assets")

    protected_paths: list[str] = []
    if assets_dir.is_dir():
        for name in _VENDOR_DIR_NAMES:
            if (assets_dir / name).is_dir():
                protected_paths.append(f"{prefix}Assets/{name}/")

    high_risk_patterns = [
        "*.unity",
        "*.prefab",
        f"{prefix}ProjectSettings/*",
        f"{prefix}Packages/manifest.json",
        "*AndroidManifest.xml",
        "*mainTemplate.gradle",
    ]

    guardrails: dict[str, Any] = {
        "protected_branches": list(_DEFAULT_PROTECTED_BRANCHES),
        "sensitive_paths": list(_DEFAULT_SENSITIVE_PATHS),
        "protected_paths": protected_paths,
        "high_risk_patterns": high_risk_patterns,
        "context_files": context_files,
    }
    if branches and "build_android_test" in branches:
        guardrails["ci_test_branch"] = "build_android_test"
    return guardrails


def build_default_unity_guardrails(
    local_path: str, unity_root: str, branches: list[str] | None = None
) -> dict[str, Any]:
    """Backwards-compatible Unity guardrail helper delegating to build_default_project_guardrails."""
    return build_default_project_guardrails(
        local_path, project_type="unity", unity_root=unity_root, branches=branches
    )


def _read_optional_file(path_str: str | None) -> str | None:
    if not path_str:
        return None
    p = Path(path_str)
    if p.exists() and p.is_file():
        return p.read_text(encoding="utf-8", errors="replace")
    return None


def _settings_payload(db: Database) -> dict[str, Any]:
    return {
        "paused": db.is_paused(),
        "max_concurrent_workers": db.get_max_concurrent_workers(),
        "auto_poll_enabled": db.is_auto_poll_enabled(),
        "poll_interval_seconds": db.get_poll_interval_seconds(),
        # The getting-started page opens by itself only until it was seen once.
        "setup_seen": (db.get_setting("setup_seen", "false") or "false").lower() == "true",
    }


def _complete_with_merge(ctx: "ServerContext", cfg: Any, task: Any) -> tuple[bool, str]:
    """Merge the task's MR because a person approved it. Returns (ok, message)."""
    return merge_task(ctx.db, cfg, ctx.gitlab, task)


def _task_review_images(ctx: "ServerContext", task: Any, runs: list[Any]) -> list[dict[str, Any]]:
    """Review images of a task; only files in its worktree or its run folders."""
    roots = [ctx.db.db_path.parent / "runs" / task.id]
    if task.worktree_path:
        roots.append(Path(task.worktree_path))
    return collect_review_images(task, runs, roots)


FAILED_BUILD_SHOWN_DAYS = 3


def _builds_payload(db: Database) -> list[dict[str, Any]]:
    """Builds the board shows: running, succeeded with tasks still to confirm, and a
    project's latest finished build when it failed in the last few days."""
    out = []
    latest_finished: set[str] = set()
    now = datetime.now(timezone.utc)
    for build in db.list_builds(limit=200):  # newest first
        slug = build["project_slug"]
        first_finished = build["status"] != "running" and slug not in latest_finished
        if build["status"] != "running":
            latest_finished.add(slug)
        if build["status"] == "succeeded" and build.get("confirmed_at"):
            continue
        if build["status"] == "failed":
            try:
                age_days = (now - datetime.fromisoformat(build["started_at"])).total_seconds() / 86400
            except (TypeError, ValueError):
                age_days = 0
            if not first_finished or age_days > FAILED_BUILD_SHOWN_DAYS:
                continue
        out.append({k: v for k, v in build.items() if k != "log_path"})
    return out


def _attention_map(db: Database, tasks: list[Any]) -> dict[str, Any]:
    """What a person must do for each task that waits on them ("Cần bạn")."""
    out: dict[str, Any] = {}
    for task in tasks:
        try:
            item = build_attention(task, db.list_runs(task.id), db.list_comments(task.id))
        except Exception as exc:  # never break the board over one task
            item = {
                "kind": "stuck",
                "title": "Không đọc được trạng thái task",
                "detail": f"{type(exc).__name__}: {exc}",
                "questions": [],
                "actions": [{"id": "restart", "label": "Làm lại từ đầu", "danger": True}],
                "since": task.updated_at,
            }
        if item:
            out[task.id] = item
    return out


WAIT_ALERT_REASONS = {"low_disk", "dispatch_error", "launch_error", "worktree_error"}


def _system_alerts(ctx: "ServerContext", wait_reasons: dict[str, Any]) -> list[dict[str, str]]:
    """Problems of the whole system, shown in one fixed status strip in the UI."""
    alerts: list[dict[str, str]] = []
    db = ctx.db
    if db.is_paused():
        alerts.append(
            {"level": "warning", "code": "paused", "message": "Đang tạm dừng: không có agent mới nào được chạy."}
        )
    elif not db.is_auto_poll_enabled():
        alerts.append(
            {
                "level": "info",
                "code": "auto_off",
                "message": "Tự động chạy đang tắt: việc mới chỉ chạy khi bạn bấm Chạy kiểm tra ngay.",
            }
        )
    last_error = ctx.tick_status.get("last_error")
    if last_error:
        alerts.append(
            {"level": "error", "code": "tick_error", "message": f"Lần kiểm tra gần nhất bị lỗi: {last_error}"}
        )
    seen: set[str] = set()
    for task_id, info in sorted(wait_reasons.items()):
        reason = str((info or {}).get("reason") or "")
        if reason not in WAIT_ALERT_REASONS:
            continue
        detail = str(info.get("detail") or "")
        key = f"{reason}:{detail}"
        if key in seen:
            continue
        seen.add(key)
        if reason == "low_disk":
            alerts.append(
                {"level": "error", "code": "low_disk", "message": f"Sắp hết ổ đĩa, agent chưa được chạy. {detail}"}
            )
        else:
            alerts.append(
                {
                    "level": "warning",
                    "code": reason,
                    "message": f"{task_id}: chưa khởi chạy được agent ({detail[:200]})",
                }
            )
    for run_id, entry in load_collect_failures(db).items():
        alerts.append(
            {
                "level": "warning",
                "code": "collect_retry",
                "message": f"{entry.get('task_id') or run_id}: lỗi khi xử lý kết quả, sẽ thử lại "
                f"(lần {entry.get('count')}). {str(entry.get('detail') or '')[:200]}",
            }
        )
    for problem in ctx.tick_status.get("problems") or []:
        alerts.append({"level": "warning", "code": "poll_error", "message": problem})
    try:
        cfg = load_config(ctx.config_dir)
    except ConfigError:
        cfg = None
    if cfg is not None and has_workers(cfg.machines):
        for name, since in _offline_machines(db).items():
            machine = cfg.machines.get(name)
            if machine is None or not machine.enabled:
                continue
            alerts.append(
                {
                    "level": "warning",
                    "code": "machine_offline",
                    "message": f"{machine.display_name} mất kết nối từ {_local_hhmm(since)}. "
                    "Task trên máy đó đang chờ; agent mới chạy ở máy khác.",
                }
            )
    return alerts


def _local_hhmm(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%H:%M")
    except ValueError:
        return iso


def _offline_machines(db: Database) -> dict[str, str]:
    try:
        state = json.loads(db.get_setting(Dispatcher.MACHINE_OFFLINE_SETTING) or "{}")
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def _machines_payload(db: Database, cfg: Any, clone_jobs: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Each machine with its slots in use, for the Machines page (only `local` without workers)."""
    offline = _offline_machines(db)
    running: dict[str, list[str]] = {}
    for run in db.get_active_runs():
        running.setdefault(run.machine or LOCAL, []).append(run.task_id)
    worktrees: dict[str, list[str]] = {}
    for t in db.list_tasks():
        if t.worktree_selector and not t.worktree_selector.startswith("path:"):
            worktrees.setdefault(t.machine or LOCAL, []).append(t.id)
    return [
        {
            **m.to_dict(),
            "online": m.name not in offline,
            "offline_since": offline.get(m.name),
            "running": len(running.get(m.name, [])),
            "running_tasks": running.get(m.name, []),
            "worktrees": len(worktrees.get(m.name, [])),
            "worktree_tasks": worktrees.get(m.name, []),
            "clone": (clone_jobs or {}).get(m.name),
        }
        for m in cfg.machines.values()
    ]


def _load_wait_reasons(db: Database) -> dict[str, Any]:
    raw = db.get_setting(Dispatcher.WAIT_REASONS_SETTING) or "{}"
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _make_handler(ctx: ServerContext):
    class AgentSwarmHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(
            self,
            status: int,
            data: bytes,
            content_type: str,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for hk, hv in (extra_headers or {}).items():
                self.send_header(hk, hv)
            try:
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                status,
                raw,
                "application/json; charset=utf-8",
                extra_headers={"Cache-Control": "no-store"},
            )

        def _send_error(self, status: int, message: str, code: str = "error") -> None:
            self._send_json(status, {"ok": False, "error": {"code": code, "message": message}})

        def _read_json_body(self) -> dict[str, Any]:
            length_raw = self.headers.get("Content-Length", "0")
            try:
                length = int(length_raw)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length") from exc
            if length == 0:
                return {}
            if length > 2 * 1024 * 1024:
                raise ValueError("Request body too large (>2MB)")
            raw = self.rfile.read(length).decode("utf-8")
            if not raw.strip():
                return {}
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def _handle_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
            try:
                cfg = load_config(ctx.config_dir)
                # GET /api/health
                if method == "GET" and path == "/api/health":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "version": __version__,
                            "app": "agent-swarm",
                            "home": str(ctx.root_dir),
                            "desktop": ctx.desktop_show is not None,
                            **_settings_payload(ctx.db),
                        },
                    )
                    return

                # /api/update: newer release on GitHub, and installing it
                if method == "GET" and path == "/api/update":
                    self._send_json(200, {"ok": True, **ctx.updater.status()})
                    return
                if method == "POST" and path == "/api/update/check":
                    self._send_json(200, {"ok": True, **ctx.updater.check()})
                    return
                if method == "POST" and path == "/api/update/install":
                    begin_update(ctx)
                    self._send_json(202, {"ok": True, **ctx.updater.status()})
                    return

                # POST /api/desktop/show: a second launch of the desktop app shows this window
                if method == "POST" and path == "/api/desktop/show":
                    if ctx.desktop_show is not None:
                        ctx.desktop_show()
                    self._send_json(200, {"ok": True, "shown": ctx.desktop_show is not None})
                    return

                # GET /api/board
                if method == "GET" and path == "/api/board":
                    # Archived tasks live on the archive page only.
                    tasks = [t for t in ctx.db.list_tasks() if not t.archived_at]
                    counts: dict[str, int] = {}
                    for t in tasks:
                        counts[t.status] = counts.get(t.status, 0) + 1
                    wait_reasons = _load_wait_reasons(ctx.db)
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "settings": _settings_payload(ctx.db),
                            "projects": cfg.projects,
                            "workflows": cfg.workflows,
                            "providers": cfg.providers,
                            "roles": cfg.roles,
                            "tasks": [t.__dict__ for t in tasks],
                            "active_runs": [r.__dict__ for r in ctx.db.get_active_runs()],
                            "counts": counts,
                            "tailscale": ctx.tailscale_info,
                            "tick_status": dict(ctx.tick_status),
                            "wait_reasons": wait_reasons,
                            "attention": _attention_map(ctx.db, tasks),
                            "system_alerts": _system_alerts(ctx, wait_reasons),
                            "update": ctx.updater.status(),
                            "workspaces": {
                                slug: delivery.workspace_of(p) for slug, p in cfg.projects.items()
                            },
                            "builds": _builds_payload(ctx.db),
                            # Version of every build a task on the board belongs to.
                            "build_versions": {
                                b["id"]: b.get("version")
                                for b in ctx.db.list_builds(limit=100000)
                                if any(t.build_id == b["id"] for t in tasks)
                            },
                            "project_ops": delivery.load_project_ops(ctx.db),
                            "machines": _machines_payload(ctx.db, cfg, ctx.clone_jobs.all()),
                            "project_icons": {
                                slug: project_icons.icon_info(slug, p, ctx.db.db_path.parent)
                                for slug, p in cfg.projects.items()
                            },
                        },
                    )
                    return

                # Worker machines (config/machines.yaml + Orca pairing).
                if path == "/api/machines/environments" and method == "GET":
                    self._send_json(200, {"ok": True, "environments": machine_admin.orca_environments(ctx.orca)})
                    return
                if path == "/api/machines" and method == "POST":
                    body = self._read_json_body()
                    name = str(body.get("name") or "").strip().lower()
                    try:
                        if not machine_admin.NAME_RE.fullmatch(name) or name == LOCAL:
                            raise machine_admin.MachineAdminError(
                                "Tên máy chỉ gồm chữ thường, số và dấu gạch ngang (vd. may-tho-c)."
                            )
                        if name in cfg.machines:
                            raise machine_admin.MachineAdminError(f"Đã có máy tên {name}.")
                        if body.get("pairing_code"):
                            machine_admin.pair_environment(ctx.orca, name, str(body["pairing_code"]))
                        elif not any(e.get("name") == name for e in machine_admin.orca_environments(ctx.orca)):
                            raise machine_admin.MachineAdminError("Cần mã ghép orca://pair... từ máy thợ.")
                        new_cfg = machine_admin.save_machine(ctx.config_dir, name, body, environment=name)
                    except (machine_admin.MachineAdminError, ConfigError, OrcaError) as exc:
                        self._send_error(400, str(exc), "bad_request")
                        return
                    if ctx.agent_api is None:
                        ctx.agent_api = _start_agent_api(ctx)
                    ctx.wake.set()
                    self._send_json(201, {"ok": True, "machines": _machines_payload(ctx.db, new_cfg, ctx.clone_jobs.all())})
                    return
                m_machine = re.fullmatch(r"/api/machines/([a-z0-9-]+)(?:/(projects|clone))?", path)
                if m_machine:
                    name, sub = m_machine.group(1), m_machine.group(2)
                    if name not in cfg.machines:
                        self._send_error(404, f"Không có máy {name}", "not_found")
                        return
                    try:
                        if sub is None and method == "PUT":
                            new_cfg = machine_admin.save_machine(ctx.config_dir, name, self._read_json_body())
                            ctx.wake.set()
                            self._send_json(200, {"ok": True, "machines": _machines_payload(ctx.db, new_cfg, ctx.clone_jobs.all())})
                            return
                        if sub is None and method == "DELETE":
                            busy = [t.id for t in ctx.db.list_tasks() if t.machine == name and not t.archived_at
                                    and t.status not in (TaskStatus.DONE.value,)]
                            if busy:
                                raise machine_admin.MachineAdminError(
                                    f"Máy còn task: {', '.join(busy[:8])}. Chuyển hoặc xong các task đó trước, "
                                    "hoặc tạm tắt máy thay vì xóa."
                                )
                            environment = cfg.machines[name].environment
                            new_cfg = machine_admin.remove_machine(ctx.config_dir, name)
                            query_unpair = (query.get("unpair") or ["0"])[0] == "1"
                            if query_unpair and environment:
                                try:
                                    machine_admin.unpair_environment(ctx.orca, environment)
                                except OrcaError:
                                    pass
                            self._send_json(200, {"ok": True, "machines": _machines_payload(ctx.db, new_cfg, ctx.clone_jobs.all())})
                            return
                        if sub == "projects" and method == "GET":
                            self._send_json(200, {"ok": True, **machine_admin.machine_projects(cfg, ctx.orca, name)})
                            return
                        if sub == "clone" and method == "POST":
                            body = self._read_json_body()
                            job = ctx.clone_jobs.start(ctx.config_dir, ctx.orca, name, str(body.get("destination") or ""))
                            self._send_json(202, {"ok": True, "clone": job})
                            return
                    except (machine_admin.MachineAdminError, ConfigError, OrcaError) as exc:
                        self._send_error(400, str(exc), "bad_request")
                        return

                m_overview = re.fullmatch(r"/api/projects/([^/]+)/overview", path)
                if m_overview and method == "GET":
                    slug = unquote(m_overview.group(1))
                    if slug not in cfg.projects:
                        self._send_error(404, f"Unknown project {slug}", "not_found")
                        return
                    self._send_json(200, {"ok": True, **project_overview(ctx.db, slug, cfg.projects[slug])})
                    return

                m_icon = re.fullmatch(r"/api/projects/([^/]+)/icon", path)
                if m_icon:
                    slug = unquote(m_icon.group(1))
                    project = cfg.projects.get(slug)
                    if project is None:
                        self._send_error(404, f"Unknown project {slug}", "not_found")
                        return
                    data_dir = ctx.db.db_path.parent
                    if method == "GET":
                        icon = project_icons.icon_file(slug, project, data_dir)
                        if icon is None:
                            self._send_error(404, "Dự án chưa có ảnh icon", "not_found")
                            return
                        self._send_bytes(
                            200,
                            icon.read_bytes(),
                            mimetypes.guess_type(icon.name)[0] or "image/png",
                            extra_headers={"Cache-Control": "private, max-age=31536000, immutable"},
                        )
                        return
                    if method == "POST":
                        body = self._read_json_body()
                        pref = dict(project.get("icon") or {})
                        if body.get("image"):
                            try:
                                project_icons.save_custom_icon(slug, str(body["image"]), data_dir)
                            except ValueError as exc:
                                self._send_error(400, str(exc), "bad_request")
                                return
                            pref.pop("emoji", None)
                        elif body.get("emoji"):
                            project_icons.clear_custom_icon(slug, data_dir)
                            pref["emoji"] = str(body["emoji"])[:16]
                        elif body.get("reset"):
                            project_icons.clear_custom_icon(slug, data_dir)
                            pref.pop("emoji", None)
                            project_icons.refresh_auto_icons({slug: project}, data_dir)
                        if "color" in body:
                            pref["color"] = str(body.get("color") or "")[:32] or None
                        pref = {k: v for k, v in pref.items() if v}
                        updated = {**project, "icon": pref or None}
                        if not pref:
                            updated.pop("icon", None)
                        upsert_project(ctx.config_dir, slug, updated)
                        if not pref and "icon" in project:
                            remove_project_key(ctx.config_dir, slug, "icon")
                        self._send_json(200, {"ok": True, "icon": project_icons.icon_info(slug, updated, data_dir)})
                        return

                # Personal builds and pulls on a project's own checkout (Unity workspace).
                m_proj_op = re.fullmatch(r"/api/projects/([^/]+)/(build|pull)", path)
                if method == "POST" and m_proj_op:
                    slug, op = m_proj_op.group(1), m_proj_op.group(2)
                    if slug not in cfg.projects:
                        self._send_error(404, f"Unknown project {slug}", "not_found")
                        return
                    if op == "pull":
                        body = self._read_json_body()
                        delivery.start_pull(ctx.db, cfg, slug, body.get("branch") or None)
                        self._send_json(202, {"ok": True})
                        return
                    build = delivery.start_build(ctx.db, cfg, slug, ctx.db.db_path.parent)
                    self._send_json(202, {"ok": True, "build": build})
                    return

                m_build = re.fullmatch(r"/api/builds/([^/]+)(?:/(log|confirm))?", path)
                if m_build:
                    build = ctx.db.get_build(m_build.group(1))
                    if not build:
                        self._send_error(404, "Không có bản build này", "not_found")
                        return
                    build_action = m_build.group(2)
                    if method == "GET" and build_action == "log":
                        self._send_json(200, {"ok": True, "log": delivery.read_build_log(build)})
                        return
                    if method == "POST" and build_action == "confirm":
                        body = self._read_json_body()
                        ok_ids = body.get("ok") or []
                        failed = body.get("failed") or {}
                        if not isinstance(ok_ids, list) or not isinstance(failed, dict):
                            self._send_error(400, "ok must be a list and failed an object", "bad_request")
                            return
                        res = delivery.confirm_build(
                            ctx.db,
                            cfg,
                            build["id"],
                            ok=[str(x) for x in ok_ids],
                            failed={str(k): str(v) for k, v in failed.items()},
                        )
                        ctx.wake.set()
                        self._send_json(200, {"ok": True, **res})
                        return
                    if method == "GET" and build_action is None:
                        self._send_json(200, {"ok": True, "build": build})
                        return

                # Archive of completed tasks.
                if method == "GET" and path == "/api/archive":
                    q = str((query.get("q") or [""])[0]).strip().lower()
                    ws = (query.get("workspace") or [None])[0]
                    builds = {b["id"]: b for b in ctx.db.list_builds(limit=100000)}
                    rows = []
                    for t in ctx.db.list_tasks():
                        if not t.archived_at:
                            continue
                        if ws and delivery.workspace_of(cfg.projects.get(t.project_slug)) != ws:
                            continue
                        version = (builds.get(t.build_id) or {}).get("version") if t.build_id else None
                        pname = str((cfg.projects.get(t.project_slug) or {}).get("name") or "")
                        hay = " ".join([t.id, t.title, t.project_slug, pname, version or ""]).lower()
                        if q and q not in hay:
                            continue
                        rows.append({**t.__dict__, "build_version": version})
                    rows.sort(key=lambda r: r["archived_at"] or "", reverse=True)
                    self._send_json(200, {"ok": True, "tasks": rows[:500]})
                    return
                if method == "POST" and path == "/api/archive":
                    body = self._read_json_body()
                    if body.get("task_ids"):
                        archived = delivery.archive_tasks(ctx.db, [str(x) for x in body["task_ids"]])
                    else:
                        archived = delivery.archive_done(
                            ctx.db,
                            cfg,
                            workspace=body.get("workspace") or None,
                            project_slug=body.get("project_slug") or None,
                        )
                    self._send_json(200, {"ok": True, "archived": archived})
                    return
                m_unarchive = re.fullmatch(r"/api/archive/([^/]+)/restore", path)
                if method == "POST" and m_unarchive:
                    restored = delivery.unarchive_task(ctx.db, m_unarchive.group(1))
                    self._send_json(200, {"ok": True, "task": restored.__dict__})
                    return

                # /api/tasks
                if method == "GET" and path == "/api/tasks":
                    st = (query.get("status") or [None])[0]
                    pr = (query.get("project") or [None])[0]
                    tasks = ctx.db.list_tasks(status=st, project_slug=pr)
                    self._send_json(200, {"ok": True, "tasks": [t.__dict__ for t in tasks]})
                    return

                if method == "POST" and path == "/api/tasks":
                    body = self._read_json_body()
                    raw_slugs = body.get("project_slugs")
                    if raw_slugs is None:
                        raw_slugs = [body.get("project_slug")] if body.get("project_slug") else []
                    if not isinstance(raw_slugs, list):
                        self._send_error(400, "project_slugs must be an array", "bad_request")
                        return
                    raw_deps = body.get("depends_on")
                    if raw_deps is not None and not isinstance(raw_deps, list):
                        self._send_error(400, "depends_on must be an array of task IDs", "bad_request")
                        return
                    created = create_tasks(
                        db=ctx.db,
                        cfg=cfg,
                        project_slugs=[str(x).strip() for x in raw_slugs if str(x or "").strip()],
                        title=str(body.get("title") or ""),
                        description=str(body.get("description") or ""),
                        workflow_id=str(body.get("workflow_id") or "auto"),
                        status=str(body.get("status") or TaskStatus.TODO.value),
                        base_branch=str(body.get("base_branch") or "") or None,
                        priority=int(body["priority"]) if body.get("priority") is not None else 0,
                        role_overrides=body.get("role_overrides") or {},
                        depends_on=raw_deps,
                    )
                    ctx.wake.set()
                    self._send_json(
                        201,
                        {"ok": True, "task": created[0].__dict__, "tasks": [t.__dict__ for t in created]},
                    )
                    return

                # GET /api/tasks/{id}/images/{n}: an image an agent asked the person to review
                m_img = re.fullmatch(r"/api/tasks/([^/]+)/images/(\d+)", path)
                if m_img and method == "GET":
                    img_task = ctx.db.get_task(unquote(m_img.group(1)))
                    if not img_task:
                        self._send_error(404, "Task not found", "not_found")
                        return
                    images = _task_review_images(ctx, img_task, ctx.db.list_runs(img_task.id))
                    idx = int(m_img.group(2))
                    if idx >= len(images):
                        self._send_error(404, "Image not found", "not_found")
                        return
                    img_path = Path(images[idx]["path"])
                    stat = img_path.stat()
                    want_thumb = (query.get("size") or [""])[0] == "thumb"
                    etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}-{int(want_thumb)}"'
                    cache_headers = {"Cache-Control": "private, max-age=600", "ETag": etag}
                    if self.headers.get("If-None-Match") == etag:
                        self._send_bytes(304, b"", "text/plain", extra_headers=cache_headers)
                        return
                    thumb = make_thumbnail(img_path) if want_thumb else None
                    if thumb is not None:
                        self._send_bytes(200, thumb, "image/jpeg", extra_headers=cache_headers)
                    else:
                        self._send_bytes(
                            200,
                            img_path.read_bytes(),
                            IMAGE_SUFFIXES[img_path.suffix.lower()],
                            extra_headers=cache_headers,
                        )
                    return

                # /api/tasks/{id}/...
                m_task_action = re.fullmatch(r"/api/tasks/([^/]+)(?:/(move|answer|feedback|review_again|retry|stop|resolve|open-session|agent-message))?", path)
                if m_task_action:
                    task_id = unquote(m_task_action.group(1))
                    action = m_task_action.group(2)
                    task = ctx.db.get_task(task_id)
                    if not task:
                        self._send_error(404, f"Task not found: {task_id}", "not_found")
                        return

                    if action is None:
                        if method == "GET":
                            run_records = ctx.db.list_runs(task.id)
                            runs = [r.__dict__ for r in run_records]
                            brief = build_review_brief(task, run_records)
                            brief["images"] = [
                                {k: v for k, v in img.items() if k != "path"}
                                for img in _task_review_images(ctx, task, run_records)
                            ]
                            comment_records = ctx.db.list_comments(task.id)
                            brief["attention"] = build_attention(task, run_records, comment_records, brief)
                            comments = [c.__dict__ for c in comment_records]
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "task": task.__dict__,
                                    "runs": runs,
                                    "brief": brief,
                                    "comments": comments,
                                    "spec_markdown": _read_optional_file(task.spec_path),
                                    "plan_markdown": _read_optional_file(task.plan_path),
                                },
                            )
                            return
                        if method == "PATCH":
                            body = self._read_json_body()
                            allowed = {
                                "title",
                                "description",
                                "workflow_id",
                                "base_branch",
                                "priority",
                                "role_overrides",
                                "status",
                                "depends_on",
                                "allowed_protected_paths",
                            }
                            updates = {k: v for k, v in body.items() if k in allowed}
                            if (
                                updates.get("status") == TaskStatus.DONE.value
                                and task.mr_iid
                                and task.status != TaskStatus.DONE.value
                            ):
                                # Completing a task with an MR must go through the
                                # move action, which merges the MR first.
                                self._send_error(
                                    409,
                                    "Dùng thao tác chuyển cột sang Hoàn thành để merge MR trước.",
                                    "use_move_to_merge",
                                )
                                return
                            if "depends_on" in updates and not isinstance(updates["depends_on"], list):
                                self._send_error(400, "depends_on must be an array of task IDs", "bad_request")
                                return
                            if "allowed_protected_paths" in updates:
                                try:
                                    updates["allowed_protected_paths"] = normalize_allowed_paths(
                                        updates["allowed_protected_paths"]
                                    )
                                except ValueError as exc:
                                    self._send_error(400, str(exc), "bad_request")
                                    return
                            if "workflow_id" in updates and updates["workflow_id"] not in cfg.workflows:
                                self._send_error(400, f"Unknown workflow_id: {updates['workflow_id']!r}")
                                return
                            updated = ctx.db.update_task(task.id, **updates)
                            self._send_json(200, {"ok": True, "task": updated.__dict__})
                            return
                        if method == "DELETE":
                            if task.active_run_id:
                                stop_active_run(ctx.db, ctx.orca, task, "Task deleted by human.")
                            ctx.db.delete_task(task.id)
                            self._send_json(200, {"ok": True, "deleted": True, "task_id": task.id})
                            return

                    if method == "GET" and action == "agent-message":
                        refresh = (query.get("refresh") or ["0"])[0] == "1"
                        self._send_json(200, {"ok": True, **agent_message(ctx.db, ctx.orca, task, refresh=refresh)})
                        return

                    if method == "POST" and action == "open-session":
                        # Bring the agent's chat to the front in Orca so the person answers there.
                        # Without an active run, the latest run's session (if Orca still has it).
                        run = session_run(ctx.db, task)
                        if not run or not run.session_id:
                            self._send_error(409, "Task không có phiên agent nào trong Orca.", "bad_state")
                            return
                        try:
                            state = ctx.orca.session_state(run.session_id)
                            if state.get("present") is False:
                                self._send_error(409, "Phiên chat của agent đã đóng trong Orca.", "session_closed")
                                return
                            ctx.orca.open_session(run.session_id, state.get("worktree_id"))
                        except Exception as exc:
                            self._send_error(502, f"Không mở được Orca: {exc}", "orca_error")
                            return
                        self._send_json(200, {"ok": True, "session_kind": state.get("kind")})
                        return

                    if method == "POST" and action == "resolve":
                        body = self._read_json_body()
                        answers = body.get("answers")
                        if answers is not None and not isinstance(answers, dict):
                            self._send_error(400, "answers must be an object", "bad_request")
                            return
                        updated = resolve_task(
                            db=ctx.db,
                            cfg=cfg,
                            task_id=task.id,
                            action=str(body.get("action") or ""),
                            text=str(body.get("text") or ""),
                            answers=answers,
                            gitlab=ctx.gitlab,
                            orca=ctx.orca,
                        )
                        ctx.wake.set()
                        self._send_json(200, {"ok": True, "task": updated.__dict__})
                        return

                    if method == "POST" and action == "move":
                        body = self._read_json_body()
                        updated = move_task(
                            db=ctx.db,
                            cfg=cfg,
                            task_id=task.id,
                            to_status=str(body.get("status") or ""),
                            gitlab=ctx.gitlab,
                            orca=ctx.orca,
                        )
                        ctx.wake.set()
                        self._send_json(200, {"ok": True, "task": updated.__dict__})
                        return

                    # Older single-purpose endpoints (CLI scripts, older UI builds).
                    legacy = {"answer": "answer", "feedback": "reply", "stop": "stop", "review_again": "review_again"}
                    if method == "POST" and action in legacy:
                        body = self._read_json_body()
                        if action == "review_again" and task.status != TaskStatus.BLOCKED.value:
                            self._send_error(409, "Only a blocked task can be sent to review again", "bad_state")
                            return
                        if action in ("answer", "feedback") and not str(body.get("text") or "").strip():
                            self._send_error(400, "Text is required", "bad_request")
                            return
                        if action == "stop" and not task.active_run_id:
                            # Stopping an idle task just parks it as blocked.
                            reason = str(body.get("reason") or "Stopped manually by human via Agent Swarm UI.")
                            updated = ctx.db.transition_task(task.id, TaskStatus.BLOCKED, blocked_reason=reason)
                            self._send_json(200, {"ok": True, "task": updated.__dict__})
                            return
                        updated = resolve_task(
                            db=ctx.db,
                            cfg=cfg,
                            task_id=task.id,
                            action=legacy[action],
                            text=str(body.get("text") or body.get("reason") or ""),
                            gitlab=ctx.gitlab,
                            orca=ctx.orca,
                            check_allowed=False,
                        )
                        ctx.wake.set()
                        self._send_json(200, {"ok": True, "task": updated.__dict__})
                        return

                    if method == "POST" and action == "retry":
                        body = self._read_json_body()
                        target_status = str(body.get("target_status") or TaskStatus.TODO.value)
                        if target_status not in ALL_STATUSES:
                            self._send_error(400, f"Invalid target_status: {target_status!r}")
                            return
                        task = stop_active_run(ctx.db, ctx.orca, task, "Retried by human.")
                        fields: dict[str, Any] = {"blocked_reason": None}
                        if bool(body.get("reset_counters", True)):
                            fields.update(
                                {
                                    "implement_iterations": 0,
                                    "ci_fix_attempts": 0,
                                    "review_rounds": 0,
                                    "error_hash_history": [],
                                }
                            )
                        updated = ctx.db.transition_task(task.id, target_status, **fields)
                        ctx.wake.set()
                        self._send_json(200, {"ok": True, "task": updated.__dict__})
                        return

                # /api/roles
                if method == "GET" and path == "/api/roles":
                    self._send_json(200, {"ok": True, "roles": cfg.roles})
                    return

                if method == "POST" and path == "/api/roles":
                    body = self._read_json_body()
                    role_id = str(body.get("role_id") or "").strip()
                    if not role_id:
                        self._send_error(400, "role_id is required")
                        return
                    updated_cfg = upsert_role(ctx.config_dir, role_id, body)
                    self._send_json(201, {"ok": True, "roles": updated_cfg.roles})
                    return

                if method == "POST" and path == "/api/roles/resolve":
                    body = self._read_json_body()
                    res = resolve_role(
                        cfg,
                        str(body.get("role_id") or ""),
                        workflow_id=body.get("workflow_id") or None,
                        card_overrides=body.get("card_overrides") or None,
                        implementer_provider=body.get("implementer_provider") or None,
                    )
                    self._send_json(200, {"ok": True, "resolved": res.__dict__})
                    return

                m_role_prompt = re.fullmatch(r"/api/roles/([^/]+)/prompt", path)
                if m_role_prompt:
                    role_id = unquote(m_role_prompt.group(1))
                    if method == "GET":
                        self._send_json(
                            200, {"ok": True, **read_role_prompt(ctx.root_dir, ctx.config_dir, role_id)}
                        )
                        return
                    if method == "PUT":
                        body = self._read_json_body()
                        content = str(body.get("content") if "content" in body else "")
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                **write_role_prompt(ctx.root_dir, ctx.config_dir, role_id, content),
                            },
                        )
                        return

                m_role = re.fullmatch(r"/api/roles/([^/]+)", path)
                if m_role:
                    role_id = unquote(m_role.group(1))
                    if method == "PUT":
                        body = self._read_json_body()
                        updated_cfg = upsert_role(ctx.config_dir, role_id, body)
                        self._send_json(200, {"ok": True, "roles": updated_cfg.roles})
                        return
                    if method == "DELETE":
                        updated_cfg = delete_role(ctx.config_dir, role_id)
                        self._send_json(200, {"ok": True, "roles": updated_cfg.roles})
                        return

                # GET /api/setup: first-run checks for the getting-started screen
                if method == "GET" and path == "/api/setup":
                    refresh = (query.get("refresh") or [""])[0] in ("1", "true", "yes")
                    self._send_json(200, setup_check.setup_status(cfg, ctx.orca, refresh=refresh))
                    return

                if method == "POST" and path == "/api/setup/studio":
                    body = self._read_json_body()
                    setup_check.save_studio_preset(ctx.config_dir, str(body.get("content") or ""))
                    self._send_json(200, setup_check.setup_status(load_config(ctx.config_dir), ctx.orca))
                    return

                # /api/providers
                if method == "GET" and path == "/api/providers":
                    self._send_json(200, {"ok": True, "providers": cfg.providers})
                    return

                if method == "GET" and path == "/api/providers/orca-agents":
                    agents = ctx.orca.list_installed_agents()
                    self._send_json(200, {"ok": True, "agents": agents})
                    return

                if method == "POST" and path == "/api/providers":
                    body = self._read_json_body()
                    provider_id = str(body.get("provider_id") or body.get("id") or "").strip()
                    if not provider_id:
                        self._send_error(400, "provider_id is required")
                        return
                    updated_cfg = add_provider(ctx.config_dir, provider_id, body)
                    self._send_json(201, {"ok": True, "providers": updated_cfg.providers})
                    return

                m_prov_models = re.fullmatch(r"/api/providers/([^/]+)/models", path)
                if m_prov_models and method == "GET":
                    provider_id = unquote(m_prov_models.group(1))
                    if provider_id not in cfg.providers:
                        self._send_error(404, f"Provider not found: {provider_id}", "not_found")
                        return
                    prov = cfg.providers[provider_id]
                    agent_id = str(prov.get("orca_agent") or prov.get("cli_binary") or provider_id)
                    refresh = (query.get("refresh") or [""])[0] in ("1", "true", "yes")
                    res = ctx.orca.list_agent_models(agent_id, refresh=refresh)
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "provider_id": provider_id,
                            "agent_id": agent_id,
                            **res,
                        },
                    )
                    return

                m_prov = re.fullmatch(r"/api/providers/([^/]+)", path)
                if m_prov:
                    provider_id = unquote(m_prov.group(1))
                    if method == "PUT":
                        body = self._read_json_body()
                        updated_cfg = update_provider(ctx.config_dir, provider_id, body)
                        self._send_json(200, {"ok": True, "providers": updated_cfg.providers})
                        return
                    if method == "DELETE":
                        updated_cfg = delete_provider(ctx.config_dir, provider_id)
                        self._send_json(200, {"ok": True, "providers": updated_cfg.providers})
                        return

                # /api/workflows
                if method == "GET" and path == "/api/workflows":
                    self._send_json(200, {"ok": True, "workflows": cfg.workflows})
                    return

                # /api/projects
                if method == "GET" and path == "/api/projects":
                    self._send_json(200, {"ok": True, "projects": cfg.projects})
                    return

                if method == "GET" and path == "/api/projects/orca-repos":
                    repos = ctx.orca.list_repos()
                    self._send_json(200, {"ok": True, "repos": repos})
                    return

                if method == "POST" and path == "/api/projects/inspect":
                    body = self._read_json_body()
                    local_path = str(body.get("local_path") or "").strip()
                    self._send_json(200, {"ok": True, "metadata": inspect_project_repo(local_path)})
                    return

                m_proj_meta = re.fullmatch(r"/api/projects/([^/]+)/metadata", path)
                if m_proj_meta and method == "GET":
                    slug = unquote(m_proj_meta.group(1))
                    if slug not in cfg.projects:
                        self._send_error(404, f"Project not found: {slug}", "not_found")
                        return
                    proj = cfg.projects[slug]
                    meta = inspect_project_repo(str(proj.get("local_path") or ""))
                    self._send_json(200, {"ok": True, "slug": slug, "metadata": meta})
                    return

                if method == "POST" and path == "/api/projects":
                    body = self._read_json_body()
                    slug = str(body.get("slug") or "").strip()
                    if not slug:
                        self._send_error(400, "slug is required")
                        return
                    pdata = {k: v for k, v in body.items() if k != "slug"}
                    if not str(pdata.get("branch_prefix") or "").strip():
                        pdata["branch_prefix"] = "agent/"
                    studio = load_studio(ctx.config_dir)
                    if not str(pdata.get("gitlab_host") or "").strip() and studio.get("default_gitlab_host"):
                        pdata["gitlab_host"] = studio["default_gitlab_host"]
                    meta = (
                        inspect_project_repo(
                            str(pdata.get("local_path") or ""),
                            studio.get("branch_only_ci_markers") or (),
                        )
                        if pdata.get("local_path")
                        else None
                    )
                    if meta and meta["exists"]:
                        req_type = str(pdata.get("project_type") or "").strip().lower()
                        if req_type not in ("unity", "web", "app", "general"):
                            pdata["project_type"] = meta["project_type"]
                        else:
                            pdata["project_type"] = req_type

                        if pdata["project_type"] == "unity":
                            if not pdata.get("unity_root") and meta["unity_roots"]:
                                pdata["unity_root"] = meta["unity_roots"][0]["path"]
                                if (
                                    not pdata.get("unity_version")
                                    and meta["unity_roots"][0]["unity_version"]
                                ):
                                    pdata["unity_version"] = meta["unity_roots"][0]["unity_version"]

                        if not str(pdata.get("ci_mode") or "").strip():
                            pdata["ci_mode"] = meta["recommended_ci_mode"]

                        req_branch = str(pdata.get("default_base_branch") or "").strip()
                        fallback_branch = "develop" if pdata["project_type"] == "unity" else "main"
                        if not req_branch or (
                            req_branch == "develop"
                            and "develop" not in meta["branches"]
                            and meta["recommended_base_branch"]
                        ):
                            pdata["default_base_branch"] = meta["recommended_base_branch"] or fallback_branch

                        defaults = build_default_project_guardrails(
                            str(pdata["local_path"]),
                            project_type=pdata["project_type"],
                            unity_root=str(pdata.get("unity_root") or ""),
                            branches=meta["branches"],
                        )
                        for gkey, gval in defaults.items():
                            if gkey not in pdata or pdata[gkey] is None or pdata[gkey] == []:
                                pdata[gkey] = gval
                    updated_cfg = upsert_project(ctx.config_dir, slug, pdata)
                    threading.Thread(
                        target=project_icons.refresh_auto_icons,
                        args=({slug: updated_cfg.projects[slug]}, ctx.db.db_path.parent),
                        daemon=True,
                    ).start()
                    self._send_json(
                        201,
                        {"ok": True, "projects": updated_cfg.projects, "detected": meta},
                    )
                    return

                m_proj_guard = re.fullmatch(r"/api/projects/([^/]+)/guard-meta", path)
                if m_proj_guard and method == "POST":
                    slug = unquote(m_proj_guard.group(1))
                    if slug not in cfg.projects:
                        self._send_error(404, f"Project not found: {slug}", "not_found")
                        return
                    proj = cfg.projects[slug]
                    body = self._read_json_body()
                    ptype = infer_project_type(proj)
                    is_unity = ptype == "unity"
                    diff_only = bool(body.get("diff_only", False))
                    changed_files: list[str] | None = None
                    if not is_unity and not diff_only:
                        try:
                            ls = subprocess.run(
                                ["git", "-C", str(proj["local_path"]), "ls-files"],
                                capture_output=True,
                                text=True,
                                encoding="utf-8",
                                errors="replace",
                                timeout=5,
                            )
                            if ls.returncode == 0:
                                changed_files = [
                                    ln.strip() for ln in ls.stdout.splitlines() if ln.strip()
                                ]
                        except Exception:
                            changed_files = []
                    res = run_unity_meta_guard(
                        proj["local_path"],
                        unity_root=proj.get("unity_root", ""),
                        changed_files=changed_files,
                        sensitive_paths=proj.get("sensitive_paths") or [],
                        protected_paths=proj.get("protected_paths") or [],
                        high_risk_patterns=proj.get("high_risk_patterns") or [],
                        diff_only=diff_only or (not is_unity),
                        skip_unity_meta=not is_unity,
                    )
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "project_type": ptype,
                            "passed": res.passed,
                            "stats": res.stats,
                            "errors": [e.__dict__ for e in res.errors[:100]],
                            "warnings": [w.__dict__ for w in res.warnings[:100]],
                            "high_risk_files": res.high_risk_files,
                        },
                    )
                    return

                m_proj = re.fullmatch(r"/api/projects/([^/]+)", path)
                if m_proj and method == "PUT":
                    slug = unquote(m_proj.group(1))
                    body = self._read_json_body()
                    updated_cfg = upsert_project(ctx.config_dir, slug, body)
                    self._send_json(200, {"ok": True, "projects": updated_cfg.projects})
                    return

                # /api/settings
                if method == "POST" and path == "/api/settings":
                    body = self._read_json_body()
                    if "paused" in body:
                        ctx.db.set_setting("paused", "true" if body["paused"] else "false")
                    if "auto_poll_enabled" in body:
                        ctx.db.set_setting(
                            "auto_poll_enabled", "true" if body["auto_poll_enabled"] else "false"
                        )
                    if "max_concurrent_workers" in body:
                        mc = max(1, min(16, int(body["max_concurrent_workers"])))
                        ctx.db.set_setting("max_concurrent_workers", str(mc))
                    if "setup_seen" in body:
                        ctx.db.set_setting("setup_seen", "true" if body["setup_seen"] else "false")
                    if "poll_interval_seconds" in body:
                        pi = max(5, min(3600, int(body["poll_interval_seconds"])))
                        ctx.db.set_setting("poll_interval_seconds", str(pi))
                    ctx.wake.set()
                    self._send_json(200, {"ok": True, "settings": _settings_payload(ctx.db)})
                    return

                # /api/precheck
                if method == "POST" and path == "/api/precheck":
                    actionable, details = check_actionable(
                        db=ctx.db, config_dir=ctx.config_dir, gitlab=ctx.gitlab
                    )
                    self._send_json(200, {"ok": True, **details})
                    return

                # /api/tick
                if method == "POST" and path == "/api/tick":
                    body = self._read_json_body()
                    dry_run = bool(body.get("dry_run", False))
                    async_mode = bool(body.get("async", False)) and not dry_run
                    if async_mode:
                        if not ctx.tick_lock.acquire(blocking=False):
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "started": False,
                                    "already_running": True,
                                    "tick_status": dict(ctx.tick_status),
                                },
                            )
                            return

                        def _run_bg() -> None:
                            try:
                                run_tick_with_status(ctx, source="manual")
                            except Exception:
                                pass  # already recorded in tick_status["last_error"]
                            finally:
                                ctx.tick_lock.release()

                        ctx.tick_status.update(
                            {"running": True, "source": "manual", "phase": "Đang bắt đầu nhịp..."}
                        )
                        threading.Thread(
                            target=_run_bg, name="AgentSwarm-ManualTick", daemon=True
                        ).start()
                        self._send_json(
                            202,
                            {
                                "ok": True,
                                "started": True,
                                "already_running": False,
                                "tick_status": dict(ctx.tick_status),
                            },
                        )
                        return

                    with ctx.tick_lock:
                        disp = Dispatcher(
                            db=ctx.db,
                            config=load_config(ctx.config_dir),
                            gitlab=ctx.gitlab,
                            orca=ctx.orca,
                        )
                        res = disp.tick(dry_run=dry_run)
                    self._send_json(200, {"ok": True, "result": res})
                    return

                # /api/telemetry
                if method == "GET" and path == "/api/telemetry":
                    self._send_json(200, {"ok": True, "telemetry": ctx.db.get_telemetry()})
                    return

                self._send_error(404, f"Unknown API endpoint: {method} {path}", "not_found")

            except ActionError as exc:
                status = 409 if exc.code in ("bad_state", "merge_refused") else 400
                self._send_error(status, str(exc), exc.code)
            except DeliveryError as exc:
                status = {"not_found": 404, "bad_request": 400}.get(exc.code, 409)
                self._send_error(status, str(exc), exc.code)
            except KeyError as exc:
                self._send_error(404, str(exc), "not_found")
            except (ConfigError, ValueError, json.JSONDecodeError) as exc:
                status = 409 if "active" in str(exc).lower() else 400
                self._send_error(status, str(exc), "bad_request")
            except Exception as exc:
                self._send_error(500, str(exc), "internal_error")

        def _serve_static(self, path: str) -> None:
            dist_root = ctx.web_dist.resolve()
            rel = path.lstrip("/")
            if not rel:
                rel = "index.html"

            candidate = (dist_root / rel).resolve()
            if candidate != dist_root and dist_root not in candidate.parents:
                self._send_error(403, "Forbidden path", "forbidden")
                return

            if not candidate.exists() or not candidate.is_file():
                # SPA fallback for frontend routes; return 404 for obvious asset extensions
                if Path(rel).suffix in (".js", ".css", ".png", ".svg", ".ico", ".webmanifest", ".map"):
                    self._send_error(404, f"Asset not found: {rel}", "not_found")
                    return
                candidate = dist_root / "index.html"
                if not candidate.exists():
                    fallback_html = (
                        "<!doctype html><html><body style='font-family:sans-serif;background:#0b0f17;color:#e5e7eb;padding:2rem'>"
                        "<h2>Agent Swarm API is running</h2>"
                        "<p>PWA bundle not found at <code>web/dist</code>. Run <code>pnpm run build</code> in the <code>web</code> folder.</p>"
                        "</body></html>"
                    ).encode("utf-8")
                    self._send_bytes(200, fallback_html, "text/html; charset=utf-8")
                    return

            ctype, _ = mimetypes.guess_type(str(candidate))
            if candidate.name == "manifest.webmanifest":
                ctype = "application/manifest+json"
            if not ctype:
                ctype = "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "application/manifest+json"):
                ctype = f"{ctype}; charset=utf-8"

            extra: dict[str, str] = {}
            if candidate.name in ("sw.js", "index.html", "manifest.webmanifest"):
                extra["Cache-Control"] = "no-cache"
            else:
                extra["Cache-Control"] = "public, max-age=31536000, immutable"

            self._send_bytes(200, candidate.read_bytes(), ctype, extra_headers=extra)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self._handle_api("GET", parsed.path, parse_qs(parsed.query))
            else:
                self._serve_static(parsed.path)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self._handle_api("POST", parsed.path, parse_qs(parsed.query))
            else:
                self._send_error(404, "Not found", "not_found")

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self._handle_api("PUT", parsed.path, parse_qs(parsed.query))
            else:
                self._send_error(404, "Not found", "not_found")

        def do_PATCH(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self._handle_api("PATCH", parsed.path, parse_qs(parsed.query))
            else:
                self._send_error(404, "Not found", "not_found")

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self._handle_api("DELETE", parsed.path, parse_qs(parsed.query))
            else:
                self._send_error(404, "Not found", "not_found")

    return AgentSwarmHandler


def run_tick_with_status(
    ctx: ServerContext, *, source: str, collect_only: bool = False
) -> dict[str, Any]:
    """Run one real tick and mirror its progress in ctx.tick_status.

    The caller must already hold ctx.tick_lock. Errors are recorded in
    tick_status["last_error"] and re-raised.
    """
    ctx.tick_status.update(
        {
            "running": True,
            "source": source,
            "started_at": utc_now_iso(),
            "finished_at": None,
            "phase": "Đang nhận kết quả các agent đã xong",
        }
    )

    def _on_phase(text: str) -> None:
        ctx.tick_status["phase"] = text

    try:
        disp = Dispatcher(
            db=ctx.db,
            config=load_config(ctx.config_dir),
            gitlab=ctx.gitlab,
            orca=ctx.orca,
            on_phase=_on_phase,
        )
        res = disp.tick(dry_run=False, collect_only=collect_only)
        ctx.tick_status["last_summary"] = {
            key: len(res.get(key) or [])
            for key in ("dispatched", "collected", "polled", "blocked", "skipped", "cleaned")
        }
        ctx.tick_status["last_error"] = None
        problems = [
            f"{e.get('task_id') or e.get('stage') or '?'}: {str(e.get('detail') or '')[:200]}"
            for e in (res.get("errors") or [])
            if e.get("event") != "collect_error"
        ]
        problems += [
            f"{e.get('task_id')}: không kiểm tra được GitLab ({str(e.get('detail') or '')[:200]})"
            for e in (res.get("polled") or [])
            if e.get("event") == "poll_error"
        ]
        if not collect_only:
            ctx.tick_status["problems"] = problems[:10]
        return res
    except Exception as exc:
        ctx.tick_status["last_error"] = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
        raise
    finally:
        ctx.tick_status["running"] = False
        ctx.tick_status["finished_at"] = utc_now_iso()
        ctx.tick_status["phase"] = None


class AutoPoller(threading.Thread):
    """Background fast local result collector + 0-token precheck loop."""

    FAST_COLLECT_SECONDS = 5
    # How often the Orca sessions of running agents are checked for "waiting for you".
    SESSION_WATCH_SECONDS = 15

    def __init__(self, ctx: ServerContext, stop_event: threading.Event):
        super().__init__(daemon=True, name="AgentSwarm-AutoPoller")
        self.ctx = ctx
        self.stop_event = stop_event
        self._last_checkout_trigger = float("-inf")

    # A finished checkout whose task still cannot start (e.g. provider at its cap)
    # would otherwise trigger a full tick, with GitLab calls, every few seconds.
    CHECKOUT_TRIGGER_MIN_SECONDS = 60

    def _has_collectable_run(self, auto_enabled: bool) -> bool:
        finished_checkout = getattr(self.ctx.orca, "has_finished_worktree_creation", None)
        # A finished checkout is only consumed by a full tick (dispatch); without
        # Auto-Loop a collect-only tick would see it again every few seconds.
        if (
            auto_enabled
            and finished_checkout
            and time.monotonic() - self._last_checkout_trigger >= self.CHECKOUT_TRIGGER_MIN_SECONDS
            and finished_checkout()
        ):
            self._last_checkout_trigger = time.monotonic()
            return True
        now = datetime.now(timezone.utc)
        cfg = load_config(self.ctx.config_dir)
        failures = load_collect_failures(self.ctx.db)
        for run in self.ctx.db.get_active_runs():
            if collect_backoff_active(failures, run.run_id, now):
                continue
            if run.result_path and Path(run.result_path).exists():
                return True
            task = self.ctx.db.get_task(run.task_id)
            wf = cfg.workflows.get(task.workflow_id, {}) if task else {}
            timeout_mins, max_mins = run_time_limits(wf)
            if run_timed_out(run, timeout_mins, max_mins, now=now):
                return True
        return False

    def _watch_sessions(self) -> bool:
        """Mark agents that wait for the person in their Orca chat; True when one ended."""
        if not any(r.session_id for r in self.ctx.db.get_active_runs()):
            return False
        if not self.ctx.tick_lock.acquire(blocking=False):
            return False  # a tick is running and checks the sessions itself
        try:
            disp = Dispatcher(
                db=self.ctx.db,
                config=load_config(self.ctx.config_dir),
                gitlab=self.ctx.gitlab,
                orca=self.ctx.orca,
            )
            return disp.watch_sessions()
        finally:
            self.ctx.tick_lock.release()

    def run(self) -> None:
        # Wall-clock timers: a long tick (guards, worktree creation) must not
        # delay the next full tick by another whole interval.
        last_collect_check = 0.0
        last_session_watch = 0.0
        last_full_tick = time.monotonic()
        while not self.stop_event.is_set():
            woke = self.ctx.wake.wait(1.0)
            if self.stop_event.is_set():
                return
            if woke:
                self.ctx.wake.clear()
            try:
                if self.ctx.db.is_paused():
                    last_full_tick = time.monotonic()
                    continue

                auto_enabled = self.ctx.db.is_auto_poll_enabled()
                interval = self.ctx.db.get_poll_interval_seconds()
                now = time.monotonic()

                if auto_enabled and woke:
                    # A person just created or resolved a task: start it now.
                    with self.ctx.tick_lock:
                        run_tick_with_status(self.ctx, source="auto")
                    last_full_tick = last_collect_check = time.monotonic()
                    continue

                session_ready = False
                if now - last_session_watch >= self.SESSION_WATCH_SECONDS:
                    last_session_watch = now
                    session_ready = self._watch_sessions()

                if session_ready or now - last_collect_check >= self.FAST_COLLECT_SECONDS:
                    last_collect_check = now
                    if session_ready or self._has_collectable_run(auto_enabled):
                        with self.ctx.tick_lock:
                            run_tick_with_status(
                                self.ctx, source="auto", collect_only=not auto_enabled
                            )
                        if auto_enabled:
                            # A non-collect tick also dispatched queued work.
                            last_full_tick = time.monotonic()
                        continue

                if auto_enabled and now - last_full_tick >= interval:
                    last_full_tick = now
                    actionable, _ = check_actionable(
                        db=self.ctx.db,
                        config_dir=self.ctx.config_dir,
                        gitlab=self.ctx.gitlab,
                    )
                    if actionable:
                        with self.ctx.tick_lock:
                            run_tick_with_status(self.ctx, source="auto")
                        last_full_tick = time.monotonic()
            except Exception:
                # Already recorded in tick_status["last_error"] for tick failures;
                # log anything else so it is not silently lost.
                traceback.print_exc()


def create_app_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    db_path: Path | str | None = None,
    config_dir: Path | str | None = None,
    web_dist: Path | str | None = None,
    gitlab: GitLabBridge | None = None,
    orca: OrcaBridge | None = None,
    enable_poller: bool = True,
) -> tuple[ThreadingHTTPServer, ServerContext, threading.Event]:
    resolved_cfg = Path(config_dir) if config_dir else paths.config_dir()
    resolved_db = Path(db_path) if db_path else paths.db_path()
    resolved_dist = Path(web_dist) if web_dist else paths.web_dist_dir()
    db = Database(resolved_db)
    load_config(resolved_cfg)
    delivery.mark_interrupted_builds(db)

    ctx = ServerContext(
        db=db,
        config_dir=resolved_cfg,
        root_dir=resolved_cfg.parent,
        web_dist=resolved_dist,
        gitlab=gitlab or GitLabBridge(),
        orca=orca or OrcaBridge(root_dir=resolved_cfg.parent),
        tick_lock=threading.Lock(),
        tailscale_info=_detect_tailscale_info(),
        tick_status={
            "running": False,
            "started_at": None,
            "finished_at": None,
            "phase": None,
            "last_error": None,
            "last_summary": None,
            "source": None,
            "problems": [],
        },
    )
    httpd = ThreadingHTTPServer((host, port), _make_handler(ctx))
    stop_event = threading.Event()
    if enable_poller:
        poller = AutoPoller(ctx, stop_event)
        poller.start()
    return httpd, ctx, stop_event


def begin_update(ctx: ServerContext) -> None:
    """Download the newer release and install it after the desktop app quits (in the background)."""
    status = ctx.updater.status()
    if not status["available"]:
        raise ValueError("Không có bản mới để cài.")
    if not status["can_install"]:
        raise ValueError("Bản này không tự cập nhật được: tải file cài từ trang Releases.")
    if ctx.desktop_quit is None:
        raise ValueError("Chỉ cập nhật được khi chạy bằng app desktop.")
    if status["state"] in ("downloading", "installing"):
        return
    if delivery.running_build(ctx.db):
        raise ValueError("Đang có bản build chạy. Chờ build xong rồi cập nhật.")
    quit_app = ctx.desktop_quit

    def run() -> None:
        try:
            setup = ctx.updater.download(updater.updates_dir())
            ctx.updater.install(setup, quit_app=quit_app)
        except Exception as exc:  # noqa: BLE001 - shown in the UI through updater.status()
            print(f"Update failed: {exc}", flush=True)

    threading.Thread(target=run, name="AgentSwarm-Update", daemon=True).start()


class RunningServer:
    """A started app server: the HTTP server, its context, and how to stop it."""

    def __init__(self, httpd: ThreadingHTTPServer, ctx: ServerContext, stop_event: threading.Event):
        self.httpd = httpd
        self.ctx = ctx
        self.stop_event = stop_event
        self.thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return int(self.httpd.server_port)

    def stop(self) -> None:
        self.stop_event.set()
        self.ctx.wake.set()
        agent_api = self.ctx.agent_api
        if agent_api is not None:
            agent_api.shutdown()
            agent_api.server_close()
        if self.thread is not None:
            self.httpd.shutdown()
        self.httpd.server_close()


def start_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    db_path: Path | str | None = None,
    config_dir: Path | str | None = None,
    web_dist: Path | str | None = None,
    enable_poller: bool = True,
    background: bool = False,
) -> RunningServer:
    """Create the app server and its side services; serve in a thread when `background`."""
    httpd, ctx, stop_event = create_app_server(
        host=host,
        port=port,
        db_path=db_path,
        config_dir=config_dir,
        web_dist=web_dist,
        enable_poller=enable_poller,
    )
    print(f"Agent Swarm server listening on http://{host}:{httpd.server_port}", flush=True)
    ctx.agent_api = _start_agent_api(ctx)
    threading.Thread(target=_refresh_icons, args=(ctx,), name="project-icons", daemon=True).start()
    if updater.can_self_update() and not os.environ.get("AGENT_SWARM_NO_UPDATE_CHECK"):
        ctx.updater.start_background_checks(stop_event)
    running = RunningServer(httpd, ctx, stop_event)
    if background:
        running.thread = threading.Thread(target=httpd.serve_forever, name="AgentSwarm-HTTP", daemon=True)
        running.thread.start()
    return running


def serve_forever(
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    db_path: Path | str | None = None,
    config_dir: Path | str | None = None,
    web_dist: Path | str | None = None,
    enable_poller: bool = True,
) -> None:
    running = start_server(
        host=host,
        port=port,
        db_path=db_path,
        config_dir=config_dir,
        web_dist=web_dist,
        enable_poller=enable_poller,
    )
    try:
        running.httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        running.stop()


def _refresh_icons(ctx: ServerContext) -> None:
    try:
        cfg = load_config(ctx.config_dir)
    except ConfigError:
        return
    project_icons.refresh_auto_icons(cfg.projects, ctx.db.db_path.parent)


def _start_agent_api(ctx: ServerContext) -> ThreadingHTTPServer | None:
    """Start the LAN endpoint for agents on worker machines (only when workers exist)."""
    try:
        cfg = load_config(ctx.config_dir)
    except ConfigError:
        return None
    if not has_workers(cfg.machines):
        return None
    api = agent_api_settings(cfg.machines_raw)
    try:
        server = create_agent_api_server(
            ctx.db, host=api["bind"], port=api["port"], on_result=lambda _run_id: ctx.wake.set()
        )
    except OSError as exc:
        print(f"Agent API could not listen on {api['bind']}:{api['port']}: {exc}", flush=True)
        return None
    threading.Thread(target=server.serve_forever, name="AgentSwarm-AgentAPI", daemon=True).start()
    print(
        f"Agent API for worker machines on http://{api['bind']}:{server.server_port} "
        f"(workers use {api['url'] or 'agent_api.url in machines.yaml - not set!'})",
        flush=True,
    )
    return server
