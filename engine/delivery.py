"""What happens to a task after the person merges it.

Unity tasks are tested by the person in the Unity Editor first (`unity_test`),
then in a personal build made on this machine (`in_build`), and are complete
(`done`, "Hoàn tất") only after the build test. Web and app tasks are complete
right after the merge.

Everything here works on the project's own checkout (`local_path`), the folder
the person opens in Unity:
- After a merge the base branch is pulled there, fast-forward only and only when
  the folder is on that branch with no uncommitted changes.
- A build runs Unity in batch mode on that folder exactly as it is (no git
  commands), refuses to start while Unity has the project open, and puts back
  any tracked file the build itself changed (version, scripting defines).
- The tasks in a build are the merged tasks whose merge commit is part of the
  build's commit.

The dispatcher never merges: `after_merge` only records a merge that a person
made (through Agent Swarm or on GitLab).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from engine.config_loader import AgentSwarmConfig, infer_project_type
from engine.db import Database
from engine.models import Task, TaskStatus

WORKSPACES = ("unity", "web", "app")

TESTING_STATUSES = (TaskStatus.UNITY_TEST.value, TaskStatus.IN_BUILD.value)

BUILD_TIMEOUT_SECONDS = 2 * 60 * 60
PROJECT_OPS_SETTING = "project_ops"
ORPHAN_WORKTREES_SETTING = "orphan_worktrees"

_RESET_RETRIES = {"implement_iterations": 0, "ci_fix_attempts": 0, "error_hash_history": []}


class DeliveryError(ValueError):
    """A delivery action does not fit the current state (shown to the person as is)."""

    def __init__(self, message: str, code: str = "bad_state"):
        super().__init__(message)
        self.code = code


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _now_iso() -> str:
    return _now().isoformat()


# ----------------------------------------------------------------------
# Workspaces
# ----------------------------------------------------------------------


def workspace_of(project: dict[str, Any] | None) -> str:
    """Board tab of a project: unity, app (non-Unity mobile/desktop apps), or web."""
    ptype = infer_project_type(project)
    if ptype == "unity":
        return "unity"
    if ptype == "app":
        return "app"
    return "web"


def uses_build_testing(project: dict[str, Any] | None) -> bool:
    """Merged tasks wait for a test in the editor and in a build before they are complete."""
    return workspace_of(project) == "unity"


# ----------------------------------------------------------------------
# git on the project's own checkout
# ----------------------------------------------------------------------


def _git(repo: str | Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def repo_state(repo: str | Path) -> dict[str, Any]:
    """Current branch, HEAD commit and tracked files with uncommitted changes."""
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if branch.returncode != 0:
        raise DeliveryError(f"Không đọc được git ở `{repo}`: {branch.stderr.strip()[:300]}")
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    status = _git(repo, "status", "--porcelain", "--untracked-files=no").stdout
    dirty = [line[3:].strip().strip('"') for line in status.splitlines() if line.strip()]
    return {"branch": branch.stdout.strip(), "head": head, "dirty": dirty}


def is_ancestor(repo: str | Path, commit: str, of: str) -> bool:
    if not commit or not of:
        return False
    return _git(repo, "merge-base", "--is-ancestor", commit, of).returncode == 0


_repo_locks: dict[str, threading.Lock] = {}
_repo_locks_guard = threading.Lock()


def _repo_lock(path: str) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(path))
    with _repo_locks_guard:
        return _repo_locks.setdefault(key, threading.Lock())


def _set_project_op(db: Database, slug: str, kind: str, status: str, message: str) -> None:
    try:
        ops = json.loads(db.get_setting(PROJECT_OPS_SETTING) or "{}")
    except ValueError:
        ops = {}
    ops.setdefault(slug, {})[kind] = {"status": status, "message": message, "at": _now_iso()}
    db.set_setting(PROJECT_OPS_SETTING, json.dumps(ops, ensure_ascii=False))


def load_project_ops(db: Database) -> dict[str, Any]:
    try:
        return json.loads(db.get_setting(PROJECT_OPS_SETTING) or "{}")
    except ValueError:
        return {}


def pull_fast_forward(project: dict[str, Any], branch: str) -> tuple[bool, str]:
    """Bring the base branch into the project's checkout without ever overwriting work.

    Returns (pulled, message for the person).
    """
    repo = project.get("local_path")
    if not repo or not Path(repo).exists():
        return False, "Không tìm thấy thư mục project trên máy nên chưa kéo code."
    with _repo_lock(repo):
        state = repo_state(repo)
        if state["branch"] != branch:
            return False, (
                f"Thư mục project đang ở nhánh `{state['branch']}`, không phải `{branch}`, nên chưa kéo code. "
                f"Chuyển sang nhánh `{branch}` rồi bấm “Kéo code mới về”."
            )
        if state["dirty"]:
            return False, (
                f"Thư mục project có {len(state['dirty'])} file đang sửa dở chưa commit, nên chưa kéo code "
                "để không đè lên phần bạn đang làm. Commit hoặc cất đi rồi bấm “Kéo code mới về”."
            )
        fetch = _git(repo, "fetch", "origin", branch, timeout=600)
        if fetch.returncode != 0:
            return False, f"Không tải được code từ GitLab: {fetch.stderr.strip()[:300]}"
        merge = _git(repo, "merge", "--ff-only", "FETCH_HEAD", timeout=1800)
        if merge.returncode != 0:
            return False, (
                "Không kéo được vì nhánh trên máy có commit riêng chưa đẩy lên GitLab. "
                "Hãy tự gộp code (pull) rồi bấm “Kéo code mới về”."
            )
        head = _git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
        return True, f"Đã kéo code mới về thư mục project (commit {head})."


def refresh_pull_notes(db: Database, cfg: AgentSwarmConfig, slug: str) -> None:
    """Mark which merged tasks are already in the project's checkout."""
    project = cfg.projects.get(slug) or {}
    repo = project.get("local_path")
    if not repo or not Path(repo).exists():
        return
    try:
        state = repo_state(repo)
    except Exception:
        return
    for task in db.list_tasks(project_slug=slug):
        if task.status not in TESTING_STATUSES or not task.merge_commit_sha:
            continue
        if task.base_branch == state["branch"] and is_ancestor(repo, task.merge_commit_sha, state["head"]):
            if task.pull_note != PULLED_NOTE:
                db.update_task(task.id, pull_note=PULLED_NOTE)


