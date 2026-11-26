from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

from engine import ROOT_DIR
from engine.config_loader import load_config
from engine.db import Database
from engine.dispatcher import Dispatcher
from engine.gitlab_bridge import GitLabBridge
from engine.models import CIStatus, TaskStatus
from tests.conftest import write_sample_config


class FakeGitLabBridge:
    def __init__(self):
        self.mrs: dict[int, dict[str, Any]] = {}
        self.pipelines: dict[int, CIStatus] = {}
        self.traces: dict[int, str] = {}
        self.notes: list[tuple[int, str]] = []
        self._next_iid = 101

    def create_or_update_draft_mr(
        self,
        *,
        host: str,
        project_id: int | str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
        branch_prefix: str = "agent/",
        protected_branches=None,
    ) -> dict[str, Any]:
        for mr in self.mrs.values():
            if mr["source_branch"] == source_branch and mr["state"] == "opened":
                mr["description"] = description
                return mr
        iid = self._next_iid
        self._next_iid += 1
        mr = {
            "iid": iid,
            "state": "opened",
            "source_branch": source_branch,
            "target_branch": target_branch,
            "title": title,
            "description": description,
            "web_url": f"https://{host}/team/demo_game_unity/-/merge_requests/{iid}",
        }
        self.mrs[iid] = mr
        return mr

    def get_mr_status(self, host: str, project_id: int | str, mr_iid: int) -> dict[str, Any]:
        return self.mrs[mr_iid]

    def get_latest_pipeline_for_mr(
        self, host: str, project_id: int | str, mr_iid: int
    ) -> CIStatus:
        return self.pipelines.get(mr_iid, CIStatus(pipeline_id=None, status="running"))

    def get_failed_job_traces(self, host: str, project_id: int | str, pipeline_id: int) -> str:
        return self.traces.get(pipeline_id, "error CS0001: generic CI error")

    def post_mr_note(self, host: str, project_id: int | str, mr_iid: int, body: str) -> dict[str, Any]:
        self.notes.append((mr_iid, body))
        return {"id": len(self.notes), "body": body}


class FakeOrcaBridge:
    def __init__(self, tmp_repo: Path):
        self.tmp_repo = tmp_repo
        self.launches: list[dict[str, Any]] = []
        self.attached_refs: list[tuple[str, str]] = []
        self.worktree_calls: list[dict[str, Any]] = []

    def ensure_worktree(self, *, repo_id, branch_name, base_branch, task_name, dry_run=False):
        self.worktree_calls.append(
            {"repo_id": repo_id, "branch_name": branch_name, "base_branch": base_branch}
        )
        return {
            "worktree_path": str(self.tmp_repo),
            "worktree_selector": f"id:{repo_id}::{self.tmp_repo}",
            "reused": False,
        }

    def attach_mr_reference(self, worktree_selector: str, mr_url: str):
        self.attached_refs.append((worktree_selector, mr_url))
        return {"ok": True}

    def compose_prompt(self, *, task, project, resolved_role, run_dir, comments=None, extra_sections=None):
        run_dir.mkdir(parents=True, exist_ok=True)
        pf = run_dir / "prompt.md"
        rf = run_dir / "result.json"
        pf.write_text(f"# Fake prompt for {resolved_role.role_id}", encoding="utf-8")
        return pf, rf

    def launch_role_agent(self, *, worktree_selector, resolved_role, prompt_file, result_file, dry_run=False):
        self.launches.append(
            {
                "role": resolved_role.role_id,
                "provider": resolved_role.provider_id,
                "vendor": resolved_role.vendor,
                "worktree_selector": worktree_selector,
                "prompt_file": str(prompt_file),
                "result_file": str(result_file),
            }
        )
        return {
            "dry_run": dry_run,
            "argv": ["orca", "agent", "launch", "--agent", resolved_role.orca_agent or "claude"],
            "session_id": f"orca_session_id:fake-{len(self.launches)}",
        }

    def inspect_agent(self, session_id: str):
        return {"mainAgent": {"state": "running"}}

    def read_agent(self, session_id: str):
        return {}

    def read_result_file(self, result_file: Path, fallback_text: str | None = None):
        if result_file.exists():
            return json.loads(result_file.read_text(encoding="utf-8"))
        return None


