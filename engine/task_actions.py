"""Everything a person can do to a task, in one place.

The web UI ("Cần bạn" inbox, board, task drawer) and the CLI all call
`resolve_task`, so a person's action always has the same effect: it stops a
running agent first when needed, resets the right retry budgets and moves the
task to the step that runs next.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from engine.config_loader import AgentSwarmConfig
from engine.db import Database
from engine.delivery import (
    TESTING_STATUSES,
    DeliveryError,
    _remember_orphan_worktree,
    after_merge,
    confirm_task,
    merge_sha_from_mr,
    reopen_for_fix,
)
from engine.models import Task, TaskStatus
from engine.review_brief import (
    allowed_actions,
    build_attention,
    format_answers,
    latest_questions,
)

RESOLVE_ACTIONS = (
    "move_machine",
    "answer",
    "reply",
    "continue_fix",
    "request_changes",
    "review_again",
    "approve_without_review",
    "merge",
    "rerun",
    "restart",
    "start",
    "stop",
    "build_ok",
    "build_failed",
)

# Actions that are valid whatever the task is waiting for.
ALWAYS_ALLOWED = {"restart", "stop", "start"}
# Actions on a merged task under test; they check the task's status themselves.
TESTING_ACTIONS = {"build_ok", "build_failed"}

PLANNING_ROLES = ("researcher", "planner", "solo_director")

# Columns a person may drag a card to. Every other status is reached through the
# workflow itself, so a manual move cannot fight with an agent's result.
MOVE_TARGETS = (TaskStatus.BACKLOG.value, TaskStatus.TODO.value, TaskStatus.DONE.value)


class ActionError(ValueError):
    """A person's action is not allowed in the task's current state."""

    def __init__(self, message: str, code: str = "bad_state"):
        super().__init__(message)
        self.code = code


_CLEAR_ACTIVE = {
    "active_run_id": None,
    "active_session_id": None,
    "active_role": None,
    "active_started_at": None,
}

_RESET_RETRIES = {
    "implement_iterations": 0,
    "ci_fix_attempts": 0,
    "error_hash_history": [],
}


def one_review_left(cfg: AgentSwarmConfig, task: Task) -> int:
    """review_rounds value that leaves exactly one review round (never raises it)."""
    workflow = cfg.workflows.get(task.workflow_id, {}) or {}
    max_rev = int(workflow.get("max_review_rounds", 2))
    return min(task.review_rounds, max(max_rev - 1, 0))


def stop_active_run(db: Database, orca: Any, task: Task, reason: str) -> Task:
    """Stop the agent working on the task (record and terminal) and clear it."""
    if not task.active_run_id:
        return task
    run = db.get_run(task.active_run_id)
    if run is not None and run.status == "running":
        db.finish_run(run.run_id, status="stopped", summary=reason, mast_failure_tag="human_stopped")
    closer = getattr(orca, "close_agent_terminal", None) if orca is not None else None
    if closer and task.active_session_id:
        try:
            closer(task.active_session_id)
        except Exception:
            pass
    return db.update_task(task.id, **_CLEAR_ACTIVE)


def _workflow_plans(cfg: AgentSwarmConfig, task: Task) -> bool:
    workflow = cfg.workflows.get(task.workflow_id, {}) or {}
    stages = workflow.get("stages") or []
    return any(r in stages for r in PLANNING_ROLES) and not workflow.get("skip_planning")


def _rerun_status(cfg: AgentSwarmConfig, db: Database, task: Task) -> str:
    """The status that makes the dispatcher run again the step that stopped."""
    runs = db.list_runs(task.id)
    last = runs[-1] if runs else None
    if last is None:
        return TaskStatus.TODO.value
    if last.role in PLANNING_ROLES:
        return TaskStatus.PLANNING.value
    if last.role == "reviewer":
        return TaskStatus.AI_CROSS_REVIEW.value
    return TaskStatus.IN_PROGRESS.value


def _fix_status(cfg: AgentSwarmConfig, task: Task) -> str:
    """Where a person's reply goes: back to planning when no plan exists yet."""
    if not task.spec_path and _workflow_plans(cfg, task):
        return TaskStatus.PLANNING.value
    return TaskStatus.CHANGES_REQUESTED.value