PULLED_NOTE = "Đã có trong thư mục project."


def run_pull(db: Database, cfg: AgentSwarmConfig, slug: str, branch: str | None = None, task_id: str | None = None) -> bool:
    project = cfg.projects.get(slug) or {}
    branch = branch or project.get("default_base_branch") or "develop"
    _set_project_op(db, slug, "pull", "running", f"Đang kéo code `{branch}` về thư mục project...")
    try:
        ok, message = pull_fast_forward(project, branch)
    except Exception as exc:
        ok, message = False, f"Lỗi khi kéo code: {exc}"
    _set_project_op(db, slug, "pull", "ok" if ok else "failed", message)
    if task_id and not ok:
        db.update_task(task_id, pull_note=message)
    refresh_pull_notes(db, cfg, slug)
    return ok


def start_pull(db: Database, cfg: AgentSwarmConfig, slug: str, branch: str | None = None, task_id: str | None = None) -> None:
    threading.Thread(
        target=run_pull, args=(db, cfg, slug, branch, task_id), daemon=True, name=f"pull-{slug}"
    ).start()


# ----------------------------------------------------------------------
# After a merge
# ----------------------------------------------------------------------


def merge_sha_from_mr(mr: dict[str, Any] | None) -> str | None:
    mr = mr or {}
    return mr.get("merge_commit_sha") or mr.get("squash_commit_sha") or mr.get("sha") or None


