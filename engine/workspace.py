"""Getting a task worktree ready for an agent, on this machine or on a worker.

- `prepare_script`: before each agent run, keep Agent Swarm's own files out of git,
  give Unity the scripting defines CI adds at build time (a fresh worktree does
  not compile without them), and bring the worktree up to the pushed branch.
- `bee_cleanup_script`: drop Library/Bee after a run (player builds put 15 GB there).
- `prepare_guard_checkout`: a light checkout on this machine (no LFS content) of a
  branch an agent pushed from a worker, so the Layer 2A guards can read it.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from engine.config_loader import infer_project_type
from engine.orca_bridge import REMOTE_WORK_DIR

DEFINE_KEY_PREFERENCE = ("UNITY_ANDROID_TEST_DEFINES",)


def _ps_quote(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def ci_defines(project: dict[str, Any], ci_variables: dict[str, str]) -> str:
    """Scripting defines CI passes to Unity, `;`-separated ('' = none).

    `unity_defines` in projects.yaml wins; otherwise the test build's defines from
    the repo's .gitlab-ci.yml variables.
    """
    explicit = project.get("unity_defines")
    if explicit is not None:
        return ";".join(explicit) if isinstance(explicit, list) else str(explicit)
    for key in DEFINE_KEY_PREFERENCE:
        if ci_variables.get(key, "").strip():
            return ci_variables[key].strip()
    for key, value in ci_variables.items():
        if key.endswith("_TEST_DEFINES") and value.strip():
            return value.strip()
    return ""


def prepare_script(
    project: dict[str, Any],
    *,
    branch: str | None,
    defines: str,
    remote: bool,
) -> str:
    """PowerShell run inside the worktree before an agent starts. Never fails hard."""
    unity_root = str(project.get("unity_root") or "").strip().strip("/\\")
    lines = ["$ErrorActionPreference = 'Continue'"]
    excludes: list[str] = []
    if remote:
        excludes.append(f"/{REMOTE_WORK_DIR}/")
        lines.append(f"New-Item -ItemType Directory -Force {_ps_quote(REMOTE_WORK_DIR)} | Out-Null")
    rsp = f"{unity_root}/Assets/csc.rsp" if unity_root else "Assets/csc.rsp"
    is_unity = infer_project_type(project) == "unity"
    if is_unity and defines:
        excludes += [f"/{rsp}", f"/{rsp}.meta"]
    if excludes:
        lines.append("$hqExclude = git rev-parse --git-path info/exclude")
        lines.append("New-Item -ItemType Directory -Force (Split-Path $hqExclude) | Out-Null")
        lines.append("$hqHave = @(if (Test-Path $hqExclude) { Get-Content $hqExclude })")
        for entry in excludes:
            lines.append(
                f"if ($hqHave -notcontains {_ps_quote(entry)}) {{ Add-Content -Path $hqExclude -Value {_ps_quote(entry)} }}"
            )
    if is_unity and defines:
        # A csc.rsp the project tracks itself is left alone.
        lines.append(f"git ls-files --error-unmatch {_ps_quote(rsp)} 2>$null | Out-Null")
        lines.append(
            "if ($LASTEXITCODE -ne 0) { "
            f"Set-Content -Path {_ps_quote(rsp)} -Value {_ps_quote('-define:' + defines)} -Encoding ascii; "
            "'csc.rsp written' }"
        )
    if branch:
        # Pick up commits pushed from elsewhere (auto-revert on the main machine, or
        # the same task run earlier on another worker). Fast-forward only.
        lines.append(f"git fetch origin {_ps_quote(branch)} 2>&1 | Out-Null")
        lines.append("if ($LASTEXITCODE -eq 0) { git merge --ff-only FETCH_HEAD 2>&1 | Select-Object -Last 1 }")
    lines.append("'prepared'")
    return "; ".join(lines)


def bee_cleanup_script(project: dict[str, Any]) -> str | None:
    unity_root = str(project.get("unity_root") or "").strip().strip("/\\")
    if infer_project_type(project) != "unity":
        return None
    bee = f"{unity_root}/Library/Bee" if unity_root else "Library/Bee"
    return f"Remove-Item -LiteralPath {_ps_quote(bee)} -Recurse -Force -ErrorAction SilentlyContinue; 'bee removed'"


# ----------------------------------------------------------------------
# Guard checkout for tasks on worker machines
# ----------------------------------------------------------------------


class GuardCheckoutError(RuntimeError):
    pass


def _git(repo: Path, *args: str, timeout: int = 600) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_LFS_SKIP_SMUDGE": "1", "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def guard_checkout_path(data_dir: Path, project_slug: str) -> Path:
    return Path(data_dir) / "guard" / project_slug


def prepare_guard_checkout(
    project: dict[str, Any],
    project_slug: str,
    *,
    branch: str,
    base_branch: str,
    data_dir: Path,
) -> Path:
    """Check the pushed `branch` out in a reusable worktree of the project's own clone.

    LFS files stay pointers (GIT_LFS_SKIP_SMUDGE), which is all the guards need, so
    the checkout is small. The worktree sits on a local `branch` so the protected
    file auto-revert can commit and push from it.
    """
    repo = Path(project["local_path"])
    path = guard_checkout_path(data_dir, project_slug)
    fetch = _git(
        repo,
        "fetch",
        "origin",
        f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
        f"+refs/heads/{base_branch}:refs/remotes/origin/{base_branch}",
        timeout=600,
    )
    if fetch.returncode != 0:
        raise GuardCheckoutError(f"git fetch {branch} failed: {(fetch.stderr or fetch.stdout).strip()[:300]}")
    if not (path / ".git").exists():
        _git(repo, "worktree", "prune")
        path.parent.mkdir(parents=True, exist_ok=True)
        add = _git(repo, "worktree", "add", "--detach", str(path), f"origin/{base_branch}", timeout=1800)
        if add.returncode != 0:
            raise GuardCheckoutError(f"git worktree add failed: {(add.stderr or add.stdout).strip()[:300]}")
    previous = _git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    checkout = _git(path, "checkout", "-f", "-B", branch, f"origin/{branch}", timeout=1800)
    if checkout.returncode != 0:
        raise GuardCheckoutError(f"git checkout {branch} failed: {(checkout.stderr or checkout.stdout).strip()[:300]}")
    _git(path, "clean", "-fdq")
    prefix = str(project.get("branch_prefix") or "agent/")
    if previous and previous not in ("HEAD", branch) and previous.startswith(prefix):
        _git(path, "branch", "-D", previous)  # the previous task's branch, only here
    return path
