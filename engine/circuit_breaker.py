"""Layer 4 Fail-Closed Circuit Breakers and Dead-Loop Cycle Detector."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from engine.models import CircuitBreakerDecision, Task


def detect_error_cycle(hash_history: list[str]) -> str | None:
    """Detect duplicate consecutive errors (A, A) or alternating oscillation (A, B, A, B)."""
    if len(hash_history) >= 2 and hash_history[-1] == hash_history[-2]:
        return "duplicate_error_cycle"
    if (
        len(hash_history) >= 4
        and hash_history[-1] == hash_history[-3]
        and hash_history[-2] == hash_history[-4]
        and hash_history[-1] != hash_history[-2]
    ):
        return "oscillating_error_cycle"
    return None


def is_run_timed_out(
    started_at_iso: str | None,
    timeout_minutes: int,
    *,
    now: datetime | None = None,
) -> bool:
    if not started_at_iso:
        return False
    try:
        started = datetime.fromisoformat(started_at_iso)
    except ValueError:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    ref_now = now or datetime.now(timezone.utc)
    elapsed_seconds = (ref_now - started).total_seconds()
    return elapsed_seconds >= timeout_minutes * 60


DEFAULT_TIMEOUT_MINUTES = 25
DEFAULT_MAX_RUN_MINUTES = 240
# An agent Orca saw working this recently is still making progress.
WORKING_GRACE_SECONDS = 5 * 60


def run_time_limits(workflow: dict[str, Any] | None) -> tuple[int, int]:
    """(timeout, hard cap) in minutes for runs of a workflow.

    `wall_clock_timeout_minutes` is the time after which a run is stopped unless
    its agent is still working; `max_run_minutes` stops it even then.
    """
    wf = workflow or {}
    timeout = int(wf.get("wall_clock_timeout_minutes", DEFAULT_TIMEOUT_MINUTES))
    cap = int(wf.get("max_run_minutes", DEFAULT_MAX_RUN_MINUTES))
    return timeout, max(cap, timeout)


def _active_seconds(run: Any, now: datetime) -> float | None:
    try:
        started = datetime.fromisoformat(run.started_at)
    except (TypeError, ValueError):
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    paused = float(getattr(run, "paused_seconds", 0) or 0)
    return (now - started).total_seconds() - paused


def _seconds_since_working(run: Any, now: datetime) -> float | None:
    raw = getattr(run, "last_working_at", None)
    if not raw:
        return None
    try:
        seen = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return (now - seen).total_seconds()


def run_timeout_kind(
    run: Any, timeout_minutes: int, max_minutes: int | None = None, *, now: datetime | None = None
) -> str | None:
    """Why a run should be stopped: "max" (hard cap), "idle" (past the timeout and
    not seen working lately) or None.

    Time spent waiting for the person is not counted, and a run whose agent is
    waiting for an answer in its Orca session never times out: the person may
    take hours to answer an interview question.
    """
    if getattr(run, "waiting_since", None):
        return None
    ref_now = now or datetime.now(timezone.utc)
    active = _active_seconds(run, ref_now)
    if active is None:
        return None
    cap = max(max_minutes or timeout_minutes, timeout_minutes)
    if active >= cap * 60:
        return "max"
    if active < timeout_minutes * 60:
        return None
    since_working = _seconds_since_working(run, ref_now)
    if since_working is not None and since_working < WORKING_GRACE_SECONDS:
        return None  # still working: give it time, up to the hard cap
    return "idle"


def run_timed_out(
    run: Any, timeout_minutes: int, max_minutes: int | None = None, *, now: datetime | None = None
) -> bool:
    return run_timeout_kind(run, timeout_minutes, max_minutes, now=now) is not None


def evaluate_circuit_breaker(
    *,
    task: Task,
    next_role: str,
    workflow: dict[str, Any],
    paused: bool,
    global_active_runs: int,
    max_concurrent_workers: int,
    provider_active_runs: int,
    provider_max_concurrent: int,
    now: datetime | None = None,
) -> CircuitBreakerDecision:
    """Evaluate all fail-closed limits before dispatching a task or advancing retries."""
    if paused:
        return CircuitBreakerDecision(
            allowed=False,
            should_block=False,
            code="paused",
            reason="Global Agent Swarm pause is enabled.",
        )

    if task.active_run_id:
        timeout_mins = int(workflow.get("wall_clock_timeout_minutes", 25))
        if is_run_timed_out(task.active_started_at, timeout_mins, now=now):
            return CircuitBreakerDecision(
                allowed=False,
                should_block=True,
                code="wall_clock_timeout",
                reason=f"Active run {task.active_run_id} exceeded {timeout_mins}m wall-clock timeout.",
            )
        return CircuitBreakerDecision(
            allowed=False,
            should_block=False,
            code="already_running",
            reason=f"Task {task.id} already has active run {task.active_run_id}.",
        )

    cycle = detect_error_cycle(task.error_hash_history)
    if cycle:
        return CircuitBreakerDecision(
            allowed=False,
            should_block=True,
            code=cycle,
            reason=f"Detected {cycle} in CI error history ({task.error_hash_history[-4:]}).",
        )

    max_impl = int(workflow.get("max_implement_iterations", 5))
    max_ci = int(workflow.get("max_ci_fix_attempts", 4))
    max_rev = int(workflow.get("max_review_rounds", 2))

    if next_role == "implementer" and task.implement_iterations >= max_impl:
        return CircuitBreakerDecision(
            allowed=False,
            should_block=True,
            code="max_implement_iterations",
            reason=f"Reached max implement iterations ({task.implement_iterations}/{max_impl}).",
        )

    if next_role == "ci_fixer" and task.ci_fix_attempts >= max_ci:
        return CircuitBreakerDecision(
            allowed=False,
            should_block=True,
            code="max_ci_fix_attempts",
            reason=f"Reached max CI fix attempts ({task.ci_fix_attempts}/{max_ci}).",
        )

    if next_role == "reviewer" and task.review_rounds >= max_rev:
        return CircuitBreakerDecision(
            allowed=False,
            should_block=True,
            code="max_review_rounds",
            reason=f"Reached max cross-vendor review rounds ({task.review_rounds}/{max_rev}).",
        )

    if global_active_runs >= max_concurrent_workers:
        return CircuitBreakerDecision(
            allowed=False,
            should_block=False,
            code="global_concurrency_cap",
            reason=f"Global concurrency cap reached ({global_active_runs}/{max_concurrent_workers}).",
        )

    if provider_active_runs >= provider_max_concurrent:
        return CircuitBreakerDecision(
            allowed=False,
            should_block=False,
            code="provider_concurrency_cap",
            reason=f"Provider concurrency cap reached ({provider_active_runs}/{provider_max_concurrent}).",
        )

    return CircuitBreakerDecision(allowed=True)
