"""Core domain models, enums, and dataclasses for Agent Swarm."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TaskStatus(str, Enum):
    BACKLOG = "backlog"
    TODO = "todo"
    PLANNING = "planning"
    NEED_INPUT = "need_input"
    IN_PROGRESS = "in_progress"
    CI_RUNNING = "ci_running"
    AI_CROSS_REVIEW = "ai_cross_review"
    READY_FOR_HUMAN = "ready_for_human"
    CHANGES_REQUESTED = "changes_requested"
    # Unity tasks after the person merged them: test in the Unity Editor first,
    # then in a personal build; "done" (Hoàn tất) only after the build test.
    UNITY_TEST = "unity_test"
    IN_BUILD = "in_build"
    DONE = "done"
    BLOCKED = "blocked"


ALL_STATUSES = {s.value for s in TaskStatus}
# The task's code is merged into its base branch.
MERGED_STATUSES = {TaskStatus.UNITY_TEST.value, TaskStatus.IN_BUILD.value, TaskStatus.DONE.value}
TERMINAL_STATUSES = {TaskStatus.DONE.value, TaskStatus.BLOCKED.value}


@dataclass
class Task:
    id: str
    project_slug: str
    title: str
    description: str
    workflow_id: str
    status: str
    base_branch: str
    branch_name: str | None = None
    worktree_path: str | None = None
    worktree_selector: str | None = None
    mr_iid: int | None = None
    mr_url: str | None = None
    last_pipeline_id: int | None = None
    last_pipeline_status: str | None = None
    role_overrides: dict[str, Any] = field(default_factory=dict)
    implementer_provider: str | None = None
    reviewer_provider: str | None = None
    implement_iterations: int = 0
    ci_fix_attempts: int = 0
    review_rounds: int = 0
    error_hash_history: list[str] = field(default_factory=list)
    active_run_id: str | None = None
    active_session_id: str | None = None
    active_role: str | None = None
    active_started_at: str | None = None
    spec_path: str | None = None
    plan_path: str | None = None
    review_packet_md: str | None = None
    blocked_reason: str | None = None
    priority: int = 0
    parent_task_id: str | None = None
    depends_on: list[str] = field(default_factory=list)
    # Repo-relative protected paths this task is explicitly allowed to modify.
    allowed_protected_paths: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    # Delivery after merge (see engine/delivery.py).
    merged_at: str | None = None
    merge_commit_sha: str | None = None
    build_id: str | None = None
    pull_note: str | None = None
    archived_at: str | None = None
    # Machine that holds the task's worktree (see engine/machines.py); None = this one.
    machine: str | None = None


@dataclass
class RunRecord:
    run_id: str
    task_id: str
    role: str
    provider: str
    orca_agent: str | None
    model: str | None
    effort: str | None
    status: str
    session_id: str | None = None
    prompt_path: str | None = None
    result_path: str | None = None
    started_at: str = ""
    finished_at: str | None = None
    duration_seconds: float | None = None
    verdict: str | None = None
    summary: str | None = None
    mast_failure_tag: str | None = None
    raw_error: str | None = None
    # Set while the agent's Orca session has stopped its turn and waits for the
    # person to answer there (an interview question, a decision, a permission menu).
    waiting_since: str | None = None
    waiting_message: str | None = None
    # Time spent waiting for the person; not counted against the wall-clock timeout.
    paused_seconds: float = 0.0
    machine: str | None = None
    # Last time Orca reported the agent's turn as working; a run seen working
    # lately is not stopped by the timeout (only by the hard cap).
    last_working_at: str | None = None


@dataclass
class Comment:
    id: int
    task_id: str
    author: str
    kind: str
    body: str
    created_at: str


@dataclass
class ResolvedRole:
    role_id: str
    title: str
    permissions: str
    prompt_path: str
    provider_id: str
    vendor: str
    launch_mode: str
    orca_agent: str | None = None
    cli_binary: str | None = None
    tier: str | None = None
    model: str | None = None
    effort: str | None = None
    max_concurrent: int = 1


@dataclass
class GuardIssue:
    code: str
    severity: str  # "error" | "warning"
    path: str
    message: str


@dataclass
class GuardResult:
    passed: bool
    errors: list[GuardIssue] = field(default_factory=list)
    warnings: list[GuardIssue] = field(default_factory=list)
    high_risk_files: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    def format_summary(self) -> str:
        lines: list[str] = []
        for e in self.errors:
            lines.append(f"[ERROR:{e.code}] {e.path}: {e.message}")
        for w in self.warnings:
            lines.append(f"[WARN:{w.code}] {w.path}: {w.message}")
        return "\n".join(lines) if lines else "All guards passed."


@dataclass
class CircuitBreakerDecision:
    allowed: bool
    should_block: bool = False
    reason: str | None = None
    code: str | None = None


@dataclass
class CIStatus:
    pipeline_id: int | None
    status: str  # "running" | "pending" | "success" | "failed" | "canceled" | "none" | "unknown"
    web_url: str | None = None
    sha: str | None = None


@dataclass
class ExtractedCILog:
    summary_text: str
    error_lines: list[str]
    error_signature_hash: str
    total_raw_lines: int
    extracted_line_count: int
