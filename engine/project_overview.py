"""One project's overview: what is in progress, which builds exist, and what each build adds.

The changelog comes from Agent Swarm's own data: tasks merged into the project, grouped
by the personal build they were tested in (engine/delivery.py). Merged tasks that are
not in a build yet are "Chưa vào build". Web/app projects have no builds; their merged
tasks are grouped by day.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .db import Database
from .models import MERGED_STATUSES, Task, TaskStatus

ACTIVE_STATUSES = {
    TaskStatus.PLANNING.value,
    TaskStatus.IN_PROGRESS.value,
    TaskStatus.CI_RUNNING.value,
    TaskStatus.AI_CROSS_REVIEW.value,
    TaskStatus.CHANGES_REQUESTED.value,
}
WAITING_STATUSES = {
    TaskStatus.NEED_INPUT.value,
    TaskStatus.READY_FOR_HUMAN.value,
    TaskStatus.BLOCKED.value,
}
SUMMARY_ROLES = ("implementer", "ci_fixer", "solo_director")
MAX_SUMMARY = 400


def change_kind(task: Task) -> str:
    wf = (task.workflow_id or "").lower()
    title = (task.title or "").lower()
    if wf.startswith("bugfix") or title.startswith(("fix", "sửa", "bug")):
        return "fix"
    if wf.startswith("sdk"):
        return "sdk"
    return "feature"


def _summary(db: Database, task: Task) -> str:
    runs = [r for r in db.list_runs(task.id) if r.role in SUMMARY_ROLES and r.summary]
    if not runs:
        return ""
    text = max(runs, key=lambda r: r.finished_at or r.started_at or "").summary or ""
    text = " ".join(text.split())
    return text if len(text) <= MAX_SUMMARY else text[: MAX_SUMMARY - 1].rstrip() + "…"


def _entry(db: Database, task: Task) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "status": task.status,
        "kind": change_kind(task),
        "summary": _summary(db, task),
        "merged_at": task.merged_at,
        "mr_url": task.mr_url,
        "archived": bool(task.archived_at),
    }


def _day(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d")
    except ValueError:
        return iso[:10]


def project_overview(db: Database, slug: str, project: dict[str, Any]) -> dict[str, Any]:
    tasks = db.list_tasks(project_slug=slug)
    merged = [t for t in tasks if t.status in MERGED_STATUSES or t.merged_at]
    builds = db.list_builds(project_slug=slug, limit=100)

    by_build: dict[str, list[Task]] = {}
    unbuilt: list[Task] = []
    for t in merged:
        if t.build_id:
            by_build.setdefault(t.build_id, []).append(t)
        elif t.status == TaskStatus.UNITY_TEST.value:
            unbuilt.append(t)

    build_rows = []
    for b in builds:
        items = sorted(by_build.get(b["id"], []), key=lambda t: t.merged_at or "")
        build_rows.append(
            {
                "id": b["id"],
                "status": b["status"],
                "version": b.get("version"),
                "branch": b.get("branch"),
                "commit_sha": b.get("commit_sha"),
                "started_at": b.get("started_at"),
                "finished_at": b.get("finished_at"),
                "confirmed_at": b.get("confirmed_at"),
                "error": b.get("error"),
                "has_output": bool(b.get("output_path")),
                "tasks": [_entry(db, t) for t in items],
            }
        )

    # Web/app projects (no builds): merged tasks grouped by day.
    days: dict[str, list[Task]] = {}
    for t in merged:
        if not t.build_id and t not in unbuilt:
            days.setdefault(_day(t.merged_at or t.updated_at), []).append(t)
    day_rows = [
        {"day": day, "tasks": [_entry(db, t) for t in sorted(items, key=lambda t: t.merged_at or "")]}
        for day, items in sorted(days.items(), reverse=True)
    ]

    live = [t for t in tasks if not t.archived_at]
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    stats = {
        "active": sum(1 for t in live if t.status in ACTIVE_STATUSES),
        "waiting": sum(1 for t in live if t.status in WAITING_STATUSES),
        "queued": sum(1 for t in live if t.status in (TaskStatus.TODO.value, TaskStatus.BACKLOG.value)),
        "testing": sum(1 for t in live if t.status in (TaskStatus.UNITY_TEST.value, TaskStatus.IN_BUILD.value)),
        "merged_week": sum(1 for t in merged if (t.merged_at or "") >= week_ago),
        "merged_total": len(merged),
        "builds": len(builds),
    }
    return {
        "slug": slug,
        "stats": stats,
        "builds": build_rows,
        "unbuilt": [_entry(db, t) for t in sorted(unbuilt, key=lambda t: t.merged_at or "")],
        "merged_by_day": day_rows,
    }
