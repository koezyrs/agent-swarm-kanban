from __future__ import annotations

from datetime import datetime, timedelta, timezone

from engine.circuit_breaker import detect_error_cycle, evaluate_circuit_breaker
from engine.models import Task


def _make_task(**kwargs) -> Task:
    defaults = dict(
        id="HQ-1",
        project_slug="demo-game",
        title="Fix collider",
        description="",
        workflow_id="feature-mechanic",
        status="in_progress",
        base_branch="develop",
    )
    defaults.update(kwargs)
    return Task(**defaults)


def _wf() -> dict:
    return {
        "max_implement_iterations": 5,
        "max_ci_fix_attempts": 4,
        "max_review_rounds": 2,
        "wall_clock_timeout_minutes": 25,
    }


def test_detect_error_cycle():
    assert detect_error_cycle(["a"]) is None
    assert detect_error_cycle(["a", "b"]) is None
    assert detect_error_cycle(["a", "a"]) == "duplicate_error_cycle"
    assert detect_error_cycle(["a", "b", "a", "b"]) == "oscillating_error_cycle"
    assert detect_error_cycle(["a", "b", "c", "b"]) is None


def test_circuit_breaker_limits_and_pause():
    t = _make_task()
    d_paused = evaluate_circuit_breaker(
        task=t,
        next_role="implementer",
        workflow=_wf(),
        paused=True,
        global_active_runs=0,
        max_concurrent_workers=2,
        provider_active_runs=0,
        provider_max_concurrent=3,
    )
    assert not d_paused.allowed
    assert not d_paused.should_block
    assert d_paused.code == "paused"

    # Global concurrency cap blocks dispatch temporarily without failing task
    d_cap = evaluate_circuit_breaker(
        task=t,
        next_role="implementer",
        workflow=_wf(),
        paused=False,
        global_active_runs=2,
        max_concurrent_workers=2,
        provider_active_runs=0,
        provider_max_concurrent=3,
    )
    assert not d_cap.allowed
    assert not d_cap.should_block
    assert d_cap.code == "global_concurrency_cap"

    # Max CI fix attempts triggers hard block
    d_ci = evaluate_circuit_breaker(
        task=_make_task(ci_fix_attempts=4),
        next_role="ci_fixer",
        workflow=_wf(),
        paused=False,
        global_active_runs=0,
        max_concurrent_workers=2,
        provider_active_runs=0,
        provider_max_concurrent=3,
    )
    assert not d_ci.allowed
    assert d_ci.should_block
    assert d_ci.code == "max_ci_fix_attempts"

    # Wall-clock timeout triggers hard block
    started = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    d_to = evaluate_circuit_breaker(
        task=_make_task(active_run_id="run-1", active_started_at=started),
        next_role="implementer",
        workflow=_wf(),
        paused=False,
        global_active_runs=1,
        max_concurrent_workers=2,
        provider_active_runs=1,
        provider_max_concurrent=3,
    )
    assert not d_to.allowed
    assert d_to.should_block
    assert d_to.code == "wall_clock_timeout"


def test_run_timeout_kind_skips_a_run_seen_working_until_the_hard_cap():
    from types import SimpleNamespace

    from engine.circuit_breaker import run_time_limits, run_timeout_kind

    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def run(started_min_ago, working_min_ago=None, paused_min=0):
        return SimpleNamespace(
            started_at=(now - timedelta(minutes=started_min_ago)).isoformat(),
            waiting_since=None,
            paused_seconds=paused_min * 60,
            last_working_at=(now - timedelta(minutes=working_min_ago)).isoformat()
            if working_min_ago is not None
            else None,
        )

    assert run_time_limits({"wall_clock_timeout_minutes": 60}) == (60, 240)
    assert run_time_limits({"wall_clock_timeout_minutes": 300, "max_run_minutes": 120}) == (300, 300)
    assert run_timeout_kind(run(20), 25, 240, now=now) is None
    assert run_timeout_kind(run(30), 25, 240, now=now) == "idle"
    assert run_timeout_kind(run(30, working_min_ago=1), 25, 240, now=now) is None
    assert run_timeout_kind(run(30, working_min_ago=10), 25, 240, now=now) == "idle"
    assert run_timeout_kind(run(250, working_min_ago=0), 25, 240, now=now) == "max"
    assert run_timeout_kind(run(250, working_min_ago=0, paused_min=60), 25, 240, now=now) is None
