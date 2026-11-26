from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.config_loader import load_config
from engine.db import Database
from engine.models import TaskStatus
from engine.review_brief import build_attention, format_answers, parse_questions
from engine.task_actions import ActionError, create_tasks, infer_workflow, move_task, resolve_task
from tests.conftest import write_sample_config


class FakeOrca:
    def __init__(self):
        self.closed: list[str] = []

    def close_agent_terminal(self, session_id):
        self.closed.append(session_id)


class FakeGitLab:
    def __init__(self, state: str = "opened"):
        self.state = state
        self.merged: list[int] = []

    def get_mr_status(self, host, project_id, mr_iid):
        return {"iid": mr_iid, "state": self.state}

    def merge_mr_on_human_approval(self, host, project_id, mr_iid):
        self.merged.append(mr_iid)
        self.state = "merged"
        return {"iid": mr_iid, "state": "merged", "target_branch": "develop"}


@pytest.fixture()
def env(tmp_path: Path):
    cfg = load_config(write_sample_config(tmp_path / "config"))
    db = Database(tmp_path / "data" / "agent_hq.db")
    return cfg, db, tmp_path


def _task(db, status="todo", workflow="feature-mechanic", **fields):
    task = db.create_task(
        project_slug="demo-game", title="Banner", workflow_id=workflow, status="todo", base_branch="develop"
    )
    return db.transition_task(task.id, status, **fields)


def _run(db, tmp_path, task, role, result: dict | None, status="completed", run_suffix="a"):
    run_id = f"{task.id}-{role}-{run_suffix}"
    result_path = None
    if result is not None:
        rdir = tmp_path / "runs" / run_id
        rdir.mkdir(parents=True, exist_ok=True)
        result_path = rdir / "result.json"
        result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    db.create_run(
        run_id=run_id,
        task_id=task.id,
        role=role,
        provider="claude",
        status="running",
        result_path=str(result_path) if result_path else None,
    )
    db.finish_run(run_id, status=status)
    return run_id


def _resolve(cfg, db, task, action, **kw):
    return resolve_task(db=db, cfg=cfg, task_id=task.id, action=action, orca=FakeOrca(), **kw)


# --- attention -------------------------------------------------------------


def test_parse_questions_keeps_well_formed_entries_only():
    qs = parse_questions(
        [
            {"id": "icecream", "question": "Banner icecream?", "options": ["A", "B", "C"]},
            {"question": "Không có id", "options": "not-a-list"},
            {"id": "icecream", "question": "Trùng id", "options": ["X"], "multiple": True},
            "junk",
            {"id": "empty"},
        ]
    )
    assert [q["id"] for q in qs] == ["icecream", "q2", "icecream_3"]
    assert qs[0]["options"] == ["A", "B", "C"] and qs[0]["multiple"] is False
    assert qs[1]["options"] == []
    assert qs[2]["multiple"] is True


def test_format_answers_uses_question_text():
    qs = parse_questions([{"id": "travel", "question": "Banner travel", "options": ["A", "B", "C"]}])
    assert format_answers(qs, {"travel": ["A", "C"], "unknown": "B", "skip": []}) == (
        "- Banner travel: A, C\n- unknown: B"
    )


def test_attention_choose_for_agent_with_questions(env):
    cfg, db, tmp = env
    task = _task(db, "blocked", blocked_reason="Cần chọn banner")
    _run(
        db,
        tmp,
        task,
        "implementer",
        {
            "status": "blocked",
            "summary": "Cần chọn banner",
            "questions": [{"id": "bingsu", "question": "Banner bingsu", "options": ["A", "B"]}],
        },
        status="blocked",
    )
    att = build_attention(db.get_task(task.id), db.list_runs(task.id))
    assert att["kind"] == "choose"
    assert att["questions"][0]["options"] == ["A", "B"]
    primary = [a for a in att["actions"] if a.get("primary")]
    assert len(primary) == 1 and primary[0]["id"] == "reply"


@pytest.mark.parametrize(
    ("status", "reason", "kind", "primary"),
    [
        ("need_input", None, "answer", "answer"),
        ("ready_for_human", None, "approve", "merge"),
        ("blocked", "Reached max cross-vendor review rounds (2/2).", "review_limit", "continue_fix"),
        ("blocked", "Stopped manually by human via Agent Swarm UI.", "stopped", "rerun"),
        ("blocked", "Run X exceeded 25m wall-clock timeout.", "stuck", "rerun"),
        ("blocked", "Agent Swarm could not handle the result of implementer after 3 tries", "stuck", "rerun"),
    ],
)
def test_attention_kind_and_single_primary_action(env, status, reason, kind, primary):
    cfg, db, _ = env
    task = _task(db, status, blocked_reason=reason, mr_iid=7 if status == "ready_for_human" else None)
    att = build_attention(task, db.list_runs(task.id))
    assert att["kind"] == kind
    primaries = [a["id"] for a in att["actions"] if a.get("primary")]
    assert primaries == [primary]
    assert att["title"]


