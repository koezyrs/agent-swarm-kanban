"""0-Token Precheck Gate for Orca Automations (`orca automations create --precheck ...`).

Exit 0 ONLY when actionable work exists; exit 1 when idle or paused (0 AI tokens spent).
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from engine import paths
from engine.circuit_breaker import run_time_limits, run_timed_out
from engine.config_loader import load_config
from engine.db import Database
from engine.gitlab_bridge import GitLabBridge
from engine.models import TaskStatus

QUEUED_STATUSES = (
    TaskStatus.TODO.value,
    TaskStatus.PLANNING.value,
    TaskStatus.IN_PROGRESS.value,
    TaskStatus.AI_CROSS_REVIEW.value,
    TaskStatus.CHANGES_REQUESTED.value,
)


def check_actionable(
    *,
    db: Database,
    config_dir: Path | str | None = None,
    gitlab: GitLabBridge | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Return (is_actionable, details_dict) without invoking any LLM."""
    if db.is_paused():
        return False, {"actionable": False, "reason": "paused"}

    cfg = load_config(config_dir)
    reasons: list[str] = []
    now = datetime.now(timezone.utc)

    # 1. Completed result.json or timed-out active runs
    active_runs = db.get_active_runs()
    for run in active_runs:
        if run.result_path and Path(run.result_path).exists():
            reasons.append(f"completed_run:{run.run_id}")
        else:
            task = db.get_task(run.task_id)
            wf = cfg.workflows.get(task.workflow_id, {}) if task else {}
            timeout_mins, max_mins = run_time_limits(wf)
            if run_timed_out(run, timeout_mins, max_mins, now=now):
                reasons.append(f"timed_out_run:{run.run_id}")

    # 2. Queued tasks ready to dispatch under concurrency cap
    max_workers = db.get_max_concurrent_workers()
    if len(active_runs) < max_workers:
        for st in QUEUED_STATUSES:
            for t in db.list_tasks(status=st):
                if not t.active_run_id and not db.get_unmet_dependencies(t):
                    reasons.append(f"queued:{t.id}:{st}")

    # 3. GitLab CI_RUNNING or READY_FOR_HUMAN state changes
    gl = gitlab or GitLabBridge()
    for t in db.list_tasks(status=TaskStatus.CI_RUNNING.value):
        if not t.mr_iid or t.project_slug not in cfg.projects:
            continue
        proj = cfg.projects[t.project_slug]
        try:
            ci = gl.get_latest_pipeline_for_mr(proj["gitlab_host"], proj["gitlab_project_id"], t.mr_iid)
            if ci.status in ("success", "failed"):
                reasons.append(f"ci_{ci.status}:{t.id}")
        except Exception:
            pass

    for t in db.list_tasks(status=TaskStatus.READY_FOR_HUMAN.value):
        if not t.mr_iid or t.project_slug not in cfg.projects:
            continue
        proj = cfg.projects[t.project_slug]
        try:
            mr = gl.get_mr_status(proj["gitlab_host"], proj["gitlab_project_id"], t.mr_iid)
            if mr.get("state") == "merged":
                reasons.append(f"mr_merged:{t.id}")
        except Exception:
            pass

    # 4. Finished tasks whose worktree still has to be removed
    for st in (TaskStatus.DONE.value, TaskStatus.UNITY_TEST.value, TaskStatus.IN_BUILD.value):
        for t in db.list_tasks(status=st):
            if t.worktree_selector and not t.active_run_id:
                reasons.append(f"cleanup:{t.id}")
    if (db.get_setting("orphan_worktrees") or "[]") != "[]":
        reasons.append("cleanup:orphan_worktrees")

    actionable = len(reasons) > 0
    return actionable, {
        "actionable": actionable,
        "reasons": reasons,
        "active_runs": len(active_runs),
        "max_concurrent_workers": max_workers,
    }


def main(argv: list[str] | None = None) -> int:
    _ = argv
    db = Database(paths.db_path())
    actionable, details = check_actionable(db=db, config_dir=paths.config_dir())
    print(json.dumps(details, ensure_ascii=False))
    return 0 if actionable else 1


if __name__ == "__main__":
    sys.exit(main())