def merge_task(db: Database, cfg: AgentSwarmConfig, gitlab: Any, task: Task) -> tuple[bool, str]:
    """Merge the task's MR because a person approved it. Returns (ok, message)."""
    if not task.mr_iid:
        return True, "no merge request"
    project = cfg.projects.get(task.project_slug) or {}
    host, pid = project.get("gitlab_host"), project.get("gitlab_project_id")
    if not host or not pid:
        return False, f"Project {task.project_slug} chưa cấu hình GitLab, không merge được MR !{task.mr_iid}."
    try:
        mr = gitlab.get_mr_status(host, pid, task.mr_iid)
    except Exception as exc:
        return False, f"Không đọc được MR !{task.mr_iid}: {exc}"
    if mr.get("state") == "merged":
        db.update_task(task.id, merge_commit_sha=merge_sha_from_mr(mr) or task.merge_commit_sha)
        return True, "already merged"
    if task.status != TaskStatus.READY_FOR_HUMAN.value:
        return False, (
            f"MR !{task.mr_iid} chưa merge. Chỉ merge được khi task đang chờ bạn duyệt cuối."
        )
    try:
        merged = gitlab.merge_mr_on_human_approval(host, pid, task.mr_iid)
    except Exception as exc:
        detail = str(exc)[:500]
        db.add_comment(
            task.id,
            "agent-swarm",
            "merge_failed",
            f"Không merge được MR !{task.mr_iid}: {detail}\nTask vẫn chờ bạn duyệt cuối.",
        )
        return False, f"Không merge được MR !{task.mr_iid}: {detail}"
    target = merged.get("target_branch") or task.base_branch
    sha = merge_sha_from_mr(merged)
    if not merged.get("merge_commit_sha") and not merged.get("squash_commit_sha"):
        # GitLab fills the merge commit in a moment after the merge call returns.
        try:
            sha = merge_sha_from_mr(gitlab.get_mr_status(host, pid, task.mr_iid)) or sha
        except Exception:
            pass
    db.update_task(task.id, merge_commit_sha=sha)
    db.add_comment(
        task.id,
        "agent-swarm",
        "merged_by_human",
        f"Đã merge MR !{task.mr_iid} vào `{target}` theo thao tác của bạn. Worktree sẽ được dọn sau đó.",
    )
    return True, "merged"


def _compose_text(db: Database, task: Task, text: str, answers: dict[str, Any] | None) -> str:
    parts = []
    if answers:
        formatted = format_answers(latest_questions(db.list_runs(task.id)), answers)
        if formatted:
            parts.append("Lựa chọn của người dùng:\n" + formatted)
    if text.strip():
        parts.append(text.strip())
    return "\n\n".join(parts)