def after_merge(
    db: Database,
    cfg: AgentSwarmConfig,
    task: Task,
    *,
    merge_sha: str | None = None,
    complete: bool = False,
    pull: bool = True,
) -> Task:
    """Move a task whose MR was merged to its next step and pull the code locally.

    Unity tasks go to "test on Unity" unless the person completes them directly
    (`complete=True`, a drag to Hoàn tất).
    """
    project = cfg.projects.get(task.project_slug) or {}
    testing = uses_build_testing(project) and not complete
    status = TaskStatus.UNITY_TEST if testing else TaskStatus.DONE
    task = db.transition_task(
        task.id,
        status,
        blocked_reason=None,
        merged_at=task.merged_at or _now_iso(),
        merge_commit_sha=merge_sha or task.merge_commit_sha,
        pull_note=None,
    )
    if pull and project.get("local_path") and project.get("auto_pull", True):
        start_pull(db, cfg, task.project_slug, task.base_branch, task.id)
    return task


# ----------------------------------------------------------------------
# Building
# ----------------------------------------------------------------------


def _ci_variables(repo: Path) -> dict[str, str]:
    ci = repo / ".gitlab-ci.yml"
    if not ci.exists():
        return {}
    try:
        data = yaml.safe_load(ci.read_text(encoding="utf-8", errors="replace")) or {}
    except yaml.YAMLError:
        return {}
    variables = data.get("variables") or {}
    return {str(k): str(v) for k, v in variables.items() if isinstance(v, (str, int, float))}


def build_settings(project: dict[str, Any]) -> dict[str, Any]:
    """How to build this project; `build:` in projects.yaml overrides what is found."""
    repo = Path(project.get("local_path") or ".")
    override = project.get("build") or {}
    if override.get("command"):
        return {
            "kind": "command",
            "command": str(override["command"]),
            "cwd": str(repo),
            "artifact_glob": override.get("artifact_glob") or "**/*.apk",
        }
    ci = _ci_variables(repo)
    unity_root = project.get("unity_root") or ci.get("UNITY_PROJECT_DIR") or ""
    project_dir = repo / unity_root if unity_root else repo
    version = project.get("unity_version")
    if not version:
        pv = project_dir / "ProjectSettings" / "ProjectVersion.txt"
        if pv.exists():
            m = re.search(r"m_EditorVersion:\s*(\S+)", pv.read_text(encoding="utf-8", errors="replace"))
            version = m.group(1) if m else None
    unity_exe = override.get("unity_exe") or ci.get("UNITY_EXE")
    if not unity_exe and version:
        unity_exe = rf"C:\Program Files\Unity\Hub\Editor\{version}\Editor\Unity.exe"
    method = override.get("method") or ci.get("UNITY_ANDROID_TEST_BUILD_METHOD")
    if not method:
        has_ci_class = bool(_git(repo, "ls-files", "*AutoBuildCI.cs").stdout.strip()) if repo.exists() else False
        method = "AutoBuildCI.BuildAndroidApk" if has_ci_class else "AutoBuild.BuildAndroidCITest"
    return {
        "kind": "unity",
        "unity_exe": unity_exe,
        "project_dir": str(project_dir),
        "method": method,
        "target": override.get("target") or "Android",
        "artifact_glob": override.get("artifact_glob") or "**/*.apk",
    }


def unity_is_open(project_dir: str | Path) -> bool:
    """Unity keeps Temp/UnityLockfile locked while the Editor has the project open."""
    lock = Path(project_dir) / "Temp" / "UnityLockfile"
    if not lock.exists():
        return False
    try:
        with open(lock, "rb"):
            return False  # a stale lock file left by a crash
    except OSError:
        return True