def _init_temp_unity_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    assets = repo / "DemoGame" / "Assets" / "Scripts"
    assets.mkdir(parents=True)
    (repo / "DemoGame" / "Assets" / "Scripts.meta").write_text(
        "fileFormatVersion: 2\nguid: 11111111111111111111111111111111\n", encoding="utf-8"
    )
    (assets / "Game.cs").write_text("public class Game {}\n", encoding="utf-8")
    (assets / "Game.cs.meta").write_text(
        "fileFormatVersion: 2\nguid: 22222222222222222222222222222222\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "init", "-b", "develop"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    return repo


def _setup_dispatcher(tmp_path: Path):
    repo = _init_temp_unity_git_repo(tmp_path)
    cfg = load_config(write_sample_config(tmp_path / "config"))
    cfg.projects["demo-game"]["local_path"] = str(repo)
    db = Database(tmp_path / "data" / "agent_hq.db")
    gl = FakeGitLabBridge()
    orca = FakeOrcaBridge(repo)
    disp = Dispatcher(db=db, config=cfg, gitlab=gl, orca=orca, data_dir=tmp_path / "data")
    return repo, cfg, db, gl, orca, disp


def _write_result(launch: dict[str, Any], payload: dict[str, Any]) -> None:
    Path(launch["result_file"]).write_text(json.dumps(payload), encoding="utf-8")


def test_only_the_human_approval_path_can_merge():
    # The bridge has exactly one merge method, named after the human gate.
    merge_methods = [n for n in dir(GitLabBridge) if "merge" in n and callable(getattr(GitLabBridge, n))]
    assert [n for n in merge_methods if n.startswith("merge")] == ["merge_mr_on_human_approval"]
    # The scheduler and agents never merge: only the person's actions module calls it.
    engine_dir = Path(ROOT_DIR) / "engine"
    callers = [
        f.name
        for f in engine_dir.glob("*.py")
        if "merge_mr_on_human_approval(" in f.read_text(encoding="utf-8")
        and f.name != "gitlab_bridge.py"
    ]
    assert callers == ["task_actions.py"]
    actions_src = (engine_dir / "task_actions.py").read_text(encoding="utf-8")
    assert actions_src.count("merge_mr_on_human_approval(") == 1
    dispatcher_src = (engine_dir / "dispatcher.py").read_text(encoding="utf-8")
    assert "task_actions" not in dispatcher_src


def test_full_ambiguous_lifecycle_to_human_merge(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    cfg.projects["demo-game"]["ci_mode"] = "mr_pipeline"
    task = db.create_task(
        project_slug="demo-game",
        title="Add double scoop combo",
        description="Double scoop combo feature",
        workflow_id="feature-mechanic",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )

    # Tick 1: dispatches planner
    t1 = disp.tick()
    assert t1["dispatched"][0]["role"] == "planner"
    assert db.get_task(task.id).status == TaskStatus.PLANNING.value

    # Planner asks clarifying question -> need_input
    _write_result(
        orca.launches[-1],
        {
            "role": "planner",
            "status": "need_input",
            "summary": "Need multiplier duration",
            "clarifications": ["How many seconds should combo last?"],
        },
    )
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.NEED_INPUT.value

    # Human answers -> back to planning -> Tick dispatches planner again
    db.add_comment(task.id, "human", "clarification_answer", "Combo lasts 3 seconds.")
    db.transition_task(task.id, TaskStatus.PLANNING)
    disp.tick()
    assert orca.launches[-1]["role"] == "planner"

    # Planner ready -> auto-proceeds to in_progress & dispatches implementer in same tick
    _write_result(
        orca.launches[-1],
        {
            "role": "planner",
            "status": "ready",
            "summary": "Plan ready",
            "spec_markdown": "# Spec\nCombo 3s",
            "plan_markdown": "# Plan\nEdit Game.cs",
        },
    )
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.IN_PROGRESS.value
    assert orca.launches[-1]["role"] == "implementer"
    impl_provider = orca.launches[-1]["provider"]

    # Implementer modifies Game.cs validly
    (repo / "DemoGame" / "Assets" / "Scripts" / "Game.cs").write_text(
        "public class Game { public int Combo = 3; }\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "impl"], check=True, capture_output=True)
    _write_result(
        orca.launches[-1],
        {
            "role": "implementer",
            "status": "completed",
            "summary": "Implemented 3s combo",
            "changed_files": ["DemoGame/Assets/Scripts/Game.cs"],
        },
    )
    disp.tick()
    t_ci = db.get_task(task.id)
    assert t_ci.status == TaskStatus.CI_RUNNING.value
    assert t_ci.mr_iid == 101
    assert len(orca.attached_refs) == 1

    # Simulate CI failure -> ci_fixer dispatched
    gl.pipelines[101] = CIStatus(pipeline_id=501, status="failed")
    gl.traces[501] = "Assets/Scripts/Game.cs(1,30): error CS1002: ; expected"
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.IN_PROGRESS.value
    assert orca.launches[-1]["role"] == "ci_fixer"

    # ci_fixer succeeds -> back to ci_running -> then CI succeeds -> cross-vendor reviewer!
    _write_result(
        orca.launches[-1],
        {
            "role": "ci_fixer",
            "status": "completed",
            "summary": "Fixed semicolon",
            "changed_files": ["DemoGame/Assets/Scripts/Game.cs"],
        },
    )
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.CI_RUNNING.value

    gl.pipelines[101] = CIStatus(pipeline_id=502, status="success")
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.AI_CROSS_REVIEW.value
    assert orca.launches[-1]["role"] == "reviewer"
    assert orca.launches[-1]["provider"] != impl_provider  # Strict cross-vendor verification

    # Reviewer approves -> ready_for_human (HARD STOP, never merged by agent)
    _write_result(
        orca.launches[-1],
        {
            "role": "reviewer",
            "status": "completed",
            "verdict": "APPROVE",
            "summary": "Clean implementation matching spec.",
            "spec_checks": [{"criterion": "3s combo", "passed": True, "evidence": "Game.cs:1"}],
            "manual_playtest_checklist": ["Verify combo resets after 3s"],
        },
    )
    disp.tick()
    t_human = db.get_task(task.id)
    assert t_human.status == TaskStatus.READY_FOR_HUMAN.value
    assert "Executive Review Packet" in (t_human.review_packet_md or "")
    assert gl.mrs[101]["state"] == "opened"

    # Human merges MR in GitLab -> next poll moves the Unity task to the test in Unity
    gl.mrs[101]["state"] = "merged"
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.UNITY_TEST.value


def test_unambiguous_plan_auto_proceeds(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = db.create_task(
        project_slug="demo-game",
        title="Clear feature",
        workflow_id="feature-mechanic",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )
    disp.tick()
    _write_result(
        orca.launches[-1],
        {
            "role": "planner",
            "status": "ready",
            "summary": "Unambiguous",
            "spec_markdown": "# Spec",
            "plan_markdown": "# Plan",
        },
    )
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.IN_PROGRESS.value
    assert orca.launches[-1]["role"] == "implementer"


def test_duplicate_ci_error_cycle_triggers_circuit_breaker(tmp_path: Path):
    _, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    cfg.projects["demo-game"]["ci_mode"] = "mr_pipeline"
    task = db.create_task(
        project_slug="demo-game",
        title="Cycle test",
        workflow_id="bugfix-fast",
        status=TaskStatus.CI_RUNNING.value,
        base_branch="develop",
    )
    prefix = cfg.projects["demo-game"].get("branch_prefix", "agent/")
    test_branch = f"{prefix}hq-1-cycle-test"
    mr = gl.create_or_update_draft_mr(
        host="git.example.com",
        project_id=663,
        source_branch=test_branch,
        target_branch="develop",
        title="Draft: test",
        description="test",
    )
    db.update_task(task.id, mr_iid=mr["iid"], mr_url=mr["web_url"], branch_name=test_branch)

    gl.pipelines[mr["iid"]] = CIStatus(pipeline_id=601, status="failed")
    gl.traces[601] = "Assets/Scripts/Game.cs(10,1): error CS0103: unknownVar"
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.IN_PROGRESS.value

    _write_result(orca.launches[-1], {"role": "ci_fixer", "status": "completed", "changed_files": []})
    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.CI_RUNNING.value

    # Same error recurs -> circuit breaker blocks immediately
    gl.pipelines[mr["iid"]] = CIStatus(pipeline_id=602, status="failed")
    gl.traces[602] = "2026-11-25T12:00:00Z Assets/Scripts/Game.cs(10,1): error CS0103: unknownVar"
    disp.tick()
    blocked = db.get_task(task.id)
    assert blocked.status == TaskStatus.BLOCKED.value
    assert "duplicate_error_cycle" in (blocked.blocked_reason or "")


def test_unity_meta_guard_blocks_draft_mr_on_missing_meta(tmp_path: Path):
    repo, _, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = db.create_task(
        project_slug="demo-game",
        title="Missing meta test",
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )
    disp.tick()
    assert orca.launches[-1]["role"] == "implementer"

    # Add C# file WITHOUT .meta!
    (repo / "DemoGame" / "Assets" / "Scripts" / "NoMeta.cs").write_text(
        "public class NoMeta {}\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "missing meta"], check=True, capture_output=True)
    _write_result(
        orca.launches[-1],
        {
            "role": "implementer",
            "status": "completed",
            "changed_files": ["DemoGame/Assets/Scripts/NoMeta.cs"],
        },
    )
    res = disp.tick()
    assert any(c.get("event") == "guard_failed_retry" for c in res["collected"])
    assert db.get_task(task.id).mr_iid is None
    assert gl.mrs == {}
    assert db.get_task(task.id).status == TaskStatus.IN_PROGRESS.value


def test_same_project_write_lock_prevents_concurrent_implementers(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    t1 = db.create_task(
        project_slug="demo-game",
        title="Task one",
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )
    t2 = db.create_task(
        project_slug="demo-game",
        title="Task two",
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )
    res = disp.tick()
    assert len(res["dispatched"]) == 1
    assert res["dispatched"][0]["task_id"] == t1.id
    assert any(s.get("task_id") == t2.id and s.get("reason") == "project_write_lock" for s in res["skipped"])
    reasons = json.loads(db.get_setting(Dispatcher.WAIT_REASONS_SETTING))
    assert reasons[t2.id]["reason"] == "project_write_lock"
    assert t1.id not in reasons


def test_max_parallel_writers_allows_several_implementers_per_project(tmp_path: Path):
    _, cfg, db, _, _, disp = _setup_dispatcher(tmp_path)
    cfg.projects["demo-game"]["max_parallel_writers"] = 2
    tasks = [
        db.create_task(
            project_slug="demo-game",
            title=f"Parallel {i}",
            workflow_id="bugfix-fast",
            status=TaskStatus.TODO.value,
            base_branch="develop",
        )
        for i in range(3)
    ]
    res = disp.tick()
    assert [d["task_id"] for d in res["dispatched"]] == [tasks[0].id, tasks[1].id]
    lock = [s for s in res["skipped"] if s["task_id"] == tasks[2].id]
    assert lock and lock[0]["reason"] == "project_write_lock"
    assert lock[0]["detail"] == "(2/2)"


def test_global_cap_records_wait_reason_for_every_queued_task(tmp_path: Path):
    _, _, db, _, _, disp = _setup_dispatcher(tmp_path)
    db.set_setting("max_concurrent_workers", "1")
    tasks = [
        db.create_task(
            project_slug="demo-game",
            title=f"Task {i}",
            workflow_id="feature-mechanic",
            status=TaskStatus.TODO.value,
            base_branch="develop",
        )
        for i in range(3)
    ]
    res = disp.tick()
    assert [d["task_id"] for d in res["dispatched"]] == [tasks[0].id]

    reasons = json.loads(db.get_setting(Dispatcher.WAIT_REASONS_SETTING))
    for t in tasks[1:]:
        assert reasons[t.id]["reason"] == "global_concurrency_cap"
        assert "(1/1)" in reasons[t.id]["detail"]
    assert tasks[0].id not in reasons

    # Dry-run ticks must not overwrite the stored reasons.
    db.set_setting("max_concurrent_workers", "10")
    disp.tick(dry_run=True)
    assert json.loads(db.get_setting(Dispatcher.WAIT_REASONS_SETTING)) == reasons


def test_branch_only_ci_mode_skips_ci_running_to_cross_review(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    assert cfg.projects["demo-game"]["ci_mode"] == "branch_only"
    task = db.create_task(
        project_slug="demo-game",
        title="Scoop polish tweak",
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )

    # Tick 1: dispatches implementer directly (bugfix-fast)
    disp.tick()
    assert orca.launches[-1]["role"] == "implementer"
    impl_provider = orca.launches[-1]["provider"]

    (repo / "DemoGame" / "Assets" / "Scripts" / "Game.cs").write_text(
        "public class Game { public bool Polish = true; }\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "polish"], check=True, capture_output=True)
    _write_result(
        orca.launches[-1],
        {
            "role": "implementer",
            "status": "completed",
            "summary": "Applied polish tweak",
            "changed_files": ["DemoGame/Assets/Scripts/Game.cs"],
        },
    )

    # Tick 2: skips CI_RUNNING -> directly enters AI_CROSS_REVIEW & dispatches cross-vendor reviewer
    disp.tick()
    t_rev = db.get_task(task.id)
    assert t_rev.status == TaskStatus.AI_CROSS_REVIEW.value
    assert t_rev.last_pipeline_status == "skipped_branch_policy"
    assert t_rev.mr_iid == 101
    assert orca.launches[-1]["role"] == "reviewer"
    assert orca.launches[-1]["provider"] != impl_provider

    _write_result(
        orca.launches[-1],
        {
            "role": "reviewer",
            "status": "completed",
            "verdict": "APPROVE",
            "summary": "Looks good.",
        },
    )
    disp.tick()
    t_human = db.get_task(task.id)
    assert t_human.status == TaskStatus.READY_FOR_HUMAN.value
    assert "build_android_test" in (t_human.review_packet_md or "")


def test_planner_does_not_skip_isolated_worktree_for_implementer(tmp_path: Path):
    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    task = db.create_task(
        project_slug="demo-game",
        title="Verify isolated worktree after planning",
        workflow_id="feature-mechanic",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )

    # Tick 1: planner runs read-only on main checkout, leaving task.worktree_selector unset
    disp.tick()
    assert orca.launches[-1]["role"] == "planner"
    assert orca.launches[-1]["worktree_selector"] == f"path:{repo}"
    assert len(orca.worktree_calls) == 0
    assert db.get_task(task.id).worktree_selector is None

    # Planner finishes -> implementer MUST create and use isolated agent/* worktree
    _write_result(
        orca.launches[-1],
        {
            "role": "planner",
            "status": "ready",
            "summary": "Clear spec",
            "spec_markdown": "# Spec\nUpdate Game.cs",
            "plan_markdown": "# Plan\nEdit Game.cs",
        },
    )
    disp.tick()
    assert orca.launches[-1]["role"] == "implementer"
    assert len(orca.worktree_calls) == 1
    prefix = cfg.projects["demo-game"].get("branch_prefix", "agent/")
    assert orca.worktree_calls[0]["branch_name"].startswith(prefix)
    assert orca.launches[-1]["worktree_selector"].startswith("id:")
    assert db.get_task(task.id).worktree_selector.startswith("id:")


def test_task_dependencies_gate_precheck_and_unlock_after_done(tmp_path: Path):
    from engine.precheck import check_actionable

    repo, cfg, db, gl, orca, disp = _setup_dispatcher(tmp_path)
    cfg_dir = tmp_path / "config"
    task_a = db.create_task(
        project_slug="demo-game",
        title="Add core save schema",
        description="Prerequisite schema change",
        workflow_id="bugfix-fast",
        status=TaskStatus.READY_FOR_HUMAN.value,
        base_branch="develop",
    )
    mr = gl.create_or_update_draft_mr(
        host="git.example.com",
        project_id=663,
        source_branch="agent/hq-1-save-schema",
        target_branch="develop",
        title="Draft: [HQ-1] Add core save schema",
        description="upstream",
    )
    db.update_task(
        task_a.id,
        mr_iid=mr["iid"],
        mr_url=mr["web_url"],
        branch_name="agent/hq-1-save-schema",
    )
    r_impl = db.create_run(
        run_id=f"{task_a.id}-implementer-1",
        task_id=task_a.id,
        role="implementer",
        provider="claude",
    )
    db.finish_run(r_impl.run_id, status="completed", summary="Implemented SaveSchemaV2.")

    task_b = db.create_task(
        project_slug="demo-game",
        title="Build achievement sync on SaveSchemaV2",
        description="Dependent feature",
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
        depends_on=[task_a.id],
    )

    # While task_a is only in READY_FOR_HUMAN (not yet merged/done), precheck & tick must NOT launch task_b
    actionable, details = check_actionable(db=db, config_dir=cfg_dir, gitlab=gl)
    assert not actionable
    assert details["reasons"] == []

    tick_wait = disp.tick()
    assert tick_wait["dispatched"] == []
    assert any(
        s.get("task_id") == task_b.id
        and s.get("reason") == "waiting_for_dependencies"
        and s.get("waiting_on") == [task_a.id]
        for s in tick_wait["skipped"]
    )
    assert len(orca.launches) == 0

    # Simulate human merging task_a on GitLab -> precheck becomes actionable, tick transitions A->Done & dispatches B!
    gl.mrs[mr["iid"]]["state"] = "merged"
    actionable_after, details_after = check_actionable(db=db, config_dir=cfg_dir, gitlab=gl)
    assert actionable_after
    assert f"mr_merged:{task_a.id}" in details_after["reasons"]

    tick_go = disp.tick()
    # Merged code is enough for the dependent task to start.
    assert db.get_task(task_a.id).status == TaskStatus.UNITY_TEST.value
    assert len(tick_go["dispatched"]) == 1
    assert tick_go["dispatched"][0]["task_id"] == task_b.id

    # Verify dispatcher injected upstream dependency context section when composing prompt
    assert db.get_task(task_b.id).status == TaskStatus.IN_PROGRESS.value
    assert db.get_unmet_dependencies(db.get_task(task_b.id)) == []
    dep_context = disp._build_dependency_context(db.get_task(task_b.id))
    assert task_a.id in dep_context
    assert "Implemented SaveSchemaV2." in dep_context


def test_collect_only_collects_finished_plan_without_dispatching_implementer(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = db.create_task(
        project_slug="demo-game",
        title="Collect-only test",
        workflow_id="feature-mechanic",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )

    disp.tick()
    assert db.get_task(task.id).status == TaskStatus.PLANNING.value
    assert len(orca.launches) == 1

    # Simulate planner finishing while auto_poll is off
    _write_result(
        orca.launches[-1],
        {
            "role": "planner",
            "status": "ready",
            "summary": "Spec and plan ready",
            "spec_markdown": "# Spec\nReady",
            "plan_markdown": "# Plan\nSteps",
        },
    )

    res = disp.tick(collect_only=True)
    assert len(res["collected"]) == 1
    assert res["dispatched"] == []
    assert len(orca.launches) == 1

    updated = db.get_task(task.id)
    assert updated.status == TaskStatus.IN_PROGRESS.value
    assert updated.active_run_id is None
    assert updated.spec_path is not None
    assert updated.plan_path is not None
    assert Path(updated.spec_path).read_text(encoding="utf-8") == "# Spec\nReady"
    assert Path(updated.plan_path).read_text(encoding="utf-8") == "# Plan\nSteps"


def test_vietnamese_slugify_and_worktree_timeout_recovery(tmp_path: Path, monkeypatch):
    from engine.dispatcher import _slugify
    from engine.orca_bridge import OrcaBridge, OrcaError

    assert _slugify("Tính năng tool cheat") == "tinh-nang-tool-cheat"
    assert _slugify("Đẩy bản sửa lỗi") == "day-ban-sua-loi"

    bridge = OrcaBridge(root_dir=tmp_path)
    bridge.WORKTREE_POLL_ATTEMPTS = 2
    bridge.WORKTREE_POLL_SECONDS = 0.0

    calls = {"list": 0}

    def fake_list_worktrees():
        calls["list"] += 1
        if calls["list"] == 1:
            return []
        return [
            {
                "id": "repo-1::C:/wt/hq-1-2",
                "repoId": "repo-1",
                "isMainWorktree": False,
                "path": "C:/wt/hq-1-2",
                "branch": "refs/heads/agent/hq-1-tinh-nang-tool-cheat-2",
                "displayName": "hq-1-tinh-nang-tool-cheat",
                "createdAt": 123456,
            }
        ]

    def fake_run_orca(args, timeout=30):
        raise OrcaError("Timed out waiting for the Orca runtime to respond.")

    monkeypatch.setattr(bridge, "list_worktrees", fake_list_worktrees)
    monkeypatch.setattr(bridge, "_run_orca", fake_run_orca)

    res = bridge.ensure_worktree(
        repo_id="repo-1",
        branch_name="agent/hq-1-tinh-nang-tool-cheat",
        base_branch="develop",
        task_name="hq-1-tinh-nang-tool-cheat",
    )
    assert res["recovered_after_timeout"] is True
    assert res["worktree_selector"] == "id:repo-1::C:/wt/hq-1-2"
    assert res["branch_name"] == "agent/hq-1-tinh-nang-tool-cheat-2"


def test_task_allowed_protected_paths_unlock_only_listed_dirs(tmp_path: Path):
    repo, cfg, db, _, _, disp = _setup_dispatcher(tmp_path)
    task = db.create_task(
        project_slug="demo-game",
        title="Cheat tool",
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )
    db.update_task(
        task.id,
        allowed_protected_paths=[
            r" DemoGame\Assets\Studio\Scripts\Cheat/ ",
            "DemoGame/Assets/Studio/Scripts/Cheat/",
        ],
    )
    task = db.get_task(task.id)
    assert task.allowed_protected_paths == ["DemoGame/Assets/Studio/Scripts/Cheat/"]

    project = cfg.projects["demo-game"]
    allowed_file = "DemoGame/Assets/Studio/Scripts/Cheat/CheatTool.cs"
    blocked_file = "DemoGame/Assets/Studio/ExternalModules/Ads/Ads.cs"
    res = disp._run_layer2a_guards(
        task=task,
        project=project,
        changed_files=[allowed_file, blocked_file],
        diff_text="",
        scan_root=repo,
        diff_only=True,
    )
    protected_hits = {e.path for e in res.errors if e.code == "protected_path"}
    assert protected_hits == {blocked_file}


def test_allowed_protected_paths_rejects_non_relative_entries(tmp_path: Path):
    _, _, db, _, _, _ = _setup_dispatcher(tmp_path)
    task = db.create_task(
        project_slug="demo-game",
        title="Bad paths",
        workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )
    import pytest

    for bad in (["../outside"], ["C:/abs"], ["/root"], "not-a-list"):
        with pytest.raises(ValueError):
            db.update_task(task.id, allowed_protected_paths=bad)
    assert db.get_task(task.id).allowed_protected_paths == []


class _FakeCreateProc:
    """Stands in for `orca worktree create` started with subprocess.Popen."""

    instances: list["_FakeCreateProc"] = []

    def __init__(self, cmd, stdout=None, stderr=None, stdin=None):
        self.cmd = cmd
        self.rc = None
        self.stdout_file = stdout
        _FakeCreateProc.instances.append(self)
        payload = _FakeCreateProc.next_stdout
        if payload is not None and stdout is not None:
            stdout.write(payload.encode("utf-8"))

    next_stdout: str | None = None

    def poll(self):
        return self.rc

    def kill(self):
        self.rc = -9

    def wait(self, timeout=None):
        return self.rc


def test_background_worktree_create_starts_once_and_reports_ready(tmp_path: Path, monkeypatch):
    import engine.orca_bridge as bridge_mod
    from engine.orca_bridge import OrcaBridge

    _FakeCreateProc.instances = []
    _FakeCreateProc.next_stdout = json.dumps(
        {
            "ok": True,
            "result": {
                "worktree": {
                    "id": "repo-1::D:/wt/hq-9",
                    "path": "D:/wt/hq-9",
                    "branch": "refs/heads/agent/hq-9-cli",
                }
            },
        }
    )
    monkeypatch.setattr(bridge_mod.subprocess, "Popen", _FakeCreateProc)
    bridge = OrcaBridge(root_dir=tmp_path)
    monkeypatch.setattr(bridge, "list_worktrees", lambda: [])
    kwargs = dict(repo_id="repo-1", branch_name="agent/hq-9-cli", base_branch="develop", task_name="hq-9")

    first = bridge.start_or_poll_worktree(**kwargs)
    second = bridge.start_or_poll_worktree(**kwargs)
    assert first["status"] == "pending" and second["status"] == "pending"
    assert len(_FakeCreateProc.instances) == 1  # never a second checkout
    assert bridge.has_finished_worktree_creation() is False

    _FakeCreateProc.instances[0].rc = 0
    assert bridge.has_finished_worktree_creation() is True
    done = bridge.start_or_poll_worktree(**kwargs)
    assert done["status"] == "ready"
    assert done["worktree_selector"] == "id:repo-1::D:/wt/hq-9"
    assert done["branch_name"] == "agent/hq-9-cli"
    assert bridge._pending_worktrees == {}


def test_background_worktree_failure_recovers_suffixed_branch(tmp_path: Path, monkeypatch):
    import engine.orca_bridge as bridge_mod
    from engine.orca_bridge import OrcaBridge

    _FakeCreateProc.instances = []
    _FakeCreateProc.next_stdout = ""
    monkeypatch.setattr(bridge_mod.subprocess, "Popen", _FakeCreateProc)
    bridge = OrcaBridge(root_dir=tmp_path)
    listed: list[dict[str, Any]] = []
    monkeypatch.setattr(bridge, "list_worktrees", lambda: list(listed))
    kwargs = dict(repo_id="repo-1", branch_name="agent/hq-9-cli", base_branch="develop", task_name="hq-9")

    assert bridge.start_or_poll_worktree(**kwargs)["status"] == "pending"
    _FakeCreateProc.instances[0].rc = 1  # CLI gave up, but Orca finished the checkout
    listed.append(
        {
            "id": "repo-1::D:/wt/hq-9-3",
            "repoId": "repo-1",
            "isMainWorktree": False,
            "path": "D:/wt/hq-9-3",
            "branch": "refs/heads/agent/hq-9-cli-3",
            "createdAt": 5,
        }
    )
    res = bridge.start_or_poll_worktree(**kwargs)
    assert res["status"] == "ready"
    assert res["branch_name"] == "agent/hq-9-cli-3"


def test_pending_worktree_skips_task_without_blocking_others(tmp_path: Path):
    repo, cfg, db, _, orca, disp = _setup_dispatcher(tmp_path)
    cfg.projects["demo-game"]["max_parallel_writers"] = 3
    slow = db.create_task(
        project_slug="demo-game", title="Slow checkout", workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value, base_branch="develop",
    )
    fast = db.create_task(
        project_slug="demo-game", title="Fast checkout", workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value, base_branch="develop",
    )
    broken = db.create_task(
        project_slug="demo-game", title="Broken checkout", workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value, base_branch="develop",
    )

    def start_or_poll_worktree(*, repo_id, branch_name, base_branch, task_name):
        if task_name.startswith(slow.id.lower()):
            return {"status": "pending", "elapsed_seconds": 90}
        if task_name.startswith(broken.id.lower()):
            raise RuntimeError("disk full")
        return {"status": "ready", "worktree_path": str(repo), "worktree_selector": f"path:{repo}",
                "branch_name": branch_name}

    orca.start_or_poll_worktree = start_or_poll_worktree
    res = disp.tick()
    assert [d["task_id"] for d in res["dispatched"]] == [fast.id]
    reasons = {s["task_id"]: s for s in res["skipped"]}
    assert reasons[slow.id]["reason"] == "creating_worktree"
    assert reasons[broken.id]["reason"] == "worktree_error"
    assert "disk full" in reasons[broken.id]["detail"]
    assert db.get_task(slow.id).active_run_id is None


def test_background_worktree_cli_timeout_waits_instead_of_recreating(tmp_path: Path, monkeypatch):
    import engine.orca_bridge as bridge_mod
    from engine.orca_bridge import OrcaBridge

    _FakeCreateProc.instances = []
    _FakeCreateProc.next_stdout = json.dumps(
        {"id": "local", "ok": False, "error": {"code": "runtime_timeout",
         "message": "Timed out waiting for the Orca runtime to respond."}}
    )
    monkeypatch.setattr(bridge_mod.subprocess, "Popen", _FakeCreateProc)
    bridge = OrcaBridge(root_dir=tmp_path)
    listed: list[dict[str, Any]] = []
    monkeypatch.setattr(bridge, "list_worktrees", lambda: list(listed))
    kwargs = dict(repo_id="repo-1", branch_name="agent/hq-10-noti", base_branch="develop", task_name="hq-10")

    assert bridge.start_or_poll_worktree(**kwargs)["status"] == "pending"
    _FakeCreateProc.instances[0].rc = 1  # CLI timed out; Orca keeps checking out
    for _ in range(3):
        assert bridge.start_or_poll_worktree(**kwargs)["status"] == "pending"
    assert len(_FakeCreateProc.instances) == 1  # no second checkout

    listed.append(
        {"id": "repo-1::D:/wt/hq-10", "repoId": "repo-1", "isMainWorktree": False,
         "path": "D:/wt/hq-10", "branch": "refs/heads/agent/hq-10-noti", "createdAt": 1}
    )
    res = bridge.start_or_poll_worktree(**kwargs)
    assert res["status"] == "ready" and res["worktree_path"] == "D:/wt/hq-10"
    assert bridge._pending_worktrees == {}

    # A timeout that never registers ends as an error after the max wait.
    listed.clear()
    _FakeCreateProc.instances = []
    bridge.WORKTREE_CREATE_MAX_SECONDS = 0
    assert bridge.start_or_poll_worktree(**kwargs)["status"] == "pending"
    _FakeCreateProc.instances[0].rc = 1
    import pytest
    with pytest.raises(bridge_mod.OrcaError):
        for _ in range(3):
            bridge.start_or_poll_worktree(**kwargs)


def _fake_orca_popen_only(monkeypatch, bridge_mod) -> None:
    """Fake `orca worktree create` but let real git commands run."""
    real_popen = bridge_mod.subprocess.Popen

    def popen(cmd, *args, **kwargs):
        if "worktree" in cmd and "create" in cmd:
            return _FakeCreateProc(cmd, stdout=kwargs.get("stdout"), stderr=kwargs.get("stderr"))
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(bridge_mod.subprocess, "Popen", popen)


def test_worktree_left_on_base_branch_gets_the_task_branch(tmp_path: Path, monkeypatch):
    import time as time_mod

    import engine.orca_bridge as bridge_mod
    from engine.orca_bridge import OrcaBridge

    repo = _init_temp_unity_git_repo(tmp_path)
    _git(repo, "switch", "-q", "-c", "release")
    wt = tmp_path / "wt" / "hq-11"
    _git(repo, "worktree", "add", "-q", str(wt), "develop")  # what Orca made

    _FakeCreateProc.instances = []
    _FakeCreateProc.next_stdout = json.dumps(
        {"id": "local", "ok": False, "error": {"code": "runtime_timeout",
         "message": "Timed out waiting for the Orca runtime to respond."}}
    )
    _fake_orca_popen_only(monkeypatch, bridge_mod)
    bridge = OrcaBridge(root_dir=tmp_path)
    listed: list[dict[str, Any]] = []
    monkeypatch.setattr(bridge, "list_worktrees", lambda: list(listed))
    kwargs = dict(repo_id="repo-1", branch_name="agent/hq-11-noti", base_branch="develop", task_name="hq-11")

    assert bridge.start_or_poll_worktree(**kwargs)["status"] == "pending"
    _FakeCreateProc.instances[0].rc = 1  # CLI timed out
    # An older worktree with the same name on the base branch is left alone.
    listed.append(
        {"id": "repo-1::old", "repoId": "repo-1", "isMainWorktree": False, "path": str(tmp_path / "old" / "hq-11"),
         "displayName": "hq-11", "branch": "refs/heads/develop", "createdAt": 1000}
    )
    assert bridge.start_or_poll_worktree(**kwargs)["status"] == "pending"

    listed.append(
        {"id": "repo-1::new", "repoId": "repo-1", "isMainWorktree": False, "path": str(wt),
         "displayName": "hq-11", "branch": "refs/heads/develop", "createdAt": int(time_mod.time() * 1000)}
    )
    res = bridge.start_or_poll_worktree(**kwargs)
    assert res["status"] == "ready"
    assert res["branch_name"] == "agent/hq-11-noti"
    assert res["worktree_selector"] == "id:repo-1::new"
    assert _git(wt, "branch", "--show-current").strip() == "agent/hq-11-noti"
    assert bridge._pending_worktrees == {}
    assert len(_FakeCreateProc.instances) == 1  # no second checkout


def test_worktree_create_reporting_base_branch_gets_the_task_branch(tmp_path: Path, monkeypatch):
    import engine.orca_bridge as bridge_mod
    from engine.orca_bridge import OrcaBridge

    repo = _init_temp_unity_git_repo(tmp_path)
    _git(repo, "switch", "-q", "-c", "release")
    wt = tmp_path / "wt" / "hq-12"
    _git(repo, "worktree", "add", "-q", str(wt), "develop")

    _FakeCreateProc.instances = []
    _FakeCreateProc.next_stdout = json.dumps(
        {"ok": True, "result": {"worktree": {"id": "repo-1::wt", "path": str(wt), "branch": "refs/heads/develop"}}}
    )
    _fake_orca_popen_only(monkeypatch, bridge_mod)
    bridge = OrcaBridge(root_dir=tmp_path)
    monkeypatch.setattr(bridge, "list_worktrees", lambda: [])
    kwargs = dict(repo_id="repo-1", branch_name="agent/hq-12-noti", base_branch="develop", task_name="hq-12")

    assert bridge.start_or_poll_worktree(**kwargs)["status"] == "pending"
    _FakeCreateProc.instances[0].rc = 0
    res = bridge.start_or_poll_worktree(**kwargs)
    assert res["status"] == "ready" and res["branch_name"] == "agent/hq-12-noti"
    assert _git(wt, "branch", "--show-current").strip() == "agent/hq-12-noti"


def test_refresh_base_branch_creates_and_fast_forwards_local_branch(tmp_path: Path):
    from engine.dispatcher import refresh_base_branch

    repo = _init_temp_unity_git_repo(tmp_path)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "develop", str(origin)], check=True, capture_output=True)
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "develop")
    _git(repo, "switch", "-q", "-c", "release")
    _git(repo, "branch", "-D", "develop")  # develop exists only on origin

    refresh_base_branch(repo, "develop")
    assert _git(repo, "rev-parse", "develop") == _git(repo, "rev-parse", "origin/develop")

    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(origin), str(other))
    _git(other, "config", "user.email", "test@local")
    _git(other, "config", "user.name", "Test")
    (other / "new.txt").write_text("x\n")
    _git(other, "add", ".")
    _git(other, "commit", "-q", "-m", "new")
    _git(other, "push", "-q", "origin", "develop")

    refresh_base_branch(repo, "develop")
    assert _git(repo, "rev-parse", "develop") == _git(other, "rev-parse", "HEAD")

    # Local commits on the base branch are never thrown away.
    _git(repo, "switch", "-q", "develop")
    (repo / "local.txt").write_text("y\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "local")
    local_head = _git(repo, "rev-parse", "develop")
    _git(repo, "switch", "-q", "release")
    refresh_base_branch(repo, "develop")
    assert _git(repo, "rev-parse", "develop") == local_head


def test_bridge_start_sweeps_stale_checkout_output_files(tmp_path: Path, monkeypatch):
    import os
    import tempfile as tempfile_mod

    from engine.orca_bridge import OrcaBridge

    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    monkeypatch.setattr(tempfile_mod, "gettempdir", lambda: str(tmp_dir))
    old_wt = tmp_dir / "agenthq-wt-old.out"
    old_rm = tmp_dir / "agenthq-rm-old.err"
    fresh = tmp_dir / "agenthq-wt-fresh.out"
    other = tmp_dir / "someone-else.out"
    for f in (old_wt, old_rm, fresh, other):
        f.write_text("")
    two_hours_ago = time.time() - 2 * 3600
    for f in (old_wt, old_rm, other):
        os.utime(f, (two_hours_ago, two_hours_ago))

    OrcaBridge(root_dir=tmp_path)
    assert not old_wt.exists() and not old_rm.exists()
    assert fresh.exists()  # may belong to a checkout still running
    assert other.exists()


def test_pending_worktree_survives_bridge_restart(tmp_path: Path, monkeypatch):
    import engine.orca_bridge as bridge_mod
    from engine.orca_bridge import OrcaBridge

    _FakeCreateProc.instances = []
    _FakeCreateProc.next_stdout = ""
    monkeypatch.setattr(bridge_mod.subprocess, "Popen", _FakeCreateProc)
    listed: list[dict[str, Any]] = []
    kwargs = dict(repo_id="repo-1", branch_name="agent/hq-10-noti", base_branch="develop", task_name="hq-10")

    first = OrcaBridge(root_dir=tmp_path)
    monkeypatch.setattr(first, "list_worktrees", lambda: list(listed))
    assert first.start_or_poll_worktree(**kwargs)["status"] == "pending"
    assert (tmp_path / "data" / "pending_worktrees.json").exists()

    # Server restarts while Orca is still checking out.
    second = OrcaBridge(root_dir=tmp_path)
    monkeypatch.setattr(second, "list_worktrees", lambda: list(listed))
    assert second.start_or_poll_worktree(**kwargs)["status"] == "pending"
    assert len(_FakeCreateProc.instances) == 1  # restart did not start a second checkout

    listed.append(
        {"id": "repo-1::D:/wt/hq-10", "repoId": "repo-1", "isMainWorktree": False,
         "path": "D:/wt/hq-10", "branch": "refs/heads/agent/hq-10-noti", "createdAt": 1}
    )
    assert second.start_or_poll_worktree(**kwargs)["status"] == "ready"
    assert json.loads((tmp_path / "data" / "pending_worktrees.json").read_text(encoding="utf-8")) == {}


def _done_task_with_worktree(db, tmp_path: Path, title: str, wt_path: Path | str):
    task = db.create_task(
        project_slug="demo-game", title=title, workflow_id="bugfix-fast",
        status=TaskStatus.TODO.value, base_branch="develop",
    )
    db.update_task(
        task.id,
        worktree_path=str(wt_path),
        worktree_selector=f"id:repo-1::{wt_path}",
        branch_name=f"agent/{task.id.lower()}",
    )
    db.transition_task(task.id, TaskStatus.DONE)
    return db.get_task(task.id)


def test_done_task_worktree_is_removed_in_background(tmp_path: Path):
    repo, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    wt = tmp_path / "wt-done"
    wt.mkdir()
    task = _done_task_with_worktree(db, tmp_path, "Finished", wt)
    calls: list[tuple[str, str]] = []
    answers = iter([{"status": "pending", "started": True}, {"status": "done", "result": {}}])

    def remover(*, key, worktree_selector):
        calls.append((key, worktree_selector))
        return next(answers)

    orca.start_or_poll_worktree_removal = remover
    res1 = disp.tick()
    assert res1["cleaned"] == [] and db.get_task(task.id).worktree_selector  # still running
    res2 = disp.tick()
    assert res2["cleaned"] == [{"task_id": task.id, "event": "worktree_cleaned"}]
    after = db.get_task(task.id)
    assert after.worktree_selector is None and after.worktree_path is None
    assert after.branch_name == f"agent/{task.id.lower()}"  # kept for history
    assert any(c.kind == "cleanup_done" for c in db.list_comments(task.id))
    assert calls == [(task.id, f"id:repo-1::{wt}")] * 2
    disp.tick()
    assert len(calls) == 2  # nothing left to clean


def test_failed_cleanup_is_reported_once_and_retried_after_an_hour(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    wt = tmp_path / "wt-locked"
    wt.mkdir()
    task = _done_task_with_worktree(db, tmp_path, "Locked", wt)
    calls: list[str] = []

    def remover(*, key, worktree_selector):
        calls.append(key)
        return {"status": "error", "detail": "Unity.exe is using Library"}

    orca.start_or_poll_worktree_removal = remover
    res = disp.tick()
    assert res["cleaned"][0]["event"] == "worktree_cleanup_failed"
    disp.tick()
    assert calls == [task.id]  # not retried within the hour
    failed = [c for c in db.list_comments(task.id) if c.kind == "cleanup_failed"]
    assert len(failed) == 1 and "Unity.exe" in failed[0].body
    assert db.get_task(task.id).worktree_selector  # nothing was cleared

    stale = {task.id: {"at": "2020-01-01T00:00:00+00:00", "detail": "old"}}
    db.set_setting(Dispatcher.CLEANUP_FAILURES_SETTING, json.dumps(stale))
    disp.tick()
    assert calls == [task.id, task.id]  # retried after the backoff


def test_cleanup_never_touches_the_main_checkout(tmp_path: Path):
    repo, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = _done_task_with_worktree(db, tmp_path, "Main checkout", repo)
    db.update_task(task.id, worktree_selector=f"path:{repo}")
    calls: list[str] = []
    orca.start_or_poll_worktree_removal = lambda **kw: calls.append(kw["key"]) or {"status": "done"}
    disp.tick()
    assert calls == []
    assert db.get_task(task.id).worktree_selector == f"path:{repo}"


def test_bridge_worktree_removal_reports_done_and_error(tmp_path: Path, monkeypatch):
    import engine.orca_bridge as bridge_mod
    from engine.orca_bridge import OrcaBridge

    monkeypatch.setattr(bridge_mod.subprocess, "Popen", _FakeCreateProc)
    bridge = OrcaBridge(root_dir=tmp_path)

    _FakeCreateProc.instances = []
    _FakeCreateProc.next_stdout = json.dumps({"ok": True, "result": {"removed": True}})
    assert bridge.start_or_poll_worktree_removal(key="HQ-1", worktree_selector="id:r::D:/wt")["status"] == "pending"
    cmd = " ".join(_FakeCreateProc.instances[0].cmd)
    assert "worktree rm --worktree id:r::D:/wt --force --delete-branch --json" in cmd
    assert bridge.start_or_poll_worktree_removal(key="HQ-1", worktree_selector="id:r::D:/wt")["status"] == "pending"
    _FakeCreateProc.instances[0].rc = 0
    assert bridge.start_or_poll_worktree_removal(key="HQ-1", worktree_selector="id:r::D:/wt")["status"] == "done"

    _FakeCreateProc.instances = []
    _FakeCreateProc.next_stdout = json.dumps({"ok": False, "error": {"code": "busy", "message": "files in use"}})
    bridge.start_or_poll_worktree_removal(key="HQ-2", worktree_selector="id:r::D:/wt2")
    _FakeCreateProc.instances[0].rc = 1
    res = bridge.start_or_poll_worktree_removal(key="HQ-2", worktree_selector="id:r::D:/wt2")
    assert res == {"status": "error", "detail": "files in use", "code": "busy"}


def test_merge_on_human_approval_undrafts_waits_and_merges(monkeypatch):
    from engine.gitlab_bridge import GitLabError

    gl = GitLabBridge()
    gl.MERGE_CHECK_DELAY_SECONDS = 0
    calls: list[tuple[str, str, Any]] = []
    state = {"title": "Draft: HQ-8 unity cli", "status": "checking", "merge_fail": 1}

    def fake_api(host, endpoint, *, method="GET", body=None):
        calls.append((method, endpoint, body))
        if method == "PUT" and endpoint.endswith("/merge"):
            if state["merge_fail"]:
                state["merge_fail"] -= 1
                raise GitLabError("glab api failed (1): 405 Method Not Allowed")
            return {"state": "merged", "target_branch": "develop"}
        if method == "PUT":
            state["title"] = body["title"]
            return {"state": "opened", "title": state["title"], "detailed_merge_status": "checking"}
        status = state["status"]
        state["status"] = "mergeable"
        return {"state": "opened", "title": state["title"], "draft": state["title"].startswith("Draft"),
                "detailed_merge_status": status}

    monkeypatch.setattr(gl, "_api_json", fake_api)
    res = gl.merge_mr_on_human_approval("git.example", "grp/proj", 42)
    assert res["state"] == "merged"
    assert ("PUT", "projects/grp%2Fproj/merge_requests/42", {"title": "HQ-8 unity cli"}) in calls
    merges = [c for c in calls if c[1].endswith("/merge")]
    assert len(merges) == 2  # first 405 while GitLab re-checks, then merged
    assert merges[-1][2] == {"should_remove_source_branch": True}


def test_merge_on_human_approval_reports_gitlab_refusal(monkeypatch):
    from engine.gitlab_bridge import GitLabError
    import pytest

    gl = GitLabBridge()
    gl.MERGE_CHECK_DELAY_SECONDS = 0

    def fake_api(host, endpoint, *, method="GET", body=None):
        if endpoint.endswith("/merge"):
            raise GitLabError("glab api failed (1): 422 Branch cannot be merged")
        return {"state": "opened", "title": "Fix", "detailed_merge_status": "conflict"}

    monkeypatch.setattr(gl, "_api_json", fake_api)
    with pytest.raises(GitLabError) as err:
        gl.merge_mr_on_human_approval("git.example", 7, 5)
    assert "conflict" in str(err.value) and "cannot be merged" in str(err.value)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


def _agent_worktree_with_origin(tmp_path: Path, repo: Path, branch: str) -> Path:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "develop", str(origin)], check=True, capture_output=True)
    plugin = repo / "DemoGame" / "Assets" / "Plugins"
    plugin.mkdir(parents=True)
    (repo / "DemoGame" / "Assets" / "Plugins.meta").write_text("fileFormatVersion: 2\nguid: 33333333333333333333333333333333\n")
    (plugin / "Console.prefab").write_text("original\n")
    (plugin / "Console.prefab.meta").write_text("fileFormatVersion: 2\nguid: 44444444444444444444444444444444\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add plugin")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "develop")
    _git(repo, "fetch", "-q", "origin")
    wt = tmp_path / "wt-agent"
    _git(repo, "worktree", "add", "-q", "-b", branch, str(wt), "origin/develop")
    return wt


def test_guard_failure_on_resaved_plugin_is_reverted_and_pushed(tmp_path: Path):
    repo, cfg, db, _, _, disp = _setup_dispatcher(tmp_path)
    branch = "agent/hq-99-cheat"
    wt = _agent_worktree_with_origin(tmp_path, repo, branch)
    # Agent work: a real change plus Unity's re-saved vendor prefab in one commit.
    (wt / "DemoGame" / "Assets" / "Scripts" / "Cheat.cs").write_text("class Cheat {}\n")
    (wt / "DemoGame" / "Assets" / "Scripts" / "Cheat.cs.meta").write_text("fileFormatVersion: 2\nguid: 55555555555555555555555555555555\n")
    (wt / "DemoGame" / "Assets" / "Plugins" / "Console.prefab").write_text("re-serialized by Unity\n")
    _git(wt, "add", ".")
    _git(wt, "commit", "-m", "feat: cheat")

    task = db.create_task(project_slug="demo-game", title="Cheat", workflow_id="bugfix-fast",
                          status=TaskStatus.TODO.value, base_branch="develop")
    db.update_task(task.id, branch_name=branch, worktree_path=str(wt), worktree_selector=f"id:r::{wt}")
    task = db.get_task(task.id)
    project = cfg.projects["demo-game"]

    files, diff, root = disp._collect_worktree_changes(task, project, {})
    guard = disp._run_layer2a_guards(task=task, project=project, changed_files=files,
                                     diff_text=diff, scan_root=root, diff_only=True)
    assert [e.code for e in guard.errors] == ["protected_path"]

    reverted = disp._auto_revert_protected_files(task, project, guard, root)
    assert reverted == ["DemoGame/Assets/Plugins/Console.prefab"]
    assert (wt / "DemoGame" / "Assets" / "Plugins" / "Console.prefab").read_text() == "original\n"
    # The fix is committed and pushed; the real work stays.
    assert _git(wt, "rev-parse", "HEAD") == _git(tmp_path / "origin.git", "rev-parse", branch)
    files2, diff2, _ = disp._collect_worktree_changes(task, project, {})
    assert "DemoGame/Assets/Scripts/Cheat.cs" in files2
    assert not any("Plugins" in f for f in files2)
    assert any(c.kind == "auto_revert_protected" for c in db.list_comments(task.id))


def test_auto_revert_skips_new_vendor_files_and_other_errors(tmp_path: Path):
    repo, cfg, db, _, _, disp = _setup_dispatcher(tmp_path)
    branch = "agent/hq-98-cheat"
    wt = _agent_worktree_with_origin(tmp_path, repo, branch)
    new_file = wt / "DemoGame" / "Assets" / "Plugins" / "NewTool.cs"
    new_file.write_text("class NewTool {}\n")
    (wt / "DemoGame" / "Assets" / "Plugins" / "NewTool.cs.meta").write_text("fileFormatVersion: 2\nguid: 66666666666666666666666666666666\n")
    _git(wt, "add", ".")
    _git(wt, "commit", "-m", "add vendor file")
    task = db.create_task(project_slug="demo-game", title="Cheat", workflow_id="bugfix-fast",
                          status=TaskStatus.TODO.value, base_branch="develop")
    db.update_task(task.id, branch_name=branch, worktree_path=str(wt), worktree_selector=f"id:r::{wt}")
    task = db.get_task(task.id)
    project = cfg.projects["demo-game"]
    files, diff, root = disp._collect_worktree_changes(task, project, {})
    guard = disp._run_layer2a_guards(task=task, project=project, changed_files=files,
                                     diff_text=diff, scan_root=root, diff_only=True)
    head = _git(wt, "rev-parse", "HEAD")
    assert disp._auto_revert_protected_files(task, project, guard, root) == []
    assert _git(wt, "rev-parse", "HEAD") == head and new_file.exists()


def test_agent_launch_handle_is_parsed_from_orca_agent_launch(tmp_path: Path, monkeypatch):
    from engine.orca_bridge import OrcaBridge
    from engine.models import ResolvedRole
    import dataclasses

    bridge = OrcaBridge(root_dir=tmp_path)
    payload = {"ok": True, "result": {"outcome": {"kind": "terminal", "handle": "term_abc"},
                                      "receipt": {"detail": "cli"}, "worktreeId": "w"}}
    monkeypatch.setattr(bridge, "_run_orca", lambda args, timeout=30: payload)
    fields = {f.name: None for f in dataclasses.fields(ResolvedRole)}
    fields.update(role_id="implementer", provider_id="claude", launch_mode="orca", orca_agent="claude",
                  model="m", effort="medium")
    role = ResolvedRole(**fields)
    res = bridge.launch_role_agent(worktree_selector="id:w", resolved_role=role,
                                   prompt_file=tmp_path / "p.md", result_file=tmp_path / "r.json")
    assert res["session_id"] == "term_abc"


def test_finished_run_terminal_is_closed(tmp_path: Path):
    _, _, db, _, orca, disp = _setup_dispatcher(tmp_path)
    task = db.create_task(project_slug="demo-game", title="Close me", workflow_id="bugfix-fast",
                          status=TaskStatus.TODO.value, base_branch="develop")
    closed: list[str | None] = []
    orca.close_agent_terminal = lambda sid: closed.append(sid) or True
    disp.tick()
    launch = orca.launches[-1]
    run = db.get_active_runs()[0]
    _write_result(launch, {"role": "implementer", "status": "blocked", "summary": "need editor"})
    disp.tick()
    assert closed == [run.session_id]
    assert db.get_task(task.id).active_run_id is None