def resolve_task(
    *,
    db: Database,
    cfg: AgentSwarmConfig,
    task_id: str,
    action: str,
    text: str = "",
    answers: dict[str, Any] | None = None,
    gitlab: Any = None,
    orca: Any = None,
    check_allowed: bool = True,
) -> Task:
    """Apply one person's action to a task and return the updated task.

    Raises ActionError when the action does not fit the task's state, KeyError when
    the task does not exist.
    """
    task = db.get_task(task_id)
    if task is None:
        raise KeyError(f"Task not found: {task_id}")
    if action not in RESOLVE_ACTIONS:
        raise ActionError(f"Unknown action: {action!r}", "bad_request")
    text = str(text or "")

    if action in TESTING_ACTIONS:
        try:
            if action == "build_ok":
                return confirm_task(db, task)
            return reopen_for_fix(db, cfg, task, _compose_text(db, task, text, answers))
        except DeliveryError as exc:
            raise ActionError(str(exc), exc.code) from exc

    if check_allowed and action not in ALWAYS_ALLOWED:
        attention = build_attention(task, db.list_runs(task.id), db.list_comments(task.id))
        if action not in allowed_actions(attention):
            raise ActionError(
                "Thao tác này không còn phù hợp với trạng thái hiện tại của task. Hãy tải lại trang."
            )

    if action == "stop":
        if not task.active_run_id:
            raise ActionError("Task không có agent nào đang chạy.")
        reason = text.strip() or "Stopped manually by human via Agent Swarm UI."
        stop_active_run(db, orca, task, reason)
        return db.transition_task(task.id, TaskStatus.BLOCKED, blocked_reason=reason)

    if action == "start":
        if task.status != TaskStatus.BACKLOG.value:
            raise ActionError("Chỉ bắt đầu được task đang ở Backlog.")
        return db.transition_task(task.id, TaskStatus.TODO)

    # Every other action replaces whatever the agent was doing.
    task = stop_active_run(db, orca, task, f"Replaced by human action: {action}")

    if action == "restart":
        db.add_comment(task.id, "human", "restart", "Làm lại task từ đầu.")
        return db.transition_task(
            task.id,
            TaskStatus.TODO,
            blocked_reason=None,
            review_rounds=0,
            **_RESET_RETRIES,
        )

    if action == "merge":
        ok, info = merge_task(db, cfg, gitlab, task)
        if not ok:
            raise ActionError(info, "merge_refused")
        # Unity tasks go on to the test in Unity and in a build; others are complete.
        return after_merge(db, cfg, db.get_task(task.id) or task)

    if action == "answer":
        body = _compose_text(db, task, text, answers)
        if not body:
            raise ActionError("Hãy nhập câu trả lời.", "bad_request")
        db.add_comment(task.id, "human", "clarification_answer", body)
        return db.transition_task(task.id, TaskStatus.PLANNING, blocked_reason=None)

    if action in ("reply", "request_changes", "continue_fix"):
        body = _compose_text(db, task, text, answers)
        if action == "continue_fix":
            body = "Sửa tiếp các điểm reviewer còn nêu ở vòng review gần nhất." + (
                f"\n\n{body}" if body else ""
            )
        if not body:
            raise ActionError("Hãy nhập nội dung gửi cho AI.", "bad_request")
        db.add_comment(task.id, "human", "human_feedback", body)
        return db.transition_task(
            task.id,
            _fix_status(cfg, task),
            blocked_reason=None,
            last_pipeline_status=None,
            # The fix a person asked for always gets one more cross-vendor review.
            review_rounds=one_review_left(cfg, task),
            **_RESET_RETRIES,
        )

    if action == "review_again":
        db.add_comment(task.id, "human", "review_again", "Yêu cầu AI review lại bản sửa mới nhất.")
        return db.transition_task(
            task.id,
            TaskStatus.AI_CROSS_REVIEW,
            blocked_reason=None,
            review_rounds=one_review_left(cfg, task),
        )

    if action == "approve_without_review":
        db.add_comment(
            task.id,
            "human",
            "skip_review",
            "Bỏ qua phần review AI còn lại; người dùng tự duyệt cuối.",
        )
        return db.transition_task(task.id, TaskStatus.READY_FOR_HUMAN, blocked_reason=None)

    if action == "move_machine":
        # The old machine is away: forget its worktree (removed once it is back) and
        # start over on another machine from what was pushed to the task branch.
        _remember_orphan_worktree(db, task)
        db.add_comment(task.id, "human", "move_machine", "Chạy lại task trên máy khác.")
        return db.transition_task(
            task.id,
            _rerun_status(cfg, db, task),
            blocked_reason=None,
            machine=None,
            worktree_selector=None,
            worktree_path=None,
            review_rounds=one_review_left(cfg, task),
            **_RESET_RETRIES,
        )

    if action == "rerun":
        if text.strip():
            db.add_comment(task.id, "human", "human_feedback", text.strip())
        return db.transition_task(
            task.id,
            _rerun_status(cfg, db, task),
            blocked_reason=None,
            review_rounds=one_review_left(cfg, task),
            **_RESET_RETRIES,
        )

    raise ActionError(f"Unhandled action: {action}", "bad_request")