def test_no_attention_while_ai_works(env):
    cfg, db, _ = env
    for status in ("todo", "planning", "in_progress", "ai_cross_review", "done", "backlog"):
        assert build_attention(_task(db, status), []) is None


# --- resolve ----------------------------------------------------------------


def test_reply_with_choices_resets_budgets_and_continues_fixing(env):
    cfg, db, tmp = env
    task = _task(
        db,
        "blocked",
        blocked_reason="Cần chọn banner",
        spec_path=str(tmp / "spec.md"),
        implement_iterations=5,
        review_rounds=2,
        error_hash_history=["x"],
    )
    _run(
        db,
        tmp,
        task,
        "implementer",
        {"status": "blocked", "questions": [{"id": "b", "question": "Banner B?", "options": ["A", "B"]}]},
        status="blocked",
    )
    updated = _resolve(cfg, db, task, "reply", answers={"b": ["B"]}, text="Làm nhanh")
    assert updated.status == TaskStatus.CHANGES_REQUESTED.value
    assert updated.implement_iterations == 0 and updated.error_hash_history == []
    assert updated.review_rounds == 1  # one more review round is always left
    assert updated.blocked_reason is None
    body = db.list_comments(task.id)[-1].body
    assert "Banner B?: B" in body and "Làm nhanh" in body


def test_reply_without_plan_goes_back_to_planning(env):
    cfg, db, tmp = env
    task = _task(db, "blocked", blocked_reason="Planner không tìm thấy repo")
    _run(db, tmp, task, "planner", {"status": "blocked", "summary": "x"}, status="blocked")
    updated = _resolve(cfg, db, task, "reply", text="Repo ở D:/Projects/X")
    assert updated.status == TaskStatus.PLANNING.value


def test_action_not_offered_is_refused(env):
    cfg, db, _ = env
    task = _task(db, "in_progress")
    with pytest.raises(ActionError):
        _resolve(cfg, db, task, "merge")
    with pytest.raises(ActionError):
        _resolve(cfg, db, task, "reply", text="x")


def test_continue_fix_and_skip_review_after_review_limit(env):
    cfg, db, _ = env
    task = _task(db, "blocked", blocked_reason="Reached max cross-vendor review rounds (2/2).", review_rounds=2,
                 spec_path="spec.md")
    fixed = _resolve(cfg, db, task, "continue_fix")
    assert fixed.status == TaskStatus.CHANGES_REQUESTED.value and fixed.review_rounds == 1
    assert "Sửa tiếp" in db.list_comments(task.id)[-1].body

    db.transition_task(task.id, "blocked", blocked_reason="Reached max cross-vendor review rounds (2/2).")
    skipped = _resolve(cfg, db, db.get_task(task.id), "approve_without_review")
    assert skipped.status == TaskStatus.READY_FOR_HUMAN.value


def test_rerun_returns_to_the_step_that_stopped(env):
    cfg, db, tmp = env
    task = _task(db, "blocked", blocked_reason="Run X exceeded 25m wall-clock timeout.", review_rounds=2)
    _run(db, tmp, task, "reviewer", None, status="timeout")
    assert _resolve(cfg, db, task, "rerun").status == TaskStatus.AI_CROSS_REVIEW.value

    task2 = _task(db, "blocked", blocked_reason="Run X exceeded 25m wall-clock timeout.")
    _run(db, tmp, task2, "planner", None, status="timeout")
    assert _resolve(cfg, db, task2, "rerun").status == TaskStatus.PLANNING.value


def test_stop_finishes_run_and_closes_terminal(env):
    cfg, db, _ = env
    task = _task(db, "in_progress")
    db.create_run(run_id="r1", task_id=task.id, role="implementer", provider="claude", status="running")
    db.update_task(task.id, active_run_id="r1", active_session_id="sess-1", active_role="implementer")
    orca = FakeOrca()
    stopped = resolve_task(db=db, cfg=cfg, task_id=task.id, action="stop", orca=orca)
    assert stopped.status == TaskStatus.BLOCKED.value and stopped.active_run_id is None
    assert db.get_run("r1").status == "stopped"
    assert orca.closed == ["sess-1"]


def test_answer_with_choices_needs_no_text(env):
    cfg, db, tmp = env
    task = _task(db, "need_input")
    _run(
        db,
        tmp,
        task,
        "planner",
        {"status": "need_input", "questions": [{"id": "save", "question": "Lưu theo?", "options": ["Tài khoản", "Thiết bị"]}]},
    )
    updated = _resolve(cfg, db, task, "answer", answers={"save": ["Thiết bị"]})
    assert updated.status == TaskStatus.PLANNING.value
    assert "Lưu theo?: Thiết bị" in db.list_comments(task.id)[-1].body

    # Neither a choice nor text: nothing to send.
    db.transition_task(task.id, "need_input")
    with pytest.raises(ActionError):
        _resolve(cfg, db, db.get_task(task.id), "answer")


