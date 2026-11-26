"""The tick keeps working when one task, GitLab or Orca fails, and a person's
action always wins over a result that arrives later."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.dispatcher import AWAITING_PIPELINE, Dispatcher, review_round_instructions
from engine.models import CIStatus, TaskStatus
from engine.orca_bridge import OrcaError
from tests.test_dispatcher_e2e import _setup_dispatcher, _write_result


def _bugfix_task(db, title="Fix scoop"):
    return db.create_task(
        project_slug="demo-game",
        title=title,
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )


def _age_collect_failure(db, minutes: int) -> None:
    failures = json.loads(db.get_setting(Dispatcher.COLLECT_FAILURES_SETTING) or "{}")
    for entry in failures.values():
        entry["at"] = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).replace(microsecond=0).isoformat()
    db.set_setting(Dispatcher.COLLECT_FAILURES_SETTING, json.dumps(failures))


def test_result_after_human_moved_task_is_ignored(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)
    disp.tick()
    run_id = db.get_task(task.id).active_run_id
    assert run_id

    # The person stops the agent and parks the task while it is still writing.
    db.finish_run(run_id, status="stopped", mast_failure_tag="human_stopped")
    db.transition_task(task.id, "backlog", active_run_id=None, active_session_id=None)
    _write_result(orca.launches[-1], {"role": "implementer", "status": "completed", "summary": "late"})

    # The run is no longer active, so nothing is collected and the card stays put.
    disp.tick()
    assert db.get_task(task.id).status == "backlog"
    assert db.get_run(run_id).status == "stopped"


def test_settle_refuses_when_task_points_at_another_run(tmp_path: Path):
    _, _, db, _, _, _ = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)
    db.create_run(run_id="old", task_id=task.id, role="implementer", provider="claude", status="running")
    db.update_task(task.id, active_run_id="newer")
    assert db.settle_run("old", task_id=task.id, to_status="ai_cross_review", run_status="completed") is None
    assert db.get_task(task.id).status == "todo"
    assert db.get_run("old").status == "superseded"


def test_gitlab_failure_while_collecting_retries_with_backoff_then_blocks(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    cfg.projects["demo-game"]["ci_mode"] = "mr_pipeline"
    task = _bugfix_task(db)
    disp.tick()
    run_id = db.get_task(task.id).active_run_id
    _write_result(orca.launches[-1], {"role": "implementer", "status": "completed", "summary": "ok"})

    def broken_mr(**_kw):
        raise RuntimeError("glab: 502 Bad Gateway")

    gl.create_or_update_draft_mr = broken_mr

    first = disp.tick()
    assert [e["event"] for e in first["errors"]] == ["collect_error"]
    assert db.get_task(task.id).status == "in_progress"
    assert db.get_run(run_id).status == "running"

    # Within the backoff window the run is not retried (no tight loop).
    assert disp.tick()["errors"] == []

    _age_collect_failure(db, 2)
    assert disp.tick()["errors"][0]["attempt"] == 2
    _age_collect_failure(db, 5)
    third = disp.tick()
    assert third["blocked"][0]["event"] == "blocked_engine_error"
    blocked = db.get_task(task.id)
    assert blocked.status == "blocked" and blocked.active_run_id is None
    assert "502 Bad Gateway" in blocked.blocked_reason
    assert db.get_setting(Dispatcher.COLLECT_FAILURES_SETTING) == "{}"


def test_backoff_clears_when_gitlab_recovers(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)
    disp.tick()
    _write_result(orca.launches[-1], {"role": "implementer", "status": "completed", "summary": "ok"})
    real = gl.create_or_update_draft_mr
    gl.create_or_update_draft_mr = lambda **_kw: (_ for _ in ()).throw(RuntimeError("timeout"))
    disp.tick()
    gl.create_or_update_draft_mr = real
    _age_collect_failure(db, 2)
    res = disp.tick()
    assert db.get_task(task.id).status == "ai_cross_review"
    assert any(c["event"] == "draft_mr_ready_for_review_no_mr_ci" for c in res["collected"])
    assert db.get_setting(Dispatcher.COLLECT_FAILURES_SETTING) == "{}"


def test_ci_poll_error_does_not_stop_dispatch_of_other_tasks(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    waiting = _bugfix_task(db, "CI task")
    db.transition_task(waiting.id, "ci_running", mr_iid=5)
    fresh = _bugfix_task(db, "New task")

    def broken(*_a, **_kw):
        raise RuntimeError("network down")

    gl.get_latest_pipeline_for_mr = broken
    res = disp.tick()
    assert any(e["event"] == "poll_error" for e in res["polled"])
    assert [d["task_id"] for d in res["dispatched"]] == [fresh.id]


def test_same_guard_error_twice_stops_instead_of_retrying(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)
    no_meta = repo / "DemoGame" / "Assets" / "Scripts" / "NoMeta.cs"
    no_meta.write_text("public class NoMeta {}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "missing meta"], check=True, capture_output=True)
    payload = {"role": "implementer", "status": "completed", "changed_files": [str(no_meta.relative_to(repo))]}

    disp.tick()
    _write_result(orca.launches[-1], payload)
    first = disp.tick()
    assert any(c["event"] == "guard_failed_retry" for c in first["collected"])
    # The retry was launched in the same tick; it fails the same way.
    _write_result(orca.launches[-1], payload)
    second = disp.tick()
    assert second["blocked"][0]["event"] == "blocked_guard_repeated"
    assert db.get_task(task.id).status == "blocked"


def test_launch_failure_puts_task_back_then_blocks_after_three(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)

    def failing_launch(**_kw):
        raise OrcaError("orca agent launch failed: agent not installed")

    orca.launch_role_agent = failing_launch
    for attempt in range(1, 3):
        res = disp.tick()
        assert res["skipped"][0]["reason"] == "launch_error"
        current = db.get_task(task.id)
        assert current.status == "todo" and current.active_run_id is None, attempt
    res = disp.tick()
    assert res["blocked"][0]["code"] == "launch_failed"
    blocked = db.get_task(task.id)
    assert blocked.status == "blocked" and "Could not launch" in blocked.blocked_reason
    assert [r.mast_failure_tag for r in db.list_runs(task.id)] == ["launch_failed"] * 3


def test_launch_timeout_keeps_run_so_no_second_agent_starts(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)
    calls = []

    def slow_launch(**kw):
        calls.append(kw)
        raise subprocess.TimeoutExpired(cmd="orca", timeout=60)

    orca.launch_role_agent = slow_launch
    disp.tick()
    current = db.get_task(task.id)
    assert current.status == "in_progress" and current.active_run_id
    assert db.get_run(current.active_run_id).status == "running"
    disp.tick()
    assert len(calls) == 1  # the task still has its run; nothing relaunched

    # Orca had started the agent after all: its result is collected normally.
    Path(db.get_run(current.active_run_id).result_path).write_text(
        json.dumps({"role": "implementer", "status": "completed", "summary": "ok"}), encoding="utf-8"
    )
    disp.tick()
    assert db.get_task(task.id).status == "ai_cross_review"


def test_low_disk_waits_instead_of_launching(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)
    db.set_setting("min_free_disk_gb", "1000000")
    res = disp.tick()
    assert res["dispatched"] == []
    assert res["skipped"][0]["reason"] == "low_disk"
    assert "GB" in res["skipped"][0]["detail"]
    assert db.get_task(task.id).status == "todo"


def test_old_successful_pipeline_is_not_taken_for_the_new_commit(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)
    db.transition_task(
        task.id, "ci_running", mr_iid=7, last_pipeline_id=70, last_pipeline_status=AWAITING_PIPELINE
    )
    gl.pipelines[7] = CIStatus(pipeline_id=70, status="success")
    disp.tick()
    assert db.get_task(task.id).status == "ci_running"
    gl.pipelines[7] = CIStatus(pipeline_id=71, status="success")
    disp.tick()
    assert db.get_task(task.id).status == "ai_cross_review"


def test_new_pipeline_seen_while_gitlab_pending_still_finishes(tmp_path: Path):
    # First poll sees the new pipeline in GitLab's own "pending" state; when it
    # passes, the task must move on instead of waiting for yet another pipeline.
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = _bugfix_task(db)
    db.transition_task(task.id, "ci_running", mr_iid=7, last_pipeline_status=AWAITING_PIPELINE)
    gl.pipelines[7] = CIStatus(pipeline_id=80, status="pending")
    disp.tick()
    current = db.get_task(task.id)
    assert current.status == "ci_running"
    assert (current.last_pipeline_id, current.last_pipeline_status) == (80, "pending")
    gl.pipelines[7] = CIStatus(pipeline_id=80, status="success")
    disp.tick()
    assert db.get_task(task.id).status == "ai_cross_review"


def test_review_round_instructions_converge():
    from engine.models import Task

    base = dict(
        id="HQ-1", project_slug="p", title="t", description="", workflow_id="w",
        status="ai_cross_review", base_branch="develop",
    )
    first = review_round_instructions(Task(**base, review_rounds=0), {"max_review_rounds": 3})
    assert "round 1 of at most 3" in first and "First round" in first
    last = review_round_instructions(Task(**base, review_rounds=1), {"max_review_rounds": 2})
    assert "Follow-up round" in last and "last automatic round" in last