def _read_version(project_dir: Path) -> str | None:
    ps = project_dir / "ProjectSettings" / "ProjectSettings.asset"
    if not ps.exists():
        return None
    text = ps.read_text(encoding="utf-8", errors="replace")
    ver = re.search(r"^\s*bundleVersion:\s*(.+)$", text, re.MULTILINE)
    code = re.search(r"^\s*AndroidBundleVersionCode:\s*(\d+)", text, re.MULTILINE)
    if not ver:
        return None
    label = ver.group(1).strip()
    return f"{label} ({code.group(1)})" if code else label


def _find_artifact(roots: list[Path], pattern: str, since: float) -> str | None:
    best: tuple[float, str] | None = None
    suffix = pattern.rsplit(".", 1)[-1] if "." in pattern else "apk"
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in ("Library", "Temp", ".git", "node_modules")]
            for name in filenames:
                if not name.lower().endswith("." + suffix.lower()):
                    continue
                full = os.path.join(dirpath, name)
                if not fnmatch.fnmatch(full.replace("\\", "/"), "*" + pattern.split("**/")[-1]):
                    continue
                mtime = os.path.getmtime(full)
                if mtime >= since - 5 and (best is None or mtime > best[0]):
                    best = (mtime, full)
    return best[1] if best else None


_build_lock = threading.Lock()


def running_build(db: Database) -> dict[str, Any] | None:
    running = db.list_builds(status="running", limit=1)
    return running[0] if running else None


def _next_build_id(db: Database) -> str:
    return f"B{len(db.list_builds(limit=100000)) + 1}"


def start_build(db: Database, cfg: AgentSwarmConfig, slug: str, data_dir: Path, *, wait: bool = False) -> dict[str, Any]:
    """Start a personal build of the project's checkout as it is now.

    Raises DeliveryError when Unity has the project open, another build runs,
    or the project cannot be built.
    """
    project = cfg.projects.get(slug)
    if not project:
        raise DeliveryError(f"Không có project `{slug}`.", "not_found")
    if not uses_build_testing(project) and not (project.get("build") or {}).get("command"):
        raise DeliveryError("Project này chưa dùng luồng bản build.")
    repo = project.get("local_path")
    if not repo or not Path(repo).exists():
        raise DeliveryError("Không tìm thấy thư mục project trên máy.")
    settings = build_settings(project)
    if settings["kind"] == "unity":
        if not settings.get("unity_exe") or not Path(settings["unity_exe"]).exists():
            raise DeliveryError(
                f"Không tìm thấy Unity ({settings.get('unity_exe') or 'chưa rõ phiên bản'}). "
                "Điền `build.unity_exe` cho project trong cấu hình."
            )
        if unity_is_open(settings["project_dir"]):
            raise DeliveryError("Unity đang mở project này. Hãy tắt Unity rồi bấm Tạo bản build lại.", "unity_open")
    with _build_lock:
        busy = running_build(db)
        if busy:
            raise DeliveryError(
                f"Đang có bản build khác chạy ({busy['project_slug']}). Chờ bản đó xong rồi bấm lại.", "busy"
            )
        state = repo_state(repo)
        build_id = _next_build_id(db)
        build_dir = Path(data_dir) / "builds" / build_id
        build_dir.mkdir(parents=True, exist_ok=True)
        build = db.create_build(
            build_id=build_id,
            project_slug=slug,
            branch=state["branch"],
            commit_sha=state["head"],
            dirty_files=state["dirty"],
            log_path=str(build_dir / "build.log"),
        )
    worker = threading.Thread(
        target=_run_build, args=(db, cfg, slug, build_id, settings, state), daemon=True, name=f"build-{build_id}"
    )
    worker.start()
    if wait:
        worker.join()
        return db.get_build(build_id) or build
    return build


def _build_command(settings: dict[str, Any], log_path: str) -> tuple[list[str] | str, str]:
    if settings["kind"] == "command":
        return settings["command"], settings["cwd"]
    return (
        [
            settings["unity_exe"],
            "-batchmode",
            "-quit",
            "-projectPath",
            settings["project_dir"],
            "-buildTarget",
            settings["target"],
            "-executeMethod",
            settings["method"],
            "-logFile",
            log_path,
        ],
        settings["project_dir"],
    )