def move_task(
    *,
    db: Database,
    cfg: AgentSwarmConfig,
    task_id: str,
    to_status: str,
    gitlab: Any = None,
    orca: Any = None,
) -> Task:
    """A drag on the board. Only queue moves and the final merge are allowed."""
    task = db.get_task(task_id)
    if task is None:
        raise KeyError(f"Task not found: {task_id}")
    if to_status not in MOVE_TARGETS:
        raise ActionError(
            "Chỉ kéo được thẻ giữa Backlog/Chờ làm, hoặc sang Xong khi đang chờ duyệt cuối. "
            "Các bước khác do AI tự chuyển; hãy mở thẻ để thao tác.",
            "bad_request",
        )
    if to_status == task.status:
        return task
    if task.status in TESTING_STATUSES and to_status != TaskStatus.DONE.value:
        raise ActionError(
            "Task này đã merge. Nếu nó lỗi, bấm “Báo lỗi” trên thẻ để AI sửa tiếp.",
            "bad_request",
        )
    if task.status in TESTING_STATUSES:
        # Completing a merged task without (more) testing.
        build_id = task.build_id
        task = db.transition_task(task.id, TaskStatus.DONE, blocked_reason=None)
        if build_id:
            from engine.delivery import _close_build_if_settled

            _close_build_if_settled(db, build_id)
        return task
    if to_status == TaskStatus.DONE.value:
        # merge_task refuses an open MR outside final review and accepts one that
        # was already merged on GitLab.
        ok, info = merge_task(db, cfg, gitlab, task)
        if not ok:
            raise ActionError(info, "merge_refused")
        task = stop_active_run(db, orca, task, "Marked done by human.")
        if task.mr_iid:
            # A drag to Hoàn tất completes the task without the test steps.
            return after_merge(db, cfg, db.get_task(task.id) or task, complete=True)
        return db.transition_task(task.id, TaskStatus.DONE, blocked_reason=None)
    # Back to the queue: the agent stops, retry budgets start over.
    task = stop_active_run(db, orca, task, "Moved back to the queue by human.")
    return db.transition_task(task.id, to_status, blocked_reason=None, **_RESET_RETRIES)


# ----------------------------------------------------------------------
# Creating tasks
# ----------------------------------------------------------------------

_BUGFIX_WORDS = ("fix", "bug", "lỗi", "sửa lỗi", "hotfix", "crash", "tweak", "chỉnh thông số")
_SDK_WORDS = ("sdk", "mediation", "upgrade", "nâng cấp", "target api", "targetsdk", "admob", "applovin")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").lower()


def infer_workflow(cfg: AgentSwarmConfig, project_slug: str, title: str, description: str = "") -> str:
    """Pick a workflow from the words in the title, falling back to feature-mechanic."""
    workflows = cfg.workflows
    project = cfg.projects.get(project_slug) or {}
    title_text = _fold(title)
    is_unity = str(project.get("project_type") or "unity") == "unity"

    def has_any(words: tuple[str, ...]) -> bool:
        return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", title_text) for w in words)

    if "bugfix-fast" in workflows and has_any(_BUGFIX_WORDS):
        return "bugfix-fast"
    if is_unity and "sdk-upgrade" in workflows and has_any(_SDK_WORDS):
        return "sdk-upgrade"
    if "feature-mechanic" in workflows:
        return "feature-mechanic"
    return next(iter(workflows), "feature-mechanic")


def create_tasks(
    *,
    db: Database,
    cfg: AgentSwarmConfig,
    project_slugs: list[str],
    title: str,
    description: str = "",
    workflow_id: str | None = None,
    status: str = TaskStatus.TODO.value,
    base_branch: str | None = None,
    priority: int = 0,
    role_overrides: dict[str, Any] | None = None,
    depends_on: list[str] | None = None,
) -> list[Task]:
    """Create the same task for one or more projects."""
    title = (title or "").strip()
    if not title:
        raise ActionError("Hãy nhập tiêu đề.", "bad_request")
    slugs = [s for s in dict.fromkeys(project_slugs or []) if s]
    if not slugs:
        raise ActionError("Hãy chọn ít nhất một project.", "bad_request")
    unknown = [s for s in slugs if s not in cfg.projects]
    if unknown:
        raise ActionError(f"Unknown project_slug: {unknown[0]!r}", "bad_request")
    if status not in (TaskStatus.TODO.value, TaskStatus.BACKLOG.value):
        raise ActionError(f"Invalid status for a new task: {status!r}", "bad_request")
    wf_requested = (workflow_id or "auto").strip()
    if wf_requested != "auto" and wf_requested not in cfg.workflows:
        raise ActionError(f"Unknown workflow_id: {wf_requested!r}", "bad_request")
    if base_branch and len(slugs) > 1:
        raise ActionError("Chỉ chọn được nhánh gốc khi giao cho một project.", "bad_request")

    created: list[Task] = []
    for slug in slugs:
        wf = wf_requested if wf_requested != "auto" else infer_workflow(cfg, slug, title, description)
        created.append(
            db.create_task(
                project_slug=slug,
                title=title,
                description=description or "",
                workflow_id=wf,
                status=status,
                base_branch=base_branch or cfg.projects[slug]["default_base_branch"],
                role_overrides=role_overrides or {},
                priority=priority,
                depends_on=depends_on,
            )
        )
    return created
