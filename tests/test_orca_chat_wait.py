"""An agent that asks the person in its Orca chat waits there: the task shows
"AI đang hỏi bạn", the wall-clock timeout pauses, and the run goes on after the answer."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.models import ResolvedRole, TaskStatus
from engine.orca_bridge import OrcaBridge, OrcaError
from engine.review_brief import build_attention
from tests.test_dispatcher_e2e import _setup_dispatcher, _write_result


def _ago(minutes: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).replace(microsecond=0).isoformat()


def _start_task(db, disp):
    task = db.create_task(
        project_slug="demo-game",
        title="Fix scoop",
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )
    disp.tick()
    task = db.get_task(task.id)
    assert task.active_run_id
    return task


def _set_started(db, run_id: str, minutes_ago: float) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE runs SET started_at = ? WHERE run_id = ?", (_ago(minutes_ago), run_id))


def _set_last_working(db, run_id: str, minutes_ago: float) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE runs SET last_working_at = ? WHERE run_id = ?", (_ago(minutes_ago), run_id))


def _session(orca, state, *, present=True, preview="Bạn muốn A hay B?", full="Bạn muốn A hay B? A nhanh hơn."):
    orca.session_state = lambda sid: {
        "present": present,
        "state": state,
        "kind": "chat",
        "orca_session_id": "chat-1",
        "worktree_id": "repo::F:/wt",
        "last_message": preview,
    }
    orca.last_assistant_message = lambda sid: full


def test_agent_waiting_in_chat_shows_chat_attention_and_never_times_out(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _start_task(db, disp)
    run_id = task.active_run_id
    _set_started(db, run_id, 600)  # far past the 25 minute workflow timeout
    _session(orca, "done")

    summary = disp.tick()
    assert [w["task_id"] for w in summary["waiting"]] == [task.id]
    run = db.get_run(run_id)
    assert run.status == "running" and run.waiting_since
    assert run.waiting_message == "Bạn muốn A hay B? A nhanh hơn."
    task = db.get_task(task.id)
    assert task.status == "in_progress" and task.active_run_id == run_id

    att = build_attention(task, db.list_runs(task.id), db.list_comments(task.id))
    assert att["kind"] == "chat"
    assert att["detail"] == "Bạn muốn A hay B? A nhanh hơn."
    assert [a["id"] for a in att["actions"]] == ["open_session", "stop"]


def test_wait_time_is_not_counted_against_the_timeout(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _start_task(db, disp)
    run_id = task.active_run_id
    _set_started(db, run_id, 130)
    _session(orca, "done")
    disp.tick()
    with db.connect() as conn:  # the person answered after two hours
        conn.execute("UPDATE runs SET waiting_since = ? WHERE run_id = ?", (_ago(120), run_id))

    _session(orca, "working")
    disp.tick()
    run = db.get_run(run_id)
    assert run.status == "running" and run.waiting_since is None
    assert run.paused_seconds >= 120 * 60 - 5
    assert db.get_task(task.id).status == "in_progress"
    assert build_attention(db.get_task(task.id), db.list_runs(task.id)) is None

    # 10 minutes of real work so far; the run times out once that passes 25 minutes
    # and Orca no longer says the agent is working.
    _set_started(db, run_id, 120 + 30)
    _set_last_working(db, run_id, 10)
    _session(orca, "")
    disp.tick()
    assert db.get_task(task.id).status == "blocked"
    assert db.get_run(run_id).mast_failure_tag == "wall_clock_timeout"


def test_working_agent_is_not_stopped_by_the_timeout(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _start_task(db, disp)
    run_id = task.active_run_id
    _set_started(db, run_id, 40)  # past the 25 minute workflow timeout
    _session(orca, "working")
    disp.tick()
    run = db.get_run(run_id)
    assert run.status == "running" and run.last_working_at
    assert db.get_task(task.id).status == "in_progress"


def test_working_agent_is_stopped_at_the_hard_limit(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _start_task(db, disp)
    run_id = task.active_run_id
    _set_started(db, run_id, 241)  # max_run_minutes is 240 in the sample config
    _session(orca, "working")
    disp.tick()
    assert db.get_task(task.id).status == "blocked"
    run = db.get_run(run_id)
    assert run.mast_failure_tag == "wall_clock_timeout"
    assert "hard limit" in (run.raw_error or "")


def test_result_written_after_the_chat_is_collected(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _start_task(db, disp)
    run_id = task.active_run_id
    _set_started(db, run_id, 5)
    _session(orca, "done")
    disp.tick()
    assert db.get_run(run_id).waiting_since

    _write_result(orca.launches[-1], {"role": "implementer", "status": "completed", "summary": "xong"})
    disp.tick()
    run = db.get_run(run_id)
    assert run.status != "running"
    assert run.waiting_since is None


def test_closed_session_without_result_blocks_the_task(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _start_task(db, disp)
    _set_started(db, task.active_run_id, 5)
    _session(orca, "", present=False)
    assert disp.watch_sessions() is True
    disp.tick()
    task = db.get_task(task.id)
    assert task.status == "blocked"
    assert db.list_runs(task.id)[-1].mast_failure_tag == "missing_result_output"


def test_new_session_is_not_marked_waiting_before_its_first_turn(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _start_task(db, disp)
    _session(orca, "done")
    assert disp.watch_sessions() is False
    assert db.get_run(task.active_run_id).waiting_since is None


def test_watch_sessions_marks_waiting_without_a_tick(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _start_task(db, disp)
    _set_started(db, task.active_run_id, 5)
    _session(orca, "done")
    assert disp.watch_sessions() is False
    assert db.get_run(task.active_run_id).waiting_message == "Bạn muốn A hay B? A nhanh hơn."


def _role(role_id: str) -> ResolvedRole:
    return ResolvedRole(
        role_id=role_id,
        title=role_id,
        permissions="read-only",
        prompt_path=f"prompts/{role_id}.md",
        provider_id="claude",
        vendor="anthropic",
        launch_mode="orca",
        orca_agent="claude",
    )


def test_interview_roles_launch_as_chat_and_fall_back_when_refused(tmp_path: Path, monkeypatch):
    bridge = OrcaBridge(orca_bin="orca", root_dir=tmp_path)
    calls: list[list[str]] = []

    def fake_run(args, timeout=30):
        calls.append(args)
        if "--surface" in args:
            raise OrcaError(f"orca {' '.join(args)} failed: this agent cannot open as a chat here")
        return {"result": {"outcome": {"handle": "term_1"}}}

    monkeypatch.setattr(bridge, "_run_orca", fake_run)
    res = bridge.launch_role_agent(
        worktree_selector="id:r::p", resolved_role=_role("planner"), prompt_file=Path("p.md"), result_file=Path("r.json")
    )
    assert res["session_id"] == "term_1"
    assert calls[0][-2:] == ["--surface", "chat"] and "--surface" not in calls[1]

    calls.clear()
    bridge.launch_role_agent(
        worktree_selector="id:r::p", resolved_role=_role("reviewer"), prompt_file=Path("p.md"), result_file=Path("r.json")
    )
    assert len(calls) == 1 and "--surface" not in calls[0]


def test_chat_fallback_does_not_relaunch_on_other_errors(tmp_path: Path, monkeypatch):
    bridge = OrcaBridge(orca_bin="orca", root_dir=tmp_path)
    calls: list[list[str]] = []

    def fake_run(args, timeout=30):
        calls.append(args)
        raise OrcaError(f"orca {' '.join(args)} failed: worktree not found")

    monkeypatch.setattr(bridge, "_run_orca", fake_run)
    try:
        bridge.launch_role_agent(
            worktree_selector="id:r::p", resolved_role=_role("planner"), prompt_file=Path("p.md"), result_file=Path("r.json")
        )
    except OrcaError:
        pass
    assert len(calls) == 1


def test_session_state_maps_a_terminal_handle_to_its_agent(tmp_path: Path, monkeypatch):
    bridge = OrcaBridge(orca_bin="orca", root_dir=tmp_path)

    def fake_run(args, timeout=30):
        if args[:2] == ["agent", "list"]:
            return {"result": {"agents": [{"paneKey": "tab1:leaf1", "state": "done", "orcaSessionId": "s1",
                                           "worktreeId": "r::p", "lastAssistantMessage": "Hỏi?"}]}}
        if args[:2] == ["terminal", "list"]:
            return {"result": {"terminals": [{"handle": "term_a", "tabId": "tab1", "leafId": "leaf1",
                                              "worktreeId": "r::p"}]}}
        raise AssertionError(args)

    monkeypatch.setattr(bridge, "_run_orca", fake_run)
    st = bridge.session_state("term_a")
    assert st["present"] is True and st["state"] == "done" and st["orca_session_id"] == "s1"
    assert bridge.session_state("term_gone")["present"] is False


def test_planner_prompt_asks_for_a_one_question_interview(tmp_path: Path):
    text = (Path(__file__).resolve().parents[1] / "engine" / "orca_bridge.py").read_text(encoding="utf-8")
    assert "ONE question per message" in text
    planner = (Path(__file__).resolve().parents[1] / "prompts" / "planner.md").read_text(encoding="utf-8")
    assert "INTERVIEW FIRST" in planner