def _run_build(
    db: Database, cfg: AgentSwarmConfig, slug: str, build_id: str, settings: dict[str, Any], before: dict[str, Any]
) -> None:
    build = db.get_build(build_id) or {}
    project = cfg.projects.get(slug) or {}
    repo = Path(project.get("local_path") or ".")
    log_path = build.get("log_path") or str(repo / "agent-swarm-build.log")
    started = time.time()
    error = None
    version = None
    output = None
    try:
        cmd, cwd = _build_command(settings, log_path)
        if settings["kind"] == "command":
            with open(log_path, "w", encoding="utf-8", errors="replace") as log:
                proc = subprocess.run(cmd, cwd=cwd, shell=True, stdout=log, stderr=subprocess.STDOUT,
                                      timeout=BUILD_TIMEOUT_SECONDS)
        else:
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=BUILD_TIMEOUT_SECONDS)
        if settings["kind"] == "unity":
            version = _read_version(Path(settings["project_dir"]))
        roots = [repo / "Builds", Path(cwd) / "Builds", Path(cwd).parent / "Builds", repo]
        output = _find_artifact(list(dict.fromkeys(roots)), settings.get("artifact_glob") or "**/*.apk", started)
        if proc.returncode != 0:
            error = f"Build lỗi (mã thoát {proc.returncode}). Mở log để xem chi tiết."
        elif not output:
            error = "Build chạy xong nhưng không tìm thấy file APK mới. Mở log để xem chi tiết."
    except subprocess.TimeoutExpired:
        error = f"Build quá {BUILD_TIMEOUT_SECONDS // 60} phút nên đã bị dừng."
    except Exception as exc:
        error = f"Không chạy được build: {exc}"
    finally:
        restored = _restore_files_changed_by_build(repo, before.get("dirty") or [])

    if error:
        db.update_build(build_id, status="failed", error=error, version=version, output_path=output,
                        finished_at=_now_iso())
    else:
        db.update_build(build_id, status="succeeded", version=version, output_path=output, finished_at=_now_iso())
        assign_tasks_to_build(db, cfg, build_id)
    if restored:
        with open(log_path, "a", encoding="utf-8", errors="replace") as log:
            log.write("\n[Agent Swarm] Restored files changed by the build: " + ", ".join(restored) + "\n")


def _restore_files_changed_by_build(repo: Path, dirty_before: list[str]) -> list[str]:
    """Put back tracked files the build changed (version code, scripting defines).

    Files that already had uncommitted changes before the build are left alone.
    """
    try:
        after = repo_state(repo)["dirty"]
    except Exception:
        return []
    changed = [f for f in after if f not in set(dirty_before)]
    if changed:
        _git(repo, "checkout", "--", *changed, timeout=300)
    return changed


def assign_tasks_to_build(db: Database, cfg: AgentSwarmConfig, build_id: str) -> list[str]:
    """Merged tasks whose code is part of the build's commit move into the build."""
    build = db.get_build(build_id)
    if not build or build["status"] != "succeeded":
        return []
    project = cfg.projects.get(build["project_slug"]) or {}
    repo = project.get("local_path")
    moved: list[str] = []
    for task in db.list_tasks(status=TaskStatus.UNITY_TEST.value, project_slug=build["project_slug"]):
        if task.archived_at or task.base_branch != build.get("branch"):
            continue
        if task.merge_commit_sha:
            included = bool(repo) and is_ancestor(repo, task.merge_commit_sha, build.get("commit_sha") or "")
        else:
            # No merge commit known: trust that a task merged and pulled before the build is in it.
            included = bool(task.merged_at and task.merged_at <= build["started_at"]) and task.pull_note == PULLED_NOTE
        if included:
            db.transition_task(task.id, TaskStatus.IN_BUILD, build_id=build_id)
            moved.append(task.id)
    return moved