def test_merge_merges_then_completes(env):
    cfg, db, _ = env
    task = _task(db, "ready_for_human", mr_iid=9)
    gl = FakeGitLab()
    merged = resolve_task(db=db, cfg=cfg, task_id=task.id, action="merge", gitlab=gl, orca=FakeOrca())
    # A Unity task goes on to the test in Unity; the merge time is recorded.
    assert merged.status == TaskStatus.UNITY_TEST.value and gl.merged == [9]
    assert merged.merged_at


# --- move -------------------------------------------------------------------


def test_move_only_between_queue_columns_and_done(env):
    cfg, db, _ = env
    task = _task(db, "todo")
    assert move_task(db=db, cfg=cfg, task_id=task.id, to_status="backlog").status == "backlog"
    with pytest.raises(ActionError):
        move_task(db=db, cfg=cfg, task_id=task.id, to_status="in_progress")


def test_move_back_to_queue_stops_agent_and_resets_budgets(env):
    cfg, db, _ = env
    task = _task(db, "in_progress", implement_iterations=4)
    db.create_run(run_id="r9", task_id=task.id, role="implementer", provider="claude", status="running")
    db.update_task(task.id, active_run_id="r9", active_session_id="s9")
    orca = FakeOrca()
    moved = move_task(db=db, cfg=cfg, task_id=task.id, to_status="todo", orca=orca)
    assert moved.status == "todo" and moved.active_run_id is None and moved.implement_iterations == 0
    assert db.get_run("r9").status == "stopped" and orca.closed == ["s9"]


# --- create -----------------------------------------------------------------


def test_create_tasks_for_several_projects_with_inferred_workflow(env):
    cfg, db, _ = env
    cfg.projects["other-game"] = dict(cfg.projects["demo-game"], default_base_branch="main")
    tasks = create_tasks(db=db, cfg=cfg, project_slugs=["demo-game", "other-game"], title="Tool cheat")
    assert [t.project_slug for t in tasks] == ["demo-game", "other-game"]
    assert [t.base_branch for t in tasks] == ["develop", "main"]
    assert {t.workflow_id for t in tasks} == {"feature-mechanic"}
    assert all(t.status == "todo" for t in tasks)

    with pytest.raises(ActionError):
        create_tasks(db=db, cfg=cfg, project_slugs=["demo-game", "other-game"], title="x", base_branch="dev")
    with pytest.raises(ActionError):
        create_tasks(db=db, cfg=cfg, project_slugs=[], title="x")
    with pytest.raises(ActionError):
        create_tasks(db=db, cfg=cfg, project_slugs=["demo-game"], title="x", status="in_progress")


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Sửa lỗi crash khi mở shop", "bugfix-fast"),
        ("Fix: banner bị lệch", "bugfix-fast"),
        ("Nâng cấp SDK AppLovin", "sdk-upgrade"),
        ("Tính năng tool cheat", "feature-mechanic"),
        ("Cải thiện notification", "feature-mechanic"),
        ("Prefix không phải fix", "bugfix-fast"),
        ("Suffixed words are not bugs", "feature-mechanic"),
    ],
)
def test_infer_workflow_from_title(env, title, expected):
    cfg, _, _ = env
    assert infer_workflow(cfg, "demo-game", title) == expected


def test_attention_uses_reviewer_owner_brief_and_folds_technical_detail(env):
    cfg, db, tmp = env
    task = _task(db, "ready_for_human", mr_iid=7)
    _run(db, tmp, task, "implementer", {"status": "completed", "summary": "Sửa ExitPanel.cs:42",
         "owner_brief": {"summary": "implementer words", "risk": "low"}})
    _run(db, tmp, task, "reviewer", {
        "verdict": "APPROVE", "summary": "Diff ổn, ExitPanel.cs:42",
        "manual_playtest_checklist": ["Vào màn Bingsu", "Bấm Thoát"],
        "owner_brief": {"summary": "Nút Thoát giờ luôn hiện banner đúng mode.", "risk": "HIGH",
                        "risk_reason": "Có thể kẹt màn hình thoát."},
    })
    att = build_attention(db.get_task(task.id), db.list_runs(task.id))
    assert att["plain"] == "Nút Thoát giờ luôn hiện banner đúng mode."
    assert att["risk"] == "high" and "kẹt" in att["risk_reason"]
    assert att["checklist"] == ["Vào màn Bingsu", "Bấm Thoát"]
    assert "Vào màn Bingsu" not in att["detail"]
    assert att["detail_is_technical"] is True
    assert "rủi ro cao" in att["recommend"]


def test_attention_without_owner_brief_falls_back_to_plain_words(env):
    cfg, db, _ = env
    stuck = build_attention(_task(db, "blocked", blocked_reason="Run X exceeded 25m wall-clock timeout."), [])
    assert "quá thời gian" in stuck["plain"] and stuck["recommend"] and stuck["detail_is_technical"]
    asked = build_attention(_task(db, "need_input"), [])
    assert asked["plain"] and asked["detail_is_technical"] is False