def mark_interrupted_builds(db: Database) -> None:
    """A server restart loses track of a running build."""
    for build in db.list_builds(status="running"):
        db.update_build(
            build["id"],
            status="failed",
            error="Agent Swarm khởi động lại trong lúc build. Hãy kiểm tra Unity đã tắt hẳn rồi tạo bản build lại.",
            finished_at=_now_iso(),
        )


def read_build_log(build: dict[str, Any], max_chars: int = 60000) -> str:
    path = build.get("log_path")
    if not path or not Path(path).exists():
        return ""
    data = Path(path).read_bytes()[-max_chars * 2 :]
    return data.decode("utf-8", errors="replace")[-max_chars:]


# ----------------------------------------------------------------------
# Confirming a build test
# ----------------------------------------------------------------------

BUILD_FAILURE_HINTS = """This feature was merged before and the owner found a problem when testing it
{where}. You work on a new branch from the base branch, which already contains the earlier merged work:
fix the problem the owner describes in the Conversation section; do not redo the feature.

Things that commonly work in the Unity Editor but fail in a player build:
- Code inside `#if UNITY_EDITOR`, `UnityEditor` APIs, `AssetDatabase` or editor-only scripts used at runtime.
- Assets loaded by path or name (`Resources.Load`, Addressables, StreamingAssets) that are not included
  in the build, or a scene missing from Build Settings.
- Scripting define symbols that differ between the editor and the test build (for example TEST_BUILD,
  TEST_NO_ADS, the ads SDK defines).
- Code stripping / IL2CPP removing types used only through reflection or serialization (add `[Preserve]`
  or a link.xml entry).
- Platform differences: Android file paths and permissions, `Application.persistentDataPath`,
  screen size and safe area, time zones, missing internet.
- Serialized references or ScriptableObjects that exist only in the editor session.
- Execution order or timing that differs on a slower device."""


def build_failure_section(db: Database, task: Task) -> str | None:
    """Prompt section for an implementer fixing a problem found while testing a merged task."""
    comments = db.list_comments(task.id)
    last = next((c for c in reversed(comments) if c.kind in ("build_failed", "merged_by_human")), None)
    if last is None or last.kind != "build_failed":
        return None
    where = "in a build on a device" if "bản build" in last.body else "in the Unity Editor"
    return BUILD_FAILURE_HINTS.format(where=where)


def _fix_branch_name(cfg: AgentSwarmConfig, db: Database, task: Task) -> str:
    from engine.dispatcher import make_branch_name  # local import: dispatcher imports this module

    project = cfg.projects.get(task.project_slug) or {}
    fresh = Task(**{**task.__dict__, "branch_name": None})
    base = make_branch_name(fresh, project.get("branch_prefix", "agent/"))
    count = sum(1 for c in db.list_comments(task.id) if c.kind == "build_failed")
    return f"{base}-fix{max(count, 1)}"


def _remember_orphan_worktree(db: Database, task: Task) -> None:
    if not task.worktree_selector:
        return
    try:
        orphans = json.loads(db.get_setting(ORPHAN_WORKTREES_SETTING) or "[]")
    except ValueError:
        orphans = []
    orphans.append(
        {"key": f"{task.id}-{len(orphans) + 1}", "task_id": task.id, "selector": task.worktree_selector,
         "path": task.worktree_path}
    )
    db.set_setting(ORPHAN_WORKTREES_SETTING, json.dumps(orphans, ensure_ascii=False))


def reopen_for_fix(db: Database, cfg: AgentSwarmConfig, task: Task, text: str) -> Task:
    """A merged task failed the person's test: the same card goes back to the AI.

    The fix gets a new branch and a new MR from the base branch, skips planning,
    and the implementer gets the person's description plus common build pitfalls.
    """
    if task.status not in TESTING_STATUSES:
        raise DeliveryError("Chỉ báo lỗi được task đang ở bước test.")
    text = (text or "").strip()
    if not text:
        raise DeliveryError("Hãy mô tả lỗi bạn gặp, bằng lời thường.", "bad_request")
    where = "bản build" if task.status == TaskStatus.IN_BUILD.value else "Unity"
    build = db.get_build(task.build_id) if task.build_id else None
    label = f" {build['version']}" if build and build.get("version") else ""
    db.add_comment(task.id, "human", "build_failed", f"Lỗi khi test trên {where}{label}: {text}")
    _remember_orphan_worktree(db, task)
    return db.transition_task(
        task.id,
        TaskStatus.CHANGES_REQUESTED,
        branch_name=_fix_branch_name(cfg, db, task),
        worktree_selector=None,
        worktree_path=None,
        mr_iid=None,
        mr_url=None,
        last_pipeline_id=None,
        last_pipeline_status=None,
        review_rounds=0,
        blocked_reason=None,
        build_id=None,
        merged_at=None,
        merge_commit_sha=None,
        pull_note=None,
        **_RESET_RETRIES,
    )


def confirm_task(db: Database, task: Task) -> Task:
    if task.status != TaskStatus.IN_BUILD.value:
        raise DeliveryError("Chỉ chốt được task đã nằm trong một bản build.")
    task = db.transition_task(task.id, TaskStatus.DONE)
    _close_build_if_settled(db, task.build_id)
    return task


def _close_build_if_settled(db: Database, build_id: str | None) -> None:
    if not build_id:
        return
    pending = [t for t in db.list_tasks(status=TaskStatus.IN_BUILD.value) if t.build_id == build_id]
    if not pending:
        db.update_build(build_id, confirmed_at=_now_iso())


def confirm_build(
    db: Database, cfg: AgentSwarmConfig, build_id: str, *, ok: list[str], failed: dict[str, str]
) -> dict[str, Any]:
    """The person tested a build: OK tasks are complete, failed ones go back to the AI."""
    build = db.get_build(build_id)
    if not build:
        raise DeliveryError(f"Không có bản build {build_id}.", "not_found")
    in_build = {t.id: t for t in db.list_tasks(status=TaskStatus.IN_BUILD.value) if t.build_id == build_id}
    unknown = [tid for tid in [*ok, *failed] if tid not in in_build]
    if unknown:
        raise DeliveryError(f"Task không thuộc bản build này: {', '.join(unknown)}. Hãy tải lại trang.")
    missing_text = [tid for tid, text in failed.items() if not str(text or "").strip()]
    if missing_text:
        raise DeliveryError(f"Hãy mô tả lỗi cho: {', '.join(missing_text)}.", "bad_request")
    for tid, text in failed.items():
        reopen_for_fix(db, cfg, in_build[tid], str(text))
    for tid in ok:
        db.transition_task(tid, TaskStatus.DONE)
    _close_build_if_settled(db, build_id)
    return {"done": list(ok), "reopened": list(failed)}


# ----------------------------------------------------------------------
# Archive
# ----------------------------------------------------------------------


def archive_tasks(db: Database, task_ids: list[str]) -> list[str]:
    archived = []
    now = _now_iso()
    for tid in task_ids:
        task = db.get_task(tid)
        if task and task.status == TaskStatus.DONE.value and not task.archived_at:
            db.update_task(tid, archived_at=now)
            archived.append(tid)
    return archived


def archive_done(db: Database, cfg: AgentSwarmConfig, *, workspace: str | None = None, project_slug: str | None = None) -> list[str]:
    ids = [
        t.id
        for t in db.list_tasks(status=TaskStatus.DONE.value, project_slug=project_slug)
        if not t.archived_at and (not workspace or workspace_of(cfg.projects.get(t.project_slug)) == workspace)
    ]
    return archive_tasks(db, ids)


def unarchive_task(db: Database, task_id: str) -> Task:
    task = db.get_task(task_id)
    if task is None:
        raise KeyError(task_id)
    return db.update_task(task_id, archived_at=None)
